"""语义腕（规则版 v0）：对隐患描述、整改要求等文字做"体检"。

这一版完全不用模型，只靠规则，和"工作区安全态势分析"里的文字体检是同一思路：
  - 套话：说了等于没说的话
  - 模糊词：没法检查是否做到的词
  - 整改五要素：谁、做什么、怎么做、何时完成、怎么验证
  - 隐患描述完整度：在哪、什么东西、什么状态、可能后果

把握（置信度）是逐段算的，见 how_sure()：只有正面证据齐全时才算有把握，凡是"可能看走眼"的情况都压到复核线以下，
并把理由写进提示。考题在 evals/语义腕_考试题.json。

以后把语义之刃的数据整理好、训练出 LoRA 适配器，再把 handle() 换成模型版即可，回执格式不变。
"""
from __future__ import annotations

import re

from ..receipt import Receipt
from .base import Arm, Task

CLICHES = ["加强管理", "引起重视", "高度重视", "进一步加强", "举一反三", "认真落实", "严格要求",
           "切实做好", "提高认识", "加强教育", "加强培训", "注意安全", "规范管理"]
VAGUE = ["尽快", "及时", "适当", "基本", "相关人员", "有关部门", "一定程度", "适时", "抓紧", "近期",
         "大概", "左右", "可能", "必要时"]

# 整改要求的五个要素，各用几个线索词粗略判断
FIVE = {
    "谁来做": [r"由\S{1,8}(负责|整改|落实)", r"责任人", r"(班组|车间|部门|科|队|公司)\S{0,4}(负责|整改)"],
    "做什么": [r"(更换|加装|恢复|修复|拆除|封堵|设置|安装|补齐|清理|加固|隔离)"],
    "怎么做": [r"(按照|依据|采用|使用|规格|标准|型号|高度|\d+\s*(米|m|mm|cm))"],
    "何时完成": [r"(\d{1,2}月\d{1,2}日|\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d+\s*(天|日|小时)内|(本|下)周|当日|当班)"],
    "怎么验证": [r"(验收|复查|复核|确认|拍照|签字|闭环)"],
}
DESC_PARTS = {
    "在哪": [r"(层|楼|平台|东|西|南|北|侧|区域|厂房|通道|门口|\d+\s*号)"],
    "什么东西": [r"(护栏|盖板|孔洞|电缆|线路|灭火器|阀门|管道|梯|脚手架|配电|设备|围挡|标识|气瓶)"],
    "什么状态": [r"(缺失|损坏|松动|破损|渗|漏|锈|裸露|未|无|堵塞|超期|过期|倾斜|断)"],
    "可能后果": [r"(下方|坠落|触电|伤|起火|砸|绊|滑|窒息|中毒|淹)"],
}


# 要看上下文才知道算不算毛病的词："可能坠落"说的是后果，"左右两侧"说的是方位
CONTEXT_WORDS = ["可能", "左右", "基本", "适当", "及时", "近期", "大概", "必要时"]
NEGATION = r"(?:不要|不能|不得|不应|避免|杜绝|别再|而不是|不是)[^。；;，,]{0,6}"
ITEM_MARK = r"(?:^|[\n。；;])\s*(?:\d{1,2}[.、)）]|[一二三四五六七八九十]{1,2}、|[（(]\d{1,2}[)）])"
SURE = 0.9                     # 规则判断的上限：规则总会漏判，不给满分


def _hits(text, words):
    return [w for w in words if w in text]


def _has(text, patterns):
    return any(re.search(p, text) for p in patterns)


def check_rectification(text: str) -> dict:
    present = [k for k, ps in FIVE.items() if _has(text, ps)]
    missing = [k for k in FIVE if k not in present]
    return {"具备": present, "缺少": missing}


def check_description(text: str) -> dict:
    present = [k for k, ps in DESC_PARTS.items() if _has(text, ps)]
    missing = [k for k in DESC_PARTS if k not in present]
    return {"具备": present, "缺少": missing}


