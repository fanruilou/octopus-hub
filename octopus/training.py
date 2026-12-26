"""夜间整理：把白天的纠错日志整理成训练数据。

为什么要"混入旧数据"：只拿纠错过的样本去微调，模型会学会新的、忘掉旧的（灾难性遗忘）。
所以导出时，除了纠正过的样本，还按比例混入一些"人看过、没改、直接用了"的正确样本，
相当于睡觉时把旧记忆也重放一遍。

输出是 JSONL，每行一条 {"指令", "输入", "输出"}，大多数 LoRA 微调工具都能直接吃这种格式。
注意：照片本身不在黑板里保存（隐私考虑），所以照片来源的样本只导出文字部分，
如果将来要训练视觉识别，需要另外把允许留存的照片整理到 data/samples 里。
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from .blackboard import Blackboard

INSTRUCTION_FORM = "把下面手填表格的内容整理成规定字段，输出 JSON。"


def export_training(bb: Blackboard, out_path: Path, arm: str = "表单腕", replay_ratio: float = 1.0,
                    seed: int = 7) -> dict:
    corrected_ids = {c["receipt_id"] for c in bb.corrections(arm)}
    rows = bb.conn.execute(
        "SELECT r.id, r.body, q.text FROM receipts r JOIN requests q ON r.request_id = q.id "
        "WHERE r.arm=? AND r.status='完成' AND r.parent_id=''", (arm,)
    ).fetchall()

    corrected, confirmed = [], []
    for row in rows:
        body = json.loads(row["body"])
        fields = {k: v for k, v in body["conclusion"].items()
                  if not k.startswith("_") and k not in ("内网录入文本", "表格行", "摘要")}
        sample = {"指令": INSTRUCTION_FORM, "输入": row["text"] or "（来源为照片，原图未留存）",
                  "输出": json.dumps(fields, ensure_ascii=False), "回执编号": row["id"]}
        if row["id"] in corrected_ids:
            corrected.append(sample)
        elif not body.get("needs_review"):
            confirmed.append(sample)              # 人确认过、无需复核的，当作"旧记忆"

    random.Random(seed).shuffle(confirmed)
    replay = confirmed[: int(len(corrected) * replay_ratio)]
    data = corrected + replay
    random.Random(seed).shuffle(data)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for s in data:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    return {"纠正样本": len(corrected), "回放样本": len(replay), "输出文件": str(out_path)}
