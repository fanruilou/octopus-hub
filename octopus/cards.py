"""经验卡片：把专家的默会知识存成一张张可追溯、可撤回的卡片。

一张卡片 = 场景 + 内容（看什么、说明什么、怎么做、为什么、新人常见错误）
         + 原话（一字不改的出处）+ 证据（眼动片段、访谈时间）+ 贡献者 + 观点归属（共识 / 少数意见）

状态流转（只有贡献者本人能把卡片从"待本人审核"推进到"本人已确认"）：
  草稿 ──整理──▶ 待本人审核 ──本人确认──▶ 本人已确认 ──共享──▶ 已共享
    任何时候本人都可以 ──撤回──▶ 已撤回（内容清空，只留编号和审核记录）
    确认过的卡片（共享了没有都一样），不管谁改了内容 ──▶ 退回待本人审核，本人重新确认才恢复

检索时只用"本人已确认"和"已共享"的卡片；草稿、待审核、已撤回的一律不出现在回答里。
这些规则由 exam_cards.py 考试检查，改代码后跑 python -m octopus exam。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import uuid
from collections import Counter
from datetime import date, datetime, timedelta

FORMAT = "经验卡片/1"
TYPES = ["观察要点", "判断依据", "操作做法", "经验法则", "反例与教训", "不同意见"]
CONTENT_KEYS = ["看什么", "看到什么说明什么", "然后怎么做", "为什么", "新人常见错误"]
STATES = ["草稿", "待本人审核", "本人已确认", "已共享", "已撤回"]
USABLE = ("本人已确认", "已共享")
SIGN = ["实名", "代号", "匿名"]
SCOPES = ["仅本人", "培训组", "单位内", "经验交换仓库"]
KINDS = ["共识", "少数意见", "待定"]
ID_RE = re.compile(r"EXP-\d{8}-[0-9a-f]{6}")

# "修改"只能动这些。其余的要么是出处，要么只能由本人在确认时决定，谁都不能用"修改"绕过去
EDITABLE = {"类型", "观点归属", "场景.任务", "场景.对象", "场景.条件"} | {f"内容.{k}" for k in CONTENT_KEYS}
LOCKED = {
    "贡献者": "贡献者不能改。认错了人，请撤回这张卡片，重新整理",
    "署名方式": "署名方式只能由贡献者本人在确认时选",
    "共享范围": "共享范围只能由贡献者本人在确认时选",
    "原话": "原话是出处，一字不能改",
    "证据": "证据是出处，不能改",
}

# 证据里可以随卡片公开的文字。别的文字（会话、视频、访谈包、文件……）都是文件名，里面常有代号，甚至真名
PLAIN_TEXT = {"兴趣区", "动作", "在看", "片段", "段落", "回看时看"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY, status TEXT, contributor TEXT, task TEXT, object TEXT,
    created_at TEXT, updated_at TEXT, body TEXT
);
CREATE TABLE IF NOT EXISTS card_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT, action TEXT, by_whom TEXT, detail TEXT, created_at TEXT
);
"""


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _stamp():
    return datetime.now().isoformat(timespec="milliseconds")


def new_id() -> str:
    return f"EXP-{date.today():%Y%m%d}-{uuid.uuid4().hex[:6]}"


def blank_card(**kw) -> dict:
    c = {
        "卡片编号": new_id(), "格式": FORMAT, "类型": "观察要点",
        "场景": {"任务": "", "对象": "", "条件": ""},
        "内容": {k: "" for k in CONTENT_KEYS},
        "原话": [],                 # [{"文本": 一字不改, "出处": "访谈包 E1 2026-10-20 录音 12.3–15.8 秒"}]
        "证据": {"眼动": [], "动作": [], "访谈": [], "文章": []},
        "贡献者": [],               # [{"代号": "E1", "角色": "专家"}]
        "观点归属": "待定",          # 共识 / 少数意见 / 待定
        "相关卡片": [],             # [{"编号": ..., "关系": "不同做法 / 补充 / 反驳"}]
        "标签": [],
        "状态": "草稿",
        "署名方式": "代号",
        "共享范围": "仅本人",
        "保存至": str(date.today() + timedelta(days=3 * 365)),
        "整理方式": "",             # 本地模型 / 规则 / 人工
        "审核记录": [],
        "创建": _now(), "更新": _now(),
    }
    for k, v in kw.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


