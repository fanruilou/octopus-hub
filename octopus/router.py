"""中枢的两级路由。

第一级：规则。看文件类型和关键词，几行代码就能定，绝大多数请求在这里分完。
第二级：模型。规则拿不准时，才请本地文字模型判断意图；没开模型就按默认走并提示。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .llm import LocalLLM, parse_json_loose

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".heic", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".m4v"}
DOC_EXT = {".pdf"}

FORM_WORDS = ["巡查", "巡检", "表格", "记录表", "检查表", "试验记录", "单据", "转录", "录入"]
CAUSE_WORDS = ["原因", "为什么", "为何", "根因", "导致", "造成", "事故", "事件经过", "因果"]
SEMANTIC_WORDS = ["语气", "话术", "推诿", "敷衍", "套话", "措辞", "体检", "这段话", "这句话", "回复"]
VISION_WORDS = ["动作", "轨迹", "姿态", "颜色", "色彩", "视频"]
EXP_WORDS = ["问经验", "经验", "专家", "老师傅", "师傅", "访谈", "默会", "新人", "带教", "请教", "怎么看", "先看哪"]

ARMS = ["表单腕", "语义腕", "因果腕", "视觉腕", "经验腕"]


@dataclass
class RouteDecision:
    arms: list[str]
    method: str                 # 规则 / 模型 / 用户指定 / 默认
    reason: str
    notes: list[str] = field(default_factory=list)


def _ext(name: str) -> str:
    m = re.search(r"\.[A-Za-z0-9]+$", name or "")
    return m.group(0).lower() if m else ""


def looks_like_form_text(text: str) -> bool:
    """粘贴进来的文字是不是"字段：值"的表格样子（至少 3 行）。"""
    lines = [l for l in (text or "").splitlines() if re.search(r"^\s*[^:：\s]{1,12}\s*[:：]", l)]
    return len(lines) >= 3


def _count(text: str, words: list[str]) -> int:
    return sum(1 for w in words if w in text)


class Router:
    def __init__(self, llm: LocalLLM):
        self.llm = llm

    def route(self, text: str, filenames: list[str], arm_hint: str | None = None) -> RouteDecision:
        text = text or ""

        # 0. 用户自己点了哪条腕，就听用户的
        if arm_hint in ARMS:
            return RouteDecision([arm_hint], "用户指定", f"用户选择了{arm_hint}")

        exts = {_ext(f) for f in filenames}

        # 1. 规则：看文件
        if exts & {".json"} or (exts & {".txt", ".md"} and _count(text, EXP_WORDS)):
            return RouteDecision(["经验腕"], "规则", "上传的是访谈包、卡片种子或专家文章")
        if text.strip().startswith(("问经验", "请教")):
            return RouteDecision(["经验腕"], "规则", "以“问经验”开头的提问")
        if exts & VIDEO_EXT:
            return RouteDecision(["视觉腕"], "规则", "上传的是视频")
        if exts & (IMAGE_EXT | DOC_EXT):
            if _count(text, VISION_WORDS) > _count(text, FORM_WORDS) and "表" not in text:
                return RouteDecision(["视觉腕"], "规则", "图片，且文字提到动作/色彩")
            return RouteDecision(["表单腕"], "规则", "上传的是图片或PDF，按表格照片处理")

        # 2. 规则：看文字
        if looks_like_form_text(text):
            return RouteDecision(["表单腕"], "规则", "粘贴的文字是'字段：值'的表格格式")

        scores = {
            "因果腕": _count(text, CAUSE_WORDS),
            "语义腕": _count(text, SEMANTIC_WORDS),
            "表单腕": _count(text, FORM_WORDS),
            "视觉腕": _count(text, VISION_WORDS),
            "经验腕": _count(text, EXP_WORDS),
        }
        best = max(scores.values())
        winners = [k for k, v in scores.items() if v == best and v > 0]
        if len(winners) == 1:
            return RouteDecision(winners, "规则", f"关键词指向{winners[0]}")

        # 3. 规则拿不准 → 请模型判断
        if self.llm.available():
            d = self._ask_model(text)
            if d:
                return d

        # 4. 没有模型：给一个保守的默认
        default = "语义腕" if text.strip() else "表单腕"
        return RouteDecision(
            [default], "默认", "规则无法确定意图，按默认处理",
            notes=["如果分错了，可以在界面上直接选择要用哪条腕。"],
        )

    def _ask_model(self, text: str) -> RouteDecision | None:
        prompt = (
            "你是一个任务分派器。下面是用户的请求，请判断应该交给哪一个处理模块，只能从这五个里选：\n"
            "表单腕（把手填表格内容整理成软件录入格式）\n"
            "语义腕（分析一段文字的措辞、套话、敷衍、施压）\n"
            "因果腕（分析事故或事件的多重原因）\n"
            "视觉腕（分析视频或照片里的动作、轨迹、色彩）\n"
            "经验腕（向有经验的人请教做法，或整理专家访谈）\n"
            '只输出 JSON，例如 {"腕": "语义腕", "理由": "……"}\n\n'
            f"用户请求：{text[:800]}"
        )
        try:
            out = parse_json_loose(self.llm.generate(prompt, want_json=True))
        except Exception:
            return None
        arm = out.get("腕")
        if arm in ARMS:
            return RouteDecision([arm], "模型", out.get("理由", "模型判断"))
        return None
