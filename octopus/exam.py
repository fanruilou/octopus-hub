"""给腕考试：每条腕一套固定题，改动之后跑一遍，看有没有"修好一处、坏了另一处"。

表单腕计分：
  - 期望字段：识别结果和标准答案一致才得分
  - 必须低置信字段：这些是故意埋的错，腕必须把它们的置信度压到"需复核"以下才得分
    （考的是"知道自己不知道"，这对安全类数据比认得准更重要）
语义腕计分：查出的套话、模糊词要和标准答案一致；没把握的要标"需要复核"，有把握的不能一律喊人看
"""
from __future__ import annotations

import json

from .arms.base import Task
from .arms.form_arm import FormArm
from .arms.semantic_arm import SemanticArm
from .config import load_config, resolve
from .llm import LocalLLM


def run_form_exam(path="evals/表单腕_考试题.json", config_path=None, verbose=True) -> dict:
    cfg = load_config(config_path)
    cfg = {**cfg, "表单腕": {**cfg.get("表单腕", {}), "识别后端": "paste"}}   # 考试只考规则部分，结果可复现
    review_th = float(cfg.get("置信度阈值", {}).get("需复核", 0.85))
    arm = FormArm(cfg, LocalLLM({}), None)
    exam = json.loads(resolve(path).read_text(encoding="utf-8"))

    total = got = 0
    report = []
    for q in exam["题目"]:
        r = arm.handle(Task(text=q["输入"], options={"模板": exam.get("模板")}))
        fails = []
        for k, want in q.get("期望", {}).items():
            total += 1
            if str(r.conclusion.get(k, "")) == str(want):
                got += 1
            else:
                fails.append(f"{k}：期望'{want}'，得到'{r.conclusion.get(k, '')}'")
        for k in q.get("必须低置信字段", []):
            total += 1
            c = r.field_confidence.get(k, 0.0)
            if c < review_th:
                got += 1
            else:
                fails.append(f"{k}：应该标为需复核，但置信度是{c}")
        report.append({"题目": q["名称"], "失分": fails})
        if verbose:
            print(("✓ " if not fails else "✗ ") + q["名称"])
            for f in fails:
                print("    " + f)
    score = round(100 * got / max(total, 1), 1)
    if verbose:
        print(f"\n表单腕得分：{got}/{total} = {score} 分")
    return {"得分": score, "明细": report}


def run_semantic_exam(path="evals/语义腕_考试题.json", config_path=None, verbose=True) -> dict:
    cfg = load_config(config_path)
    review_th = float(cfg.get("置信度阈值", {}).get("需复核", 0.85))
    arm = SemanticArm(cfg, LocalLLM({}), None)
    total = got = 0
    report = []
    for q in json.loads(resolve(path).read_text(encoding="utf-8"))["题目"]:
        r = arm.handle(Task(text=q.get("文字", ""), fields=q.get("字段", {}), options={"上游置信度": q.get("上游置信度", {})}))
        r.finalize(review_th)
        parts = [v for v in r.conclusion.values() if isinstance(v, dict)]
        real = {"套话": [w for p in parts for w in p["套话"]], "模糊词": [w for p in parts for w in p["模糊词"]], "需要复核": r.needs_review}
        fails = [f"{k}：期望{q[k]}，得到{real[k]}（把握 {r.confidence}）" for k in real if real[k] != q[k]]
        total += len(real); got += len(real) - len(fails)
        report.append({"题目": q["名称"], "失分": fails})
        if verbose:
            print(("✓ " if not fails else "✗ ") + q["名称"])
            for f in fails:
                print("    " + f)
    score = round(100 * got / max(total, 1), 1)
    if verbose:
        print(f"\n语义腕得分：{got}/{total} = {score} 分")
    return {"得分": score, "明细": report}