def _rows(v) -> list:
    return v if isinstance(v, list) else []


def normalize(card: dict) -> dict:
    """把外来的卡片（眼动种子、模型输出）补齐成完整格式，丢掉不认识的值。"""
    c = blank_card()
    for k in ("卡片编号", "类型", "原话", "贡献者", "观点归属", "相关卡片", "标签", "状态", "署名方式",
              "共享范围", "保存至", "整理方式", "审核记录", "来源", "待访谈问题", "说看对照"):
        if card.get(k) not in (None, ""):
            c[k] = card[k]
    for k in ("场景", "内容", "证据"):
        if isinstance(card.get(k), dict):
            c[k].update({kk: vv if k == "证据" or isinstance(vv, str) else str(vv) for kk, vv in card[k].items() if vv is not None})
    if c["类型"] not in TYPES:
        c["类型"] = "观察要点"
    if c["状态"] not in STATES:
        c["状态"] = "草稿"
    if c["署名方式"] not in SIGN:
        c["署名方式"] = "代号"
    if c["共享范围"] not in SCOPES:
        c["共享范围"] = "仅本人"
    if c["观点归属"] not in KINDS:
        c["观点归属"] = "待定"
    if not ID_RE.fullmatch(str(c["卡片编号"])):
        c["来源编号"] = c["卡片编号"]; c["卡片编号"] = new_id()
    c["原话"] = [{"文本": str(q.get("文本") or ""), "出处": str(q.get("出处") or "")} if isinstance(q, dict) else {"文本": str(q), "出处": ""}
               for q in _rows(c["原话"]) if q]
    c["贡献者"] = [{**p, "代号": str(p.get("代号") or "")} if isinstance(p, dict) else {"代号": str(p)} for p in _rows(c["贡献者"]) if p]
    c["审核记录"] = [{k: str(r.get(k, "")) for k in ("时间", "操作", "人")} for r in _rows(c["审核记录"]) if isinstance(r, dict)]
    c["标签"] = [str(t) for t in _rows(c["标签"])]
    for k in ("相关卡片", "说看对照"):
        if k in c:
            c[k] = [x for x in _rows(c[k]) if isinstance(x, dict)]
    c["证据"] = {k: [e for e in _rows(v) if isinstance(e, dict)] for k, v in c["证据"].items()}
    c["格式"] = FORMAT
    return c


def card_text(c: dict) -> str:
    """检索用的全文：场景、内容、原话、标签。"""
    parts = [c["场景"].get("任务", ""), c["场景"].get("对象", ""), c["场景"].get("条件", ""), c["类型"]]
    parts += [c["内容"].get(k, "") for k in CONTENT_KEYS]
    parts += [q.get("文本", "") for q in c.get("原话", [])]
    parts += c.get("标签", [])
    return " ".join(p for p in parts if p)


def grams(s: str) -> list[str]:
    """中文按字的二元组切分，英文数字按词。不需要分词库。"""
    s = re.sub(r"\s+", " ", s.lower())
    out = re.findall(r"[a-z0-9]+", s)
    han = re.sub(r"[^一-鿿]", " ", s)
    for seg in han.split():
        out += [seg[i:i + 2] for i in range(len(seg) - 1)] or [seg]
    return out