def how_sure(k: str, text: str, res: dict, upstream: float | None = None) -> tuple[float, list[str]]:
    """这一段的判断有多大把握，以及为什么。

    从上限 0.9 起，每找到一个"规则可能看走眼"的理由就往下压，取最低的一个（短板原则）。
    这些数是按经验定的，没有用真实数据校准过；它们只负责分清"有把握"和"要人看一眼"。"""
    why = []
    free = k == "输入文字"                          # 直接输入的一段话，不报"缺少要素"
    parts = [res[p] for p in ("整改五要素", "描述完整度") if p in res]
    found = [x for p in parts for x in p["具备"]]
    missing = [] if free else [x for p in parts for x in p["缺少"]]
    hits = res["套话"] + res["模糊词"]
    if len(re.sub(r"\W", "", text)) < 8:
        why.append((0.5, "文字太短，看不出什么"))
    if not free and not found and not res["套话"]:
        why.append((0.4, "一个要素都没认出来，多半是写法不在词表里"))
    elif missing:
        why.append((0.7, f"“缺少{'、'.join(missing)}”只说明没找到对应的词，也可能是换了说法"))
    if free and not hits:
        why.append((0.6, "没查出问题，只说明词表里的词没出现，不等于写得好"))
    unclear = [w for w in res["模糊词"] if w in CONTEXT_WORDS]
    if unclear:
        why.append((0.75, f"“{'、'.join(unclear)}”要看上下文，不一定是毛病"))
    denied = [w for w in hits if re.search(NEGATION + re.escape(w), text)]
    if denied:
        why.append((0.7, f"“{'、'.join(denied)}”前面有“不能、避免”这类字眼，可能是在反对它"))
    if len(re.findall(ITEM_MARK, text)) >= 2:
        why.append((0.75, "几条内容写在一起，规则分不清哪一条缺什么"))
    if upstream is not None and upstream < SURE:
        why.append((round(float(upstream), 3), "这段文字是识别来的，本身就没有十足把握"))
    return min([v for v, _ in why] + [SURE]), [t for _, t in why]


class SemanticArm(Arm):
    name = "语义腕"

    def handle(self, task: Task) -> Receipt:
        # 来源：腕间直连传下来的字段，或者用户直接输入的一段话
        items = dict(task.fields) if task.fields else {"输入文字": task.text}
        items = {k: str(v) for k, v in items.items() if str(v or "").strip()}
        if not items:
            return self.receipt(task, status="需人工", notes=["没有收到要体检的文字。"])

        upstream = task.options.get("上游置信度", {})
        conclusion, evidence, problems, sure, reasons = {}, [], 0, {}, []
        for k, text in items.items():
            res = {"套话": _hits(text, CLICHES), "模糊词": _hits(text, VAGUE)}
            if k == "整改要求" or ("整改" in k):
                res["整改五要素"] = check_rectification(text)
            elif k == "隐患描述" or ("描述" in k):
                res["描述完整度"] = check_description(text)
            else:
                # 用户直接输入时两样都看一看
                res["整改五要素"] = check_rectification(text)
                res["描述完整度"] = check_description(text)
            conclusion[k] = res
            sure[k], why = how_sure(k, text, res, upstream.get(k))
            if why:
                reasons.append(f"{k}把握 {sure[k]:.2f}：{'；'.join(why)}。")

            if res["套话"]:
                problems += len(res["套话"])
                evidence.append(f"{k}含套话：{'、'.join(res['套话'])}")
            if res["模糊词"]:
                problems += len(res["模糊词"])
                evidence.append(f"{k}含模糊词：{'、'.join(res['模糊词'])}（无法检查是否做到）")
            for part in ("整改五要素", "描述完整度"):
                if part in res and res[part]["缺少"] and k != "输入文字":
                    problems += len(res[part]["缺少"])
                    evidence.append(f"{k}缺少要素：{'、'.join(res[part]['缺少'])}")

        conclusion["摘要"] = "文字体检未发现明显问题" if problems == 0 else f"文字体检发现 {problems} 处可改进"
        return self.receipt(
            task, conclusion=conclusion, field_confidence=sure, evidence=evidence, status="完成",
            notes=reasons + ["规则版体检：只能发现明显的套话和缺项，不能代替人判断整改是否到位。"],
        )

