"""中枢：只管"交给谁、要不要往下传、最后怎么说"，不管每条腕内部怎么干。

一次请求的流程：
  1. 合规闸门：有文件但没确认合规 → 直接拒绝，不读文件
  2. 路由：规则优先，模型兜底
  3. 分派：交给对应的腕，拿回统一回执
  4. 置信闸门：低于阈值的标"需复核"
  5. 腕间直连：上游足够可靠，才把指定字段直接交给下游腕
  6. 综合：把几张回执合成一段人看得懂的结论
每一步都写进黑板的轨迹表，事后可以查"它为什么这么做"。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .arms import build_arms
from .arms.base import InFile, Task
from .blackboard import Blackboard
from .config import load_config, resolve
from .llm import LocalLLM
from .receipt import Receipt
from .router import Router

COMPLIANCE_TEXT = (
    "我确认：这些照片/文字只含安全数据或行政数据，不含涉密或敏感内容；"
    "照片是在允许拍摄的地点、对允许带出的表格拍的。"
)


@dataclass
class Request:
    text: str = ""
    files: list[InFile] = field(default_factory=list)
    compliance_ok: bool = False
    arm_hint: str | None = None
    options: dict = field(default_factory=dict)


class Hub:
    def __init__(self, config_path=None):
        self.cfg = load_config(config_path)
        self.bb = Blackboard(resolve(self.cfg["黑板数据库"]))
        self.llm = LocalLLM(self.cfg)
        self.router = Router(self.llm)
        self.arms = build_arms(self.cfg, self.llm, self.bb)
        self.cards = self.arms["经验腕"].cards          # 经验卡片库（和黑板同一个数据库）
        th = self.cfg.get("置信度阈值", {})
        self.review_th = float(th.get("需复核", 0.85))
        self.link_th = float(th.get("直连下游", 0.70))
        self.links = self.cfg.get("腕间直连", [])

    # ———————————————————————— 主流程 ————————————————————————
    def process(self, req: Request) -> dict:
        names = [f.name for f in req.files]
        rid = self.bb.new_request(req.text, names, req.compliance_ok)

        # 1. 合规闸门（照片、PDF 这类现场材料要先确认合规；访谈包有自己的知情同意检查，在经验腕里）
        media = [n for n in names if not n.lower().endswith((".json", ".txt", ".md"))]
        if media and not req.compliance_ok:
            r = Receipt(arm="中枢", request_id=rid, status="需人工", needs_review=True,
                        notes=["有文件但尚未确认合规，已停止处理，文件未被读取。", COMPLIANCE_TEXT])
            self.bb.post(r)
            self.bb.trace(rid, "合规闸门", "未确认，拒绝")
            return self._result(rid, None, [r])

        # 2. 路由
        decision = self.router.route(req.text, names, req.arm_hint)
        self.bb.trace(rid, "路由", f"{decision.method}：{decision.reason} → {'、'.join(decision.arms)}")

        receipts: list[Receipt] = []
        for arm_name in decision.arms:
            task = Task(text=req.text, files=req.files, options=req.options, request_id=rid)
            r = self._run_arm(arm_name, task)
            receipts.append(r)
            # 5. 腕间直连
            receipts.extend(self._follow_links(r, rid))

        return self._result(rid, decision, receipts)

    # ———————————————————————— 内部步骤 ————————————————————————
    def _run_arm(self, arm_name: str, task: Task) -> Receipt:
        arm = self.arms.get(arm_name)
        if arm is None:
            r = Receipt(arm=arm_name, request_id=task.request_id, parent_id=task.parent_id,
                        status="未接入", notes=[f"{arm_name}还没有登记。"])
        else:
            try:
                r = arm.handle(task)
            except Exception as e:             # 一条腕出错不能拖垮整个中枢
                r = Receipt(arm=arm_name, request_id=task.request_id, parent_id=task.parent_id,
                            status="失败", notes=[f"处理出错：{type(e).__name__}: {e}"])
        # 4. 置信闸门
        r.finalize(self.review_th)
        if r.status == "完成" and r.needs_review:
            low = r.low_fields(self.review_th)
            if low:
                r.notes.append("以下字段把握不足，请重点核对：" + "、".join(low))
        self.bb.post(r)
        self.bb.trace(task.request_id, f"{arm_name}回执",
                      f"状态={r.status} 置信度={r.confidence} 需复核={r.needs_review}")
        return r

    def _follow_links(self, upstream: Receipt, rid: str) -> list[Receipt]:
        out = []
        for link in self.links:
            if link.get("从") != upstream.arm:
                continue
            target = link.get("到")
            if upstream.status != "完成":
                self.bb.trace(rid, "直连跳过", f"{upstream.arm}未完成，不传给{target}")
                continue
            passed, sure = {}, {}
            for f in link.get("传递字段", []):
                v = upstream.conclusion.get(f)
                if not v:
                    continue
                conf = upstream.field_confidence.get(f, upstream.confidence)
                if conf < self.link_th:
                    self.bb.trace(rid, "直连拦截", f"字段「{f}」置信度{conf:.2f}低于{self.link_th}，不往下传")
                    continue
                passed[f], sure[f] = v, conf
            if not passed:
                continue
            self.bb.trace(rid, "腕间直连", f"{upstream.arm} → {target}：{'、'.join(passed)}")
            task = Task(fields=passed, options={"上游置信度": sure}, request_id=rid, parent_id=upstream.id)
            out.append(self._run_arm(target, task))
        return out

    def _result(self, rid, decision, receipts: list[Receipt]) -> dict:
        return {
            "请求编号": rid,
            "路由": None if decision is None else {
                "腕": decision.arms, "方式": decision.method, "理由": decision.reason, "提示": decision.notes},
            "回执": [r.to_public() for r in receipts],
            "综合": self.synthesize(receipts),
            "轨迹": self.bb.traces_of(rid),
        }

    # ———————————————————————— 人工纠正 ————————————————————————
    def correct(self, receipt_id: str, field: str, value: str) -> dict | None:
        """改一个字段：记入纠错日志（将来的训练数据），并重新生成复制文本。"""
        if not self.bb.correct(receipt_id, field, value):
            r = self.bb.get(receipt_id)
            return r.to_public() if r else None
        r = self.bb.get(receipt_id)
        arm = self.arms.get(r.arm)
        if hasattr(arm, "rerender"):
            arm.rerender(r)
        r.finalize(self.review_th)
        self.bb.post(r)
        return r.to_public()

    # 6. 综合：本版用规则拼接；以后可以换成中枢模型来写
    @staticmethod
    def synthesize(receipts: list[Receipt]) -> str:
        if not receipts:
            return "没有产生任何结果。"
        lines = []
        for r in receipts:
            head = f"【{r.arm}】"
            if r.status != "完成":
                lines.append(head + (r.notes[0] if r.notes else r.status))
                continue
            if r.arm == "经验腕":
                lines.append(head + r.conclusion.get("摘要", ""))
                if r.conclusion.get("回答"):
                    lines.append(r.conclusion["回答"])
                continue
            flag = "需要人工核对" if r.needs_review else "把握较高"
            summary = r.conclusion.get("摘要") or f"识别出 {len([v for v in r.conclusion.values() if v])} 项内容"
            lines.append(f"{head}{summary}（置信度 {r.confidence:.2f}，{flag}）")
        if any(r.arm == "表单腕" for r in receipts):
            lines.append("提醒：识别出的内容在录入内网前务必逐项核对原表。")
        return "\n".join(lines)
