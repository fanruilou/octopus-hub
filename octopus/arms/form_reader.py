"""表单腕的"感受器"：几种把照片/文字读成"字段→原始值"的办法。

每个读取器返回 {字段名: (原始值, 读取把握)}，把握在 0~1 之间。
后面的校验、规范化、双读核对都在 form_arm.py 里统一做，读取器只管"读"。
"""
from __future__ import annotations

import io
import re

from ..llm import parse_json_loose


# ———————————————— 字段名对照 ————————————————
def _norm_key(s: str) -> str:
    return re.sub(r"[\s:：（）()\[\]【】*]", "", s or "")


def build_alias_map(template: dict) -> dict:
    m = {}
    for f in template["字段"]:
        m[_norm_key(f["名"])] = f["名"]
        for a in f.get("别名", []):
            m.setdefault(_norm_key(a), f["名"])
    return m


def match_field(key: str, alias_map: dict) -> str | None:
    k = _norm_key(key)
    if k in alias_map:
        return alias_map[k]
    # 宽松匹配：纸质表上常写成"巡查日期(年月日)"之类
    best = None
    for alias, name in alias_map.items():
        if len(alias) >= 2 and (alias in k or k in alias):
            if best is None or len(alias) > best[0]:
                best = (len(alias), name)
    return best[1] if best else None


# ———————————————— 读取器 1：粘贴文字 ————————————————
class PasteReader:
    """手机相册"提取文字"后粘贴进来，按"字段：值"逐行解析。不需要任何模型。"""
    name = "粘贴文字"
    base_conf = 0.92        # 文字已经被手机识别过一遍，本身也可能有错，所以不给满分

    def read(self, text: str, template: dict) -> dict:
        alias_map = build_alias_map(template)
        out, last = {}, None
        for raw in (text or "").splitlines():
            line = raw.strip()
            if not line:
                continue
            m = re.match(r"^([^:：]{1,16})[:：]\s*(.*)$", line)
            if m:
                name = match_field(m.group(1), alias_map)
                if name:
                    out[name] = (m.group(2).strip(), self.base_conf)
                    last = name
                    continue
            # 没有冒号的行，当作上一个字段的续行（描述常常写好几行）
            if last and out.get(last):
                v, c = out[last]
                out[last] = ((v + " " + line).strip(), c)
        return out


# ———————————————— 读取器 2：本地视觉模型 ————————————————
SEEN_TO_CONF = {"清楚": 0.9, "模糊": 0.6, "猜测": 0.4, "没看到": 0.0}


def prepare_image(data: bytes, max_side: int = 1600) -> bytes:
    """转正方向、缩小尺寸、转成 JPEG。手机照片动辄几千万像素，直接喂模型又慢又不准。"""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return data
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class OllamaVisionReader:
    name = "视觉模型"

    def __init__(self, llm):
        self.llm = llm

    def read(self, image: bytes, template: dict) -> dict:
        field_lines = []
        for f in template["字段"]:
            hint = ""
            if f.get("类型") == "选项":
                hint = "，只能是：" + "/".join(f["选项"])
            elif f.get("类型") == "日期":
                hint = "，照原样抄写"
            elif f.get("类型") == "数值":
                hint = f"，单位{f.get('单位', '')}"
            field_lines.append(f"- {f['名']}{hint}")
        prompt = (
            "这是一张手填的纸质表格照片。请逐个找出下列栏目里手写的内容，照原样抄写，不要改写、不要补全、不要猜。\n"
            "每个栏目同时给出'看清程度'：清楚 / 模糊 / 猜测 / 没看到。没填或看不到的，值写空字符串、看清程度写'没看到'。\n"
            "栏目：\n" + "\n".join(field_lines) + "\n\n"
            '只输出 JSON，格式：{"栏目名": {"值": "……", "看清程度": "清楚"}, ...}'
        )
        raw = self.llm.generate(prompt, images=[prepare_image(image)], want_json=True)
        data = parse_json_loose(raw)
        out = {}
        names = {f["名"] for f in template["字段"]}
        for k, v in data.items():
            if k not in names:
                continue
            if isinstance(v, dict):
                val = str(v.get("值", "") or "").strip()
                conf = SEEN_TO_CONF.get(str(v.get("看清程度", "")).strip(), 0.5)
            else:
                val, conf = str(v or "").strip(), 0.5
            if val:
                out[k] = (val, conf)
        return out


# ———————————————— 读取器 3：演示用 ————————————————
class MockReader:
    """没装模型时演示整条流程用。返回一份固定的、故意带几处毛病的样例。"""
    name = "演示数据"

    def read(self, _image: bytes, template: dict) -> dict:
        return {
            "巡查日期": ("2026.10.12", 0.9),
            "巡查人": ("张三", 0.9),
            "区域": ("一号", 0.9),
            "位置编码": ("1—B101—C1—1N—M03", 0.6),
            "隐患类别": ("高坠", 0.9),
            "隐患描述": ("二层平台东侧护栏缺失约1.5米，下方为通道", 0.9),
            "整改要求": ("加强管理，尽快整改", 0.9),
            "测量值": ("0.42MPa", 0.6),
        }
