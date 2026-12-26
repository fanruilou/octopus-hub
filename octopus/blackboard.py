"""共享黑板：一个本地 SQLite 文件，所有腕在这里留痕。

四张表：
  requests     每次请求（只存文字摘要和文件名，不复制照片本身）
  receipts     每条腕的回执
  corrections  人工纠正（这就是将来"夜间整理"微调用的训练数据）
  traces       中枢的决策轨迹：为什么分给这条腕、为什么没往下传
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path

from .receipt import Receipt

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY, created_at TEXT, text TEXT, files TEXT, compliance_ok INTEGER
);
CREATE TABLE IF NOT EXISTS receipts (
    id TEXT PRIMARY KEY, request_id TEXT, arm TEXT, parent_id TEXT,
    confidence REAL, needs_review INTEGER, status TEXT, created_at TEXT, body TEXT
);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT, receipt_id TEXT, arm TEXT,
    field TEXT, old_value TEXT, new_value TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT, step TEXT, detail TEXT, created_at TEXT
);
"""


def _now():
    return datetime.now().isoformat(timespec="seconds")


class Blackboard:
    def __init__(self, db_path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA secure_delete=ON")      # 撤回、改掉的内容在数据库文件里也一起抹掉
        self.conn.executescript(SCHEMA)

    # —— 请求 ——
    def new_request(self, text: str, files: list[str], compliance_ok: bool) -> str:
        rid = uuid.uuid4().hex[:12]
        with self._lock:
            self.conn.execute(
                "INSERT INTO requests VALUES (?,?,?,?,?)",
                (rid, _now(), (text or "")[:2000], json.dumps(files, ensure_ascii=False), int(compliance_ok)),
            )
            self.conn.commit()
        return rid

    # —— 回执 ——
    def post(self, r: Receipt):
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO receipts VALUES (?,?,?,?,?,?,?,?,?)",
                (r.id, r.request_id, r.arm, r.parent_id, r.confidence,
                 int(r.needs_review), r.status, r.created_at, r.to_json()),
            )
            self.conn.commit()

    def get(self, receipt_id: str) -> Receipt | None:
        row = self.conn.execute("SELECT body FROM receipts WHERE id=?", (receipt_id,)).fetchone()
        return Receipt.from_json(row["body"]) if row else None

    def receipts_of(self, request_id: str) -> list[Receipt]:
        rows = self.conn.execute(
            "SELECT body FROM receipts WHERE request_id=? ORDER BY created_at, rowid", (request_id,)
        ).fetchall()
        return [Receipt.from_json(r["body"]) for r in rows]

    def recent(self, arm: str | None = None, limit: int = 20) -> list[Receipt]:
        """给腕"看信息素"用：查别的腕最近留下的痕迹。"""
        if arm:
            rows = self.conn.execute(
                "SELECT body FROM receipts WHERE arm=? ORDER BY created_at DESC LIMIT ?", (arm, limit)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT body FROM receipts ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [Receipt.from_json(r["body"]) for r in rows]

    # —— 纠正 ——
    def correct(self, receipt_id: str, field: str, new_value: str) -> bool:
        r = self.get(receipt_id)
        if r is None:
            return False
        old = r.conclusion.get(field)
        if str(old) == str(new_value):
            return False
        r.conclusion[field] = new_value
        r.field_confidence[field] = 1.0          # 人改过的字段视为确定
        r.notes.append(f"字段「{field}」已人工纠正")
        with self._lock:
            self.conn.execute(
                "INSERT INTO corrections (receipt_id, arm, field, old_value, new_value, created_at) VALUES (?,?,?,?,?,?)",
                (receipt_id, r.arm, field, json.dumps(old, ensure_ascii=False), str(new_value), _now()),
            )
            self.conn.commit()
        self.post(r)
        return True

    def corrections(self, arm: str | None = None) -> list[dict]:
        q = "SELECT * FROM corrections" + (" WHERE arm=?" if arm else "") + " ORDER BY id"
        rows = self.conn.execute(q, (arm,) if arm else ()).fetchall()
        return [dict(r) for r in rows]

    # —— 轨迹 ——
    def trace(self, request_id: str, step: str, detail: str = ""):
        with self._lock:
            self.conn.execute(
                "INSERT INTO traces (request_id, step, detail, created_at) VALUES (?,?,?,?)",
                (request_id, step, detail, _now()),
            )
            self.conn.commit()

    def traces_of(self, request_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT step, detail, created_at FROM traces WHERE request_id=? ORDER BY id", (request_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    # —— 统计 ——
    def stats(self) -> dict:
        c = self.conn
        per_arm = c.execute(
            "SELECT arm, COUNT(*) n, ROUND(AVG(confidence),3) avg_conf, SUM(needs_review) review "
            "FROM receipts GROUP BY arm"
        ).fetchall()
        corr = c.execute("SELECT arm, field, COUNT(*) n FROM corrections GROUP BY arm, field ORDER BY n DESC").fetchall()
        return {
            "请求数": c.execute("SELECT COUNT(*) FROM requests").fetchone()[0],
            "各腕": [dict(r) for r in per_arm],
            "纠正最多的字段": [dict(r) for r in corr[:10]],
        }
