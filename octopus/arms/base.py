"""所有腕的公共部分。新增一条腕：继承 Arm，写 name 和 handle()，再到 arms/__init__.py 里登记。"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..receipt import Receipt


@dataclass
class InFile:
    name: str
    data: bytes


@dataclass
class Task:
    text: str = ""
    files: list[InFile] = field(default_factory=list)
    fields: dict = field(default_factory=dict)      # 腕间直连时，上游传下来的字段
    options: dict = field(default_factory=dict)     # 例如 {"模板": "..."}
    request_id: str = ""
    parent_id: str = ""


class Arm:
    name = "未命名腕"

    def __init__(self, cfg: dict, llm, blackboard):
        self.cfg = cfg
        self.llm = llm
        self.bb = blackboard

    def handle(self, task: Task) -> Receipt:
        raise NotImplementedError

    def receipt(self, task: Task, **kw) -> Receipt:
        return Receipt(arm=self.name, request_id=task.request_id, parent_id=task.parent_id, **kw)
