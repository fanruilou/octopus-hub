"""表单腕：把手填表格（照片或粘贴文字）整理成内网软件要的格式。

步骤：
  1. 读：用一个或两个读取器把内容读成"字段→原始值"
  2. 双读核对：两边都读到时逐字段比对，不一致就降置信度并把两个值都列出来
  3. 规范化 + 校验：日期统一格式、选项对齐、编码格式检查、数值范围检查
  4. 排版：按内网软件的栏目顺序输出可直接复制的文本
原则：宁可多标"请核对"，也不悄悄替人改数。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from functools import lru_cache

from ..config import resolve
from ..receipt import Receipt
from ..router import IMAGE_EXT, looks_like_form_text, _ext
from .base import Arm, Task
from .form_reader import MockReader, OllamaVisionReader, PasteReader

CHECK_NOTE = "识别内容仅供参考，录入内网前请对照原表逐项核对。"


@lru_cache(maxsize=16)
def load_template(path: str) -> dict:
    with open(resolve(path), encoding="utf-8") as f:
        t = json.load(f)
    t["_路径"] = path
    return t


# ———————————————— 规范化与校验 ————————————————
def norm_date(v: str, fmt: str):
    """返回 (规范后的值, 把握系数, 说明)。把握系数会乘到读取把握上。"""
    s = (v or "").strip()
    s = s.replace("年", "-").replace("月", "-").replace("日", "").replace("号", "")
    s = re.sub(r"[./／\\ ]", "-", s).strip("-")
    parts = [p for p in s.split("-") if p]
    try:
        if len(parts) == 3:
            y, m, d = (int(p) for p in parts)
            if y < 100:
                y += 2000
            return date(y, m, d).strftime(fmt), 1.0, ""
        if len(parts) == 2:                      # 只写了月日，年份按今年补
            m, d = (int(p) for p in parts)
            return date(date.today().year, m, d).strftime(fmt), 0.85, "原表没写年份，已按今年补全"
    except (ValueError, TypeError):
        pass
    return v, 0.3, f"日期'{v}'无法识别"


def norm_option(v: str, options: list[str]):
    s = (v or "").strip()
    if s in options:
        return s, 1.0, ""
    hits = [o for o in options if s and (s in o or o in s)]
    if len(hits) == 1:
        return hits[0], 0.95, f"'{s}'按'{hits[0]}'处理"
    return s, 0.4, f"'{s}'不在可选项里（{'/'.join(options)}）"


def norm_pattern(v: str, pattern: str, desc: str):
    s = (v or "").strip().upper()
    s = re.sub(r"\s*[—–－_~·]+\s*|\s+", "-", s)      # 各种横线、空格统一成短横线
    s = re.sub(r"-{2,}", "-", s)
    if re.match(pattern, s):
        changed = s != (v or "").strip()
        return s, (0.95 if changed else 1.0), (f"'{v}'规范为'{s}'" if changed else "")
    return s, 0.4, f"'{v}'不符合格式：{desc}"


def norm_number(v: str, unit: str, rng):
    s = (v or "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return s, 0.3, f"'{s}'里没找到数字"
    num = float(m.group(0))
    rest = s[m.end():].strip()
    note, factor = "", 1.0
    if unit and rest and rest.lower() != unit.lower():
        note, factor = f"单位写的是'{rest}'，模板要求'{unit}'，请确认是否需要换算", 0.5
    if rng and not (rng[0] <= num <= rng[1]):
        note = (note + "；" if note else "") + f"数值{num}超出合理范围{rng[0]}~{rng[1]}"
        factor = min(factor, 0.4)
    text = m.group(0)
    return text, factor, note


def same_value(a: str, b: str) -> bool:
    k = lambda s: re.sub(r"[\s，,。.；;:：\-—]", "", str(s or "")).lower()
    return k(a) == k(b)


class FormArm(Arm):
    name = "表单腕"

    def __init__(self, cfg, llm, bb):
        super().__init__(cfg, llm, bb)
        fc = cfg.get("表单腕", {})
        self.default_template = fc.get("默认模板", "templates/巡查表_示例.json")
        self.backend = fc.get("识别后端", "auto")
        self.double_check = bool(fc.get("双读核对", True))

    # ———————————————— 读 ————————————————
    def _readings(self, task: Task, template: dict, notes: list) -> list[tuple[str, dict]]:
        images = [f for f in task.files if _ext(f.name) in IMAGE_EXT]
        pasted = task.text if looks_like_form_text(task.text) else ""
        use_vision = self.backend in ("auto", "ollama") and images and self.llm.available()
        readings = []

        if self.backend == "mock":
            return [(MockReader.name, MockReader().read(b"", template))]

        if pasted and self.backend in ("auto", "paste", "ollama"):
            readings.append((PasteReader.name, PasteReader().read(pasted, template)))

        if use_vision and (not readings or self.double_check):
            reader = OllamaVisionReader(self.llm)
            for img in images[:1]:              # 一次处理一张；多页表以后再扩展
                readings.append((reader.name, reader.read(img.data, template)))

        if images and not use_vision and not pasted:
            if self.backend == "ollama" or self.llm.enabled:
                notes.append("本地视觉模型连不上（Ollama 没启动或模型没下载）。")
            notes.append("当前没有可用的识图模型：请在手机相册里'提取文字'，把文字粘贴到输入框再提交。")
        return readings

    # ———————————————— 规范化（每个读取结果先各自规范，再比对） ————————————————
    @staticmethod
    def _normalize(f: dict, raw: str, date_fmt: str):
        typ = f.get("类型", "文本")
        if typ == "日期":
            return norm_date(raw, date_fmt)
        if typ == "选项":
            return norm_option(raw, f.get("选项", []))
        if typ == "格式":
            return norm_pattern(raw, f.get("正则", ".*"), f.get("格式说明", ""))
        if typ == "数值":
            return norm_number(raw, f.get("单位", ""), f.get("范围"))
        return raw, 1.0, ""

    # ———————————————— 合并 + 双读核对 ————————————————
    @staticmethod
    def _merge(readings, evidence: list) -> dict:
        """readings: [(来源, {字段: (规范值, 把握, 说明, 原始值)})]，返回 {字段: (值, 把握, 说明)}"""
        merged = {}
        if len(readings) == 1:
            src, data = readings[0]
            for k, (v, c, why, raw) in data.items():
                merged[k] = (v, c, why)
                evidence.append(f"{k}：{src}读到'{raw}'")
            return merged
        (sa, a), (sb, b) = readings[0], readings[1]
        for k in list(a) + [x for x in b if x not in a]:
            va, ca, wa, ra = a.get(k, ("", 0.0, "", ""))
            vb, cb, wb, rb = b.get(k, ("", 0.0, "", ""))
            if va and vb and same_value(va, vb):
                merged[k] = (va, min(0.98, max(ca, cb) + 0.05), wa if ca >= cb else wb)
                evidence.append(f"{k}：两种方式读到一致'{va}'")
            elif va and vb:
                # 不一致：取把握更高的那个，但置信度压低，逼人去看
                v, why = (va, wa) if ca >= cb else (vb, wb)
                merged[k] = (v, min(0.5, ca, cb), why)
                evidence.append(f"{k}：两边不一致——{sa}'{ra}' / {sb}'{rb}'，暂取'{v}'，请看原表")
            else:
                v, c, why, raw, src = (va, ca, wa, ra, sa) if va else (vb, cb, wb, rb, sb)
                merged[k] = (v, c * 0.9, why)
                evidence.append(f"{k}：只有{src}读到'{raw}'")
        return merged

    # ———————————————— 主入口 ————————————————
    def handle(self, task: Task) -> Receipt:
        template = load_template(task.options.get("模板") or self.default_template)
        date_fmt = template.get("内网格式", {}).get("日期格式", "%Y-%m-%d")
        notes, evidence = [], []

        readings = self._readings(task, template, notes)
        if not readings:
            return self.receipt(task, status="需人工", notes=notes or ["没有收到表格照片或表格文字。"])
        evidence.append("读取方式：" + " + ".join(src for src, _ in readings))

        specs = {f["名"]: f for f in template["字段"]}
        normalized = []
        for src, data in readings:
            nd = {}
            for name, (raw, conf) in data.items():
                if name in specs and raw:
                    val, k, why = self._normalize(specs[name], raw, date_fmt)
                    nd[name] = (val, round(conf * k, 3), why, raw)
            normalized.append((src, nd))
        merged = self._merge(normalized, evidence)

        conclusion, field_conf = {}, {}
        for f in template["字段"]:
            name = f["名"]
            if name not in merged:
                if f.get("必填"):
                    conclusion[name] = ""
                    field_conf[name] = 0.0
                    notes.append(f"必填项「{name}」没有读到")
                continue
            val, conf, why = merged[name]
            conclusion[name] = val
            field_conf[name] = round(conf, 3)
            if why:
                evidence.append(f"{name}：{why}")

        conclusion["_模板"] = template["_路径"]
        self.render(conclusion, template)
        notes.append(CHECK_NOTE)
        return self.receipt(task, conclusion=conclusion, field_confidence=field_conf,
                            evidence=evidence, notes=notes, status="完成")

    # ———————————————— 排版：生成可复制的内网格式 ————————————————
    @staticmethod
    def render(conclusion: dict, template: dict | None = None):
        template = template or load_template(conclusion.get("_模板"))
        fmt = template.get("内网格式", {})
        order = fmt.get("字段顺序") or [f["名"] for f in template["字段"]]
        empty = fmt.get("空值写法", "")
        units = {f["名"]: f.get("单位", "") for f in template["字段"]}
        vals = []
        for k in order:
            v = conclusion.get(k, "")
            v = f"{v}" if v not in (None, "") else empty
            if v != empty and units.get(k):
                v = f"{v}{units[k]}"
            vals.append((k, v))
        conclusion["内网录入文本"] = "\n".join(f"{k}：{v}" for k, v in vals)
        conclusion["表格行"] = "\t".join(v for _, v in vals)
        filled = sum(1 for _, v in vals if v != empty)
        conclusion["摘要"] = f"{template.get('名称', '表格')}：{filled}/{len(vals)} 栏有内容"
        return conclusion

    def rerender(self, r: Receipt) -> Receipt:
        """人工纠正某个字段后，重新生成复制文本。"""
        self.render(r.conclusion)
        return r


def template_fields(path: str) -> list[str]:
    return [f["名"] for f in load_template(path)["字段"]]