class CardStore:
    def __init__(self, conn, lock: threading.Lock | None = None):
        self.conn = conn
        self._lock = lock or threading.Lock()
        self.conn.executescript(SCHEMA)
        self._heal_old_withdrawals()

    def _heal_old_withdrawals(self):
        """0.2 版撤回时，操作记录和旧回答里还留着原来的话。升级后第一次启动补清一次，并重排数据库文件，抹掉残留。"""
        if self.conn.execute("PRAGMA user_version").fetchone()[0] >= 21:
            return
        try:
            for r in self.conn.execute("SELECT id FROM cards WHERE status='已撤回'").fetchall():
                self._wipe_traces(r[0])
            self.conn.commit()
            self.conn.execute("VACUUM")
            self.conn.execute("PRAGMA user_version=21")
        except sqlite3.OperationalError:
            pass                                 # 数据库正被别的程序占用：下次启动再补

    # —— 读写 ——
    def _save(self, c: dict):
        c["更新"] = _stamp()
        who = "、".join(p.get("代号", "") for p in c["贡献者"])
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO cards VALUES (?,?,?,?,?,?,?,?)",
                              (c["卡片编号"], c["状态"], who, c["场景"].get("任务", ""), c["场景"].get("对象", ""),
                               c.get("创建", _now()), c["更新"], json.dumps(c, ensure_ascii=False)))
            self.conn.commit()

    def _event(self, cid, action, by, detail=""):
        with self._lock:
            self.conn.execute("INSERT INTO card_events (card_id, action, by_whom, detail, created_at) VALUES (?,?,?,?,?)",
                              (cid, action, by, detail, _now()))
            self.conn.commit()

    def get(self, cid: str) -> dict | None:
        row = self.conn.execute("SELECT body FROM cards WHERE id=?", (cid,)).fetchone()
        return json.loads(row["body"]) if row else None

    def list(self, status: str | None = None, who: str | None = None, task: str | None = None) -> list[dict]:
        q, a = "SELECT body FROM cards WHERE 1=1", []
        if status: q += " AND status=?"; a.append(status)
        if who: q += " AND (','||replace(contributor,'、',',')||',') LIKE ?"; a.append(f"%,{who},%")
        if task: q += " AND task=?"; a.append(task)
        rows = self.conn.execute(q + " ORDER BY updated_at DESC", a).fetchall()
        return [json.loads(r["body"]) for r in rows]

    def events(self, cid: str) -> list[dict]:
        rows = self.conn.execute("SELECT action, by_whom, detail, created_at FROM card_events WHERE card_id=? ORDER BY id", (cid,)).fetchall()
        return [dict(r) for r in rows]

    # —— 新建、合并 ——
    def add(self, card: dict, by: str = "系统", note: str = "新建草稿") -> dict:
        c = normalize(card)
        if c["状态"] not in ("草稿", "待本人审核"):
            c["状态"] = "草稿"              # 外面导入的卡片一律从草稿开始，必须重新经本人确认
        old = self.get(c["卡片编号"])
        if old and self._nothing_new(old, c):
            return old                       # 同一份文件又导入了一次：不重复建卡，也不动原来那张
        if old:                              # 编号撞上了、内容不一样：换个新编号，不覆盖原来那张
            c["来源编号"] = c["卡片编号"]; c["卡片编号"] = new_id()
        c["署名方式"], c["共享范围"] = "代号", "仅本人"      # 怎么署名、共享到哪里，只能由本人在确认时选
        c["审核记录"].append({"时间": _now(), "操作": note, "人": by})
        self._save(c); self._event(c["卡片编号"], note, by)
        return c

    @staticmethod
    def _nothing_new(old: dict, new: dict) -> bool:
        """导入的这张里，有没有库里那张没有的东西。"""
        return (old["状态"] != "已撤回" and [p.get("代号") for p in old["贡献者"]] == [p.get("代号") for p in new["贡献者"]]
                and all(q in old["原话"] for q in new["原话"])
                and all(e in old["证据"].get(k, []) for k, es in new["证据"].items() for e in es)
                and all(not v or v == old["内容"].get(k) for k, v in new["内容"].items()))

    def find_mergeable(self, task: str, obj: str, who: str) -> dict | None:
        """同一任务、同一对象、同一贡献者、还没确认的卡片：访谈整理出的内容合并进去，不重复建卡。"""
        if not obj:
            return None
        cands = [c for c in self.list() if c["状态"] in ("草稿", "待本人审核") and c["场景"].get("对象") == obj
                 and [p.get("代号") for p in c["贡献者"]] == [who]]
        cands.sort(key=lambda c: c["场景"].get("任务") != task)      # 同一任务的优先
        return cands[0] if cands else None

    def merge_into(self, target: dict, new: dict, by: str = "系统") -> dict:
        for k in CONTENT_KEYS:
            if not target["内容"].get(k) and new["内容"].get(k):
                target["内容"][k] = new["内容"][k]
        seen = {q["文本"] for q in target["原话"]}
        target["原话"] += [q for q in new.get("原话", []) if q.get("文本") not in seen]
        for k in ("眼动", "动作", "访谈", "文章"):
            target["证据"].setdefault(k, [])
            target["证据"][k] += [e for e in new.get("证据", {}).get(k, []) if e not in target["证据"][k]]
        if target["类型"] == "观察要点" and new.get("类型") in TYPES:
            target["类型"] = new["类型"]
        if new.get("整理方式"):
            target["整理方式"] = new["整理方式"]
        target["状态"] = "待本人审核"
        target["审核记录"].append({"时间": _now(), "操作": "合并访谈内容", "人": by})
        self._save(target); self._event(target["卡片编号"], "合并访谈内容", by)
        return target

    # —— 修改与审核 ——
    def edit(self, cid: str, path: str, value, by: str) -> dict:
        """改一处。path 例如 '内容.为什么'、'类型'、'场景.条件'，能改的见 EDITABLE。"""
        return self.edit_many(cid, {path: value}, by)

    def edit_many(self, cid: str, changes: dict, by: str, seen: str | None = None) -> dict:
        """一次改几处。先全部检查一遍，有一处不许改，整批都不生效。

        本人确认过的卡片，不管谁改、共享了没有，改完都退回"待本人审核"：
        "当前操作人"是自己填的，程序分不清是不是本人，所以只认重新点一次的"本人确认"。"""
        c = self._must(cid)
        if c["状态"] == "已撤回":
            raise ValueError("卡片已撤回，不能修改")
        self._still(c, seen)
        todo = []
        for path, value in changes.items():
            top, _, leaf = str(path or "").partition(".")
            if path not in EDITABLE:
                raise PermissionError(LOCKED.get(top) or f"“{path}”不能修改，能改的只有：{'、'.join(sorted(EDITABLE))}")
            if not isinstance(value, str):
                raise ValueError(f"{path} 只能填文字")
            if path == "类型" and value not in TYPES:
                raise ValueError(f"类型只能是 {TYPES}")
            if path == "观点归属" and value not in KINDS:
                raise ValueError(f"观点归属只能是 {KINDS}")
            old = c[top].get(leaf, "") if leaf else c[top]
            if value != old:
                todo.append((path, top, leaf, old, value))
        if not todo:
            return c
        was = c["状态"]
        for path, top, leaf, old, value in todo:
            if leaf:
                c[top][leaf] = value
            else:
                c[top] = value
            c["审核记录"].append({"时间": _now(), "操作": f"修改 {path}", "人": by})
        if was in USABLE:
            c["状态"] = "待本人审核"
            c["审核记录"].append({"时间": _now(), "操作": f"内容改过，从“{was}”退回待本人审核", "人": by})
        self._save(c)
        for path, _, _, old, value in todo:
            self._event(cid, f"修改 {path}", by, json.dumps({"原": old, "新": value}, ensure_ascii=False))
        if was in USABLE:
            self._event(cid, "退回待本人审核", by, f"原来是{was}")
        return c

    def submit(self, cid: str, by: str) -> dict:
        c = self._must(cid)
        if c["状态"] == "草稿":
            c["状态"] = "待本人审核"
            c["审核记录"].append({"时间": _now(), "操作": "提交本人审核", "人": by})
            self._save(c); self._event(cid, "提交本人审核", by)
        return c

    def confirm(self, cid: str, by: str, sign: str | None = None, scope: str | None = None,
                name: str | None = None, seen: str | None = None) -> dict:
        """本人确认。署名方式、共享范围、实名时显示的名字，都只能在这里定。
        seen 是网页上看到的那一版的"更新"时间：看过之后又被别人改了，就不能直接确认。"""
        c = self._must(cid)
        if not self._is_contributor(c, by):
            raise PermissionError(f"只有贡献者本人（{'、'.join(p.get('代号','') for p in c['贡献者'])}）能确认这张卡片")
        if c["状态"] == "已撤回":
            raise ValueError("卡片已撤回")
        self._still(c, seen)
        if not any(c["内容"].get(k) for k in CONTENT_KEYS):
            raise ValueError("内容还是空的，补上至少一项（看什么 / 为什么 / 怎么做……）再确认")
        if sign:
            if sign not in SIGN: raise ValueError(f"署名方式只能是 {SIGN}")
            c["署名方式"] = sign
        if scope:
            if scope not in SCOPES: raise ValueError(f"共享范围只能是 {SCOPES}")
            c["共享范围"] = scope
        for p in c["贡献者"]:
            if c["署名方式"] != "实名":
                p.pop("姓名", None)          # 没选实名，就不留真名
            elif name and p.get("代号") == by:
                p["姓名"] = str(name).strip()
        c["状态"] = "本人已确认"
        c["审核记录"].append({"时间": _now(), "操作": f"本人确认（署名：{c['署名方式']}，范围：{c['共享范围']}）", "人": by})
        self._save(c); self._event(cid, "本人确认", by, f"{c['署名方式']}/{c['共享范围']}")
        return c

    def share(self, cid: str, by: str) -> dict:
        c = self._must(cid)
        if c["状态"] != "本人已确认":
            raise ValueError("只有本人已确认的卡片才能共享")
        if c["共享范围"] == "仅本人":
            raise ValueError("本人选择了'仅本人'，不能共享；如需共享请本人改共享范围后重新确认")
        c["状态"] = "已共享"
        c["审核记录"].append({"时间": _now(), "操作": f"共享到{c['共享范围']}", "人": by})
        self._save(c); self._event(cid, "共享", by, c["共享范围"])
        return c

    def withdraw(self, cid: str, by: str, reason: str = "") -> dict:
        """撤回：清空内容、原话和证据，只留编号和审核记录。本人或试点负责人都可以操作（负责人代为执行本人的要求）。
        操作记录里的"改前改后"、以前的回答里引用过的话、整理时粘贴的原文，也一起清掉。"""
        c = self._must(cid)
        keep = {k: c[k] for k in ("卡片编号", "格式", "贡献者", "审核记录", "创建")}
        c = blank_card(**keep)
        c["贡献者"] = [{"代号": p.get("代号", "")} for p in keep["贡献者"]]
        c["状态"] = "已撤回"
        c["审核记录"].append({"时间": _now(), "操作": "撤回，内容已清空" + (f"（{reason}）" if reason else ""), "人": by})
        self._save(c); self._event(cid, "撤回", by, reason); self._wipe_traces(cid)
        return c

    def _wipe_traces(self, cid: str):
        with self._lock:
            self.conn.execute("UPDATE card_events SET detail='' WHERE card_id=? AND action LIKE '修改%'", (cid,))
            try:
                rows = self.conn.execute("SELECT id, request_id, body FROM receipts WHERE arm='经验腕' AND body LIKE ?", (f"%{cid}%",)).fetchall()
            except sqlite3.OperationalError:
                rows = []                    # 单独用卡片库、没有黑板时，没有回执这张表
            for r in rows:
                b = json.loads(r["body"]); con = b.get("conclusion", {})
                if con.get("回答"):
                    con["回答"] = "（引用过的卡片已撤回，这条回答已清除）"
                if con.get("卡片"):          # 这是当初整理出这张卡片的那一次：粘贴进来的原文也清掉
                    self.conn.execute("UPDATE requests SET text='' WHERE id=?", (r["request_id"],))
                for k in ("引用卡片", "卡片"):
                    if k in con:
                        con[k] = [x for x in con[k] if x.get("编号") != cid]
                self.conn.execute("UPDATE receipts SET body=? WHERE id=?", (json.dumps(b, ensure_ascii=False), r["id"]))
            self.conn.commit()

    def _must(self, cid):
        c = self.get(cid)
        if not c:
            raise KeyError(f"找不到卡片 {cid}")
        return c

    @staticmethod
    def _still(c, seen):
        if seen and seen != c["更新"]:
            raise ValueError("你打开之后，这张卡片又被改过。请在左边重新点开它，看过新的内容再确认")

    @staticmethod
    def _is_contributor(c, by):
        return any(p.get("代号") == by for p in c["贡献者"])

    # —— 检索 ——
    def search(self, query: str, k: int = 6, asker: str = "") -> list[tuple[float, dict]]:
        """只在本人确认过的卡片里找；共享范围是"仅本人"的，只有本人提问时才用。
        按字二元组的 TF-IDF 余弦相似度排序。"""
        cards = [c for c in self.list() if c["状态"] in USABLE and
                 (c["共享范围"] != "仅本人" or (asker and self._is_contributor(c, asker)))]
        if not cards:
            return []
        docs = [Counter(grams(card_text(c))) for c in cards]
        df = Counter(g for d in docs for g in d)
        N = len(docs)
        idf = {g: math.log(1 + N / df[g]) for g in df}
        qv = Counter(grams(query))

        def vec(d):
            return {g: (1 + math.log(n)) * idf.get(g, math.log(1 + N)) for g, n in d.items()}

        q = vec(qv); qn = math.sqrt(sum(v * v for v in q.values())) or 1
        out = []
        for c, d in zip(cards, docs):
            v = vec(d); vn = math.sqrt(sum(x * x for x in v.values())) or 1
            s = sum(q[g] * v.get(g, 0) for g in q) / (qn * vn)
            if s > 0:
                out.append((round(s, 3), c))
        out.sort(key=lambda x: -x[0])
        return out[:k]

    # —— 对外 ——
    def public_view(self, c: dict) -> dict:
        """导出去的样子。按本人选的署名方式处理贡献者；不管怎么署名，一律不带文件名和操作人：
        文件名里常有代号，甚至真名（例如"张三访谈.json"）。要追溯，凭卡片编号回本单位查。"""
        v = json.loads(json.dumps(c, ensure_ascii=False))
        for p in v["贡献者"]:
            if c["署名方式"] == "匿名":
                p["代号"] = "匿名"
            if c["署名方式"] != "实名":
                p.pop("姓名", None)
        v["贡献者"] = [{k: p[k] for k in ("代号", "角色", "姓名") if k in p} for p in v["贡献者"]]
        for q in v["原话"]:
            m = re.search(r"录音 \S+ 秒（视频 \S+ 秒）$|第 \d+ 段$", q.get("出处") or "")
            q["出处"] = m.group(0) if m else "出处留在本单位，不公开"

        def number(x):
            return x is None or isinstance(x, (int, float))
        v["证据"] = {k: [{n: x for n, x in e.items() if n in PLAIN_TEXT or number(x) or (isinstance(x, list) and all(map(number, x)))}
                        for e in es] for k, es in v["证据"].items()}
        v["审核记录"] = [{"时间": r["时间"], "操作": r["操作"]} for r in c["审核记录"] if r["操作"].startswith(("本人确认", "共享到"))]
        for k in ("说看对照", "待访谈问题", "来源", "来源编号"):      # 只在本单位内部用
            v.pop(k, None)
        return v

    def export_shared(self, scope: str = "经验交换仓库") -> dict:
        cards = [self.public_view(c) for c in self.list(status="已共享") if c["共享范围"] == scope]
        return {"格式": "经验卡片包/1", "导出时间": _now(), "共享范围": scope, "卡片": cards}

    def stats(self) -> dict:
        rows = self.conn.execute("SELECT status, COUNT(*) n FROM cards GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}
