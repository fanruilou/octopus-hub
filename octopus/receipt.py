"""统一回执：每条腕干完活都交回同一种格式的结果。

中枢不需要懂每条腕内部怎么做，只看回执：
  结论      —— 结构化结果（字典）
  字段置信度 —— 每个字段单独的把握（0~1），没有字段的腕可以留空
  置信度    —— 整体把握，默认取字段置信度里最低的那个（短板原则）
  依据      —— 为什么这么判断，便于人追溯
  需要复核  —— 是否必须人看一眼
  提示      —— 给人看的提醒（例如"请核对识别内容"）
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime


@dataclass
class Receipt:
    arm: str                                   # 哪条腕出的
    conclusion: dict = field(default_factory=dict)
    field_confidence: dict = field(default_factory=dict)
    confidence: float = 0.0
    evidence: list = field(default_factory=list)
    needs_review: bool = True
    notes: list = field(default_factory=list)
    status: str = "完成"                        # 完成 / 未接入 / 失败 / 需人工
    request_id: str = ""
    parent_id: str = ""                        # 腕间直连时，上游回执的编号
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def finalize(self, review_threshold: float):
        """算整体置信度，并决定要不要人工复核。"""
        if self.field_confidence:
            self.confidence = round(min(self.field_confidence.values()), 3)
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        self.needs_review = self.status != "完成" or self.confidence < review_threshold
        return self

    def low_fields(self, threshold: float):
        return [k for k, v in self.field_confidence.items() if v < threshold]

    # —— 中文键名的对外格式，和说明文档里的样子一致 ——
    def to_public(self) -> dict:
        return {
            "回执编号": self.id,
            "腕": self.arm,
            "状态": self.status,
            "结论": self.conclusion,
            "字段置信度": self.field_confidence,
            "置信度": self.confidence,
            "依据": self.evidence,
            "需要复核": self.needs_review,
            "提示": self.notes,
            "上游回执": self.parent_id or None,
            "时间": self.created_at,
        }

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str) -> "Receipt":
        return cls(**json.loads(s))
