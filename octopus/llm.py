"""本机 Ollama 的极简客户端（只用 Python 标准库，不装额外的包）。

Ollama 是一个在自己电脑上跑开源模型的工具：https://ollama.com
装好后在命令行执行：  ollama pull qwen3-vl:8b   （模型名以 Ollama 官网当时的列表为准）
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request


class LocalLLM:
    def __init__(self, cfg: dict):
        m = cfg.get("本地模型", {})
        self.enabled = bool(m.get("启用"))
        self.base = m.get("地址", "http://127.0.0.1:11434").rstrip("/")
        self.vision_model = m.get("视觉模型", "")
        self.text_model = m.get("文字模型", "")
        self.timeout = int(m.get("超时秒数", 180))
        self._alive = None

    def available(self) -> bool:
        """模型服务是否真的能连上（结果缓存，避免每次都等超时）。"""
        if not self.enabled:
            return False
        if self._alive is None:
            try:
                with urllib.request.urlopen(self.base + "/api/tags", timeout=3) as r:
                    self._alive = r.status == 200
            except (urllib.error.URLError, OSError, TimeoutError):
                self._alive = False
        return self._alive

    def generate(self, prompt: str, images: list[bytes] | None = None, model: str | None = None,
                 want_json: bool = True) -> str:
        body = {
            "model": model or (self.vision_model if images else self.text_model),
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0},          # 识别类任务要稳定，不要发挥
        }
        if want_json:
            body["format"] = "json"
        if images:
            body["images"] = [base64.b64encode(b).decode() for b in images]
        req = urllib.request.Request(
            self.base + "/api/generate",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8")).get("response", "")


def parse_json_loose(text: str) -> dict:
    """模型偶尔会在 JSON 外面多说几句，这里尽量把 JSON 抠出来。"""
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text or "", re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return {}
