"""经验腕：把专家的访谈、文章、眼动比对整理成经验卡片；回答新人提问时只引用本人确认过的卡片。

两件事：
  整理 —— 输入：回放访谈包（回放访谈页面导出）、眼动比对的卡片种子、专家文章（纯文字）
          输出：卡片草稿，状态"待本人审核"。原话一字不改：模型只负责指出"哪几句话支持这一条"，
          原话由程序从转写里原样摘出来，模型没有机会改写专家说的话。
  提问 —— 输入：新人的问题
          输出：只依据卡片的回答，每句注明卡片编号；多数专家的做法和少数意见分开写，不合并、不评判。

没有本地模型时也能用：整理按"当时在看哪个区域"把话归到卡片里，内容留给人补写；提问按卡片原样列出。
"""
from __future__ import annotations

import json
import re

from ..cards import CONTENT_KEYS, TYPES, CardStore, blank_card, normalize
from ..llm import parse_json_loose
from ..say_look import aliases, check as say_look_check, eye_facts, mentions
from .base import Arm, Task

ASK_PREFIX = re.compile(r"^\s*(问经验|请教|提问)\s*[:：]?\s*")


def who_label(c: dict) -> str:
    if c.get("署名方式") == "匿名":
        return "匿名" + (c["贡献者"][0].get("角色", "") if c["贡献者"] else "")
    names = [p.get("姓名") if c.get("署名方式") == "实名" and p.get("姓名") else p.get("代号", "") for p in c["贡献者"]]
    return "、".join(n for n in names if n) or "未署名"


class ExperienceArm(Arm):
    name = "经验腕"

    def __init__(self, cfg, llm, blackboard):
        super().__init__(cfg, llm, blackboard)
        self.cards = CardStore(blackboard.conn, blackboard._lock) if blackboard is not None else None
        self.ecfg = cfg.get("经验卡片", {})

    # ———————————————————————— 分派 ————————————————————————
    def handle(self, task: Task):
        if self.cards is None:
            return self.receipt(task, status="失败", notes=["经验腕需要黑板数据库。"])
        mode = task.options.get("模式")
        packs = []
        for f in task.files:
            if f.name.lower().endswith(".json"):
                try:
                    packs.append((f.name, json.loads(f.data.decode("utf-8-sig"))))
                except Exception as e:
                    return self.receipt(task, status="失败", notes=[f"{f.name} 不是有效的 JSON：{e}"])
            elif f.name.lower().endswith((".txt", ".md")):
                packs.append((f.name, {"格式": "文章", "文本": f.data.decode("utf-8-sig", "replace")}))
        if packs:
            return self.organize(task, packs)
        if mode == "整理" and task.text.strip():
            return self.organize(task, [("粘贴的文字", {"格式": "文章", "文本": task.text})])
        return self.ask(task)

    # ———————————————————————— 整理 ————————————————————————
    def organize(self, task: Task, packs):
        made, merged, notes, evidence = [], [], [], []
        by = task.options.get("操作人", "整理人")
        for fname, d in packs:
            fmt = d.get("格式", "") if isinstance(d, dict) else ""
            if isinstance(d, list) or fmt == "经验卡片/1" or (isinstance(d, dict) and "卡片" in d and isinstance(d["卡片"], list)):
                seeds = d if isinstance(d, list) else d.get("卡片", [d])
                again = 0
                for s in seeds:
                    new = self._import_seed(s, fname, by)
                    made += new; again += not new
                if again:
                    notes.append(f"{fname}：有 {again} 张以前导入过，没有重复建卡，原来的卡片也没动。")
                evidence.append(f"{fname}：{len(seeds)} 个关注点 → {len(made)} 张个人卡片草稿")
            elif fmt.startswith("回放访谈包"):
                if not d.get("已签同意书并同意录音"):
                    return self.receipt(task, status="需人工", notes=[
                        f"{fname} 没有勾选“被访者已签署知情同意书并同意录音”，已停止整理。请补签后在回放访谈页面勾选再导出。"])
                a, b, how = self._from_interview(fname, d, by)
                made += a; merged += b
                evidence.append(f"{fname}：{len(d.get('转写', []))} 段转写、{len(d.get('标记', []))} 个标记 → 新建 {len(a)} 张、并入 {len(b)} 张（{how}）")
                flags = self._say_look(fname, d, a + b, by)
                if flags:
                    kinds = {}
                    for f in flags:
                        kinds[f["类型"]] = kinds.get(f["类型"], 0) + 1
                    evidence.append("说的和看的对照：" + "，".join(f"{k} {v} 处" for k, v in kinds.items()) + "（已标在卡片上，作为下次访谈的问题）")
                    notes.append("有些地方专家说的和眼动记录不一致。这不是谁错了，往往正是他自己没意识到的经验，请在卡片页面的“说的和看的”里查看，下次访谈时问一问。")
            elif fmt == "文章":
                who = task.options.get("贡献者")
                if not who:
                    return self.receipt(task, status="需人工", notes=["整理文章需要写明贡献者代号（例如 E2），否则卡片没有主人，无法本人审核。"])
                a, how = self._from_article(fname, d["文本"], who, task.options.get("角色", "专家"),
                                            task.options.get("任务", ""), by)
                made += a
                evidence.append(f"{fname}：文章 {len(d['文本'])} 字 → {len(a)} 张草稿（{how}）")
            else:
                notes.append(f"{fname}：认不出的格式（{fmt or '无格式字段'}），跳过。")
        allc = made + merged
        owners = sorted({p.get("代号", "") for c in allc for p in c["贡献者"]})
        summary = (f"整理出 {len(allc)} 张卡片（新建 {len(made)}，并入已有草稿 {len(merged)}），"
                   f"等待 {'、'.join(owners) or '贡献者'} 本人审核") if allc else "没有新的卡片"
        notes.insert(0, "请在“经验卡片”页面请贡献者本人逐张核对：措辞是不是他的意思、原话是否准确；确认前这些卡片不会被用来回答任何问题。")
        r = self.receipt(task, conclusion={"摘要": summary, "卡片": [
            {"编号": c["卡片编号"], "对象": c["场景"].get("对象", ""), "类型": c["类型"], "状态": c["状态"],
             "贡献者": who_label(c)} for c in allc]},
            evidence=evidence, notes=notes)
        r.field_confidence = {"整理忠实度": 0.6}          # 机器整理的一律要本人看
        return r

    def _import_seed(self, s, fname, by):
        """眼动比对的种子：几位专家共同关注的点，拆成每人一张，每人只审核自己的话；彼此标为"同一关注点"。"""
        people = s.get("贡献者") or [{"代号": "未知"}]
        if len(people) <= 1:
            had = self.cards.get(str(s.get("卡片编号") or ""))
            c = self.cards.add(s, by=by, note=f"导入 {fname}")
            return [] if had and had["卡片编号"] == c["卡片编号"] else [c]
        out = []
        for p in people:
            one = json.loads(json.dumps(s, ensure_ascii=False))
            one["贡献者"] = [p]
            one["卡片编号"] = ""
            for kind in ("眼动", "动作"):                    # 眼动、动作证据只留这个人自己的
                ev = (one.get("证据") or {}).get(kind, [])
                one.setdefault("证据", {})[kind] = [e for e in ev if str(e.get("会话", "")).startswith(p.get("代号", "?"))]
            out.append(self.cards.add(one, by=by, note=f"导入 {fname}（{p.get('代号')} 的那一份）"))
        ids = [c["卡片编号"] for c in out]
        for c in out:
            c["相关卡片"] = [{"编号": i, "关系": "同一关注点"} for i in ids if i != c["卡片编号"]]
            self.cards._save(c)
        return out

    def _say_look(self, fname, d, cards, by):
        """说的和看的对照：结果写进卡片的"说看对照"字段，不改内容、不影响本人确认。"""
        who = d.get("被访者", {}).get("代号", "")
        segs = self._segments(d)
        facts = eye_facts(self.cards.list(who=who), who)
        flags = say_look_check(segs, d.get("标记", []), facts, float(self.ecfg.get("看了没说最短停留秒", 1.0)),
                               hindsight=(d.get("访谈眼动") or {}).get("回看新注意"))
        if not flags:
            return []
        by_seg = {}
        for c in cards:
            for e in c["证据"].get("访谈", []):
                if e.get("访谈包") == fname:
                    by_seg[e.get("片段")] = c["卡片编号"]
        mine = [c for c in self.cards.list(who=who) if c["状态"] != "已撤回"]
        by_obj = {c["场景"].get("对象"): c["卡片编号"] for c in mine if [p.get("代号") for p in c["贡献者"]] == [who]}
        targets = {}
        for f in flags:
            cid = by_seg.get(f["片段"]) or by_obj.get(f["区域"])
            if cid:
                targets.setdefault(cid, []).append({**f, "访谈包": fname})
        for cid, fl in targets.items():
            c = self.cards.get(cid)
            keep = [x for x in c.get("说看对照", []) if x.get("访谈包") != fname]   # 同一访谈包重复导入时覆盖
            c["说看对照"] = keep + fl
            c["审核记录"].append({"时间": c["更新"][:19], "操作": f"说的和看的对照：{len(fl)} 处", "人": by})
            self.cards._save(c)
        return flags

    def _segments(self, d):
        segs = []
        for i, s in enumerate(d.get("转写", []), 1):
            segs.append({"号": f"S{i}", "文本": (s.get("文本") or "").strip(), "视频起": s.get("视频起"), "视频止": s.get("视频止"),
                         "音频起": s.get("音频起"), "音频止": s.get("音频止"), "看": s.get("当时注视区域") or [],
                         "回看": s.get("访谈时看的区域") or []})   # 有访谈眼动时：说这句话时在回放画面上看的东西
        return [s for s in segs if s["文本"]]

    def _from_interview(self, fname, d, by):
        who = d.get("被访者", {}).get("代号", "") or "未知"
        role = d.get("被访者", {}).get("角色", "专家")
        task_name = d.get("任务", "")
        gaze_file = (d.get("画面A") or {}).get("视线", "")
        segs = self._segments(d)
        marks = d.get("标记", [])
        drafts, how = None, "规则"
        if self.llm.available() and segs:
            drafts = self._llm_extract(segs, marks, task_name)
            how = "本地模型" if drafts else "规则（模型输出不可用）"
        if not drafts:
            drafts = self._rule_extract(segs, marks)
        made, merged = [], []
        for dr in drafts:
            refs = [s for s in segs if s["号"] in dr.get("_refs", [])]
            c = blank_card(类型=dr.get("类型") if dr.get("类型") in TYPES else "观察要点",
                           场景={"任务": task_name, "对象": dr.get("对象", ""), "条件": dr.get("条件", "")},
                           内容={k: str(dr.get("内容", {}).get(k, "") or "") for k in CONTENT_KEYS},
                           贡献者=[{"代号": who, "角色": role}], 观点归属="待定", 状态="待本人审核",
                           整理方式=how + ("（措辞需本人核对）" if how == "本地模型" else "（内容待补写）"))
            c["原话"] = [{"文本": s["文本"], "出处": f"{fname} 录音 {s['音频起']}–{s['音频止']} 秒（视频 {s['视频起']} 秒）"} for s in refs]
            c["证据"]["访谈"] = [{"访谈包": fname, "片段": s["号"], "视频秒": [s["视频起"], s["视频止"]],
                                 **({"回看时看": s["回看"]} if s["回看"] else {})} for s in refs]
            if c["场景"]["对象"]:
                c["证据"]["眼动"] = [{"会话": gaze_file, "兴趣区": c["场景"]["对象"],
                                    "视频秒": [refs[0]["视频起"], refs[-1]["视频止"]] if refs else None}]
            tgt = self.cards.find_mergeable(task_name, c["场景"]["对象"], who)
            if tgt:
                merged.append(self.cards.merge_into(tgt, c, by=by))
            else:
                made.append(self.cards.add(c, by=by, note=f"从 {fname} 整理"))
        return made, merged, how

    def _rule_extract(self, segs, marks):
        """没有模型：按"说这句话时视频里在看哪个区域"把话归组，一个区域一张卡；标记的备注放进"看什么"。"""
        groups, order = {}, []
        names = {x for s in segs for x in s["看"] + s["回看"]} | {m.get("注视区域") for m in marks if m.get("注视区域")} | \
            {x for m in marks for x in (m.get("访谈时看的区域") or [])} | \
            {c["场景"].get("对象") for c in self.cards.list() if c["场景"].get("对象")}
        alias = aliases(names)
        for s in segs:
            ms = mentions(s["文本"], alias)
            # 归到哪张卡：句子里直接说了名字的以名字为准；否则按说话时在回放画面上看的东西；再否则按当时在现场看的
            k = ms[0][1] if ms else (s["回看"] or s["看"] or [""])[0]
            if k not in groups:
                groups[k] = []; order.append(k)
            groups[k].append(s["号"])
        out = []
        for k in order:
            notes = [m.get("备注", "") for m in marks if m.get("备注") and
                     k in [m.get("注视区域")] + (m.get("访谈时看的区域") or [])]
            out.append({"对象": k, "类型": "观察要点", "内容": {"看什么": "；".join(notes)}, "_refs": groups[k]})
        return out

    def _llm_extract(self, segs, marks, task_name):
        lines = "\n".join(f"[{s['号']}] （视频 {s['视频起']} 秒，当时在看：{'、'.join(s['看']) or '不在标记区域'}"
                          + (f"；说这句话时在回放画面上看：{'、'.join(s['回看'])}" if s["回看"] else "") + f"）{s['文本']}" for s in segs)
        mk = "\n".join(f"- 视频 {m.get('视频秒')} 秒，在看 {m.get('注视区域') or '—'}：{m.get('备注') or '（无备注）'}" for m in marks) or "（无）"
        prompt = f"""你在帮助整理一位有经验的人在回放自己眼动录像时讲的话，目标是把他的默会经验整理成"经验卡片"。
任务/场景：{task_name or '（未填写）'}

转写（每句前面是编号）：
{lines[:9000]}

访谈者做的标记：
{mk[:2000]}

要求：
1. 找出他讲到的每一条经验（看什么、看到什么说明什么、然后怎么做、为什么、新人常见错误）。一条经验一张卡片，通常 2 到 8 张。
2. 每张卡片必须用 "依据" 列出支持它的句子编号（如 ["S3","S4"]）。没有句子支持的内容不要写。
3. "内容"里的每一项用他的意思简短概括，他没说的项留空字符串，不要补充你自己的知识，不要评价对错。
4. "对象"尽量用转写里的区域名（有"说这句话时在回放画面上看"的，优先用它，"这里"一般就是指它）；"类型"只能是：{"、".join(TYPES)}。
5. "条件"写这条经验在什么情况下适用（他说了才写）。
只输出 JSON：{{"卡片":[{{"类型":"观察要点","对象":"","条件":"","内容":{{"看什么":"","看到什么说明什么":"","然后怎么做":"","为什么":"","新人常见错误":""}},"依据":["S1"]}}]}}"""
        try:
            out = parse_json_loose(self.llm.generate(prompt, want_json=True))
        except Exception:
            return None
        valid = {s["号"] for s in segs}
        res = []
        for c in out.get("卡片", []) if isinstance(out, dict) else []:
            refs = [r for r in (c.get("依据") or []) if r in valid]
            if not refs:
                continue                                  # 没有出处的条目不要
            res.append({"类型": c.get("类型"), "对象": c.get("对象", ""), "条件": c.get("条件", ""),
                        "内容": c.get("内容") or {}, "_refs": refs})
        return res or None

    def _from_article(self, fname, text, who, role, task_name, by):
        paras = [p.strip() for p in re.split(r"\n\s*\n|\r\n\s*\r\n", text) if p.strip()]
        segs = [{"号": f"P{i}", "文本": p, "视频起": None, "视频止": None, "音频起": None, "音频止": None, "看": []}
                for i, p in enumerate(paras, 1)]
        drafts, how = None, "规则"
        if self.llm.available():
            drafts = self._llm_extract(segs, [], task_name)
            how = "本地模型" if drafts else "规则（模型输出不可用）"
        if not drafts:
            drafts = [{"对象": "", "类型": "经验法则", "内容": {}, "_refs": [s["号"] for s in segs[:12]]}]
        made = []
        for dr in drafts:
            refs = [s for s in segs if s["号"] in dr["_refs"]]
            c = blank_card(类型=dr.get("类型") if dr.get("类型") in TYPES else "经验法则",
                           场景={"任务": task_name, "对象": dr.get("对象", ""), "条件": dr.get("条件", "")},
                           内容={k: str(dr.get("内容", {}).get(k, "") or "") for k in CONTENT_KEYS},
                           贡献者=[{"代号": who, "角色": role}], 状态="待本人审核",
                           整理方式=how + ("（措辞需本人核对）" if how == "本地模型" else "（内容待补写）"))
            c["原话"] = [{"文本": s["文本"], "出处": f"{fname} 第 {s['号'][1:]} 段"} for s in refs]
            c["证据"]["文章"] = [{"文件": fname, "段落": [s["号"] for s in refs]}]
            made.append(self.cards.add(c, by=by, note=f"从 {fname} 整理"))
        return made, how

    # ———————————————————————— 提问 ————————————————————————
    def ask(self, task: Task):
        q = ASK_PREFIX.sub("", task.text or "").strip()
        if not q:
            return self.receipt(task, status="需人工", notes=["请写下要问的问题，例如：问经验：巡查泵房时先看哪里？"])
        k = int(self.ecfg.get("回答最多引用", 6))
        hits = self.cards.search(q, k=k, asker=task.options.get("提问人", ""))
        hits = [(s, c) for s, c in hits if s >= float(self.ecfg.get("最低相关度", 0.05))]
        if not hits:
            r = self.receipt(task, conclusion={"摘要": "卡片库里还没有和这个问题相关、经本人确认的经验。", "回答": "",
                                               "引用卡片": [], "问题": q},
                             notes=["可以把这个问题记下来，下次回放访谈时请专家讲讲。"])
            r.confidence = 0.0
            return r
        answer, how = None, "规则"
        if self.llm.available():
            answer = self._llm_answer(q, hits)
            how = "本地模型" if answer else "规则（模型的回答没有正确引用卡片，已改为原样列出）"
        if not answer:
            answer = self._rule_answer(hits)
        cited = [{"编号": c["卡片编号"], "观点归属": c["观点归属"], "贡献者": who_label(c), "对象": c["场景"].get("对象", ""),
                  "相关度": s} for s, c in hits]
        r = self.receipt(task, conclusion={"摘要": f"找到 {len(hits)} 张相关卡片（{how}）", "回答": answer,
                                           "引用卡片": cited, "问题": q},
                         evidence=[f"[{c['卡片编号']}] 相关度 {s}" for s, c in hits],
                         notes=["以上是有经验的人的做法，供学习参考；与现场规程不一致时以规程和带教老师为准。"])
        r.confidence = 0.9
        return r

    @staticmethod
    def _card_line(c):
        x = c["内容"]
        bits = [f"看什么：{x['看什么']}" if x.get("看什么") else "", f"说明：{x['看到什么说明什么']}" if x.get("看到什么说明什么") else "",
                f"做法：{x['然后怎么做']}" if x.get("然后怎么做") else "", f"为什么：{x['为什么']}" if x.get("为什么") else ""]
        s = "；".join(b for b in bits if b) or (c["原话"][0]["文本"] if c["原话"] else "（内容待补写）")
        obj = c["场景"].get("对象")
        return f"{'【' + obj + '】' if obj else ''}{s} —— {who_label(c)} [{c['卡片编号']}]"

    def _rule_answer(self, hits):
        cons = [c for _, c in hits if c["观点归属"] == "共识"]
        mino = [c for _, c in hits if c["观点归属"] == "少数意见"]
        other = [c for _, c in hits if c["观点归属"] not in ("共识", "少数意见")]
        out = []
        if cons:
            out.append("多数有经验的人这样做：\n" + "\n".join("· " + self._card_line(c) for c in cons))
        if other:
            out.append("相关经验：\n" + "\n".join("· " + self._card_line(c) for c in other))
        if mino:
            out.append("另一种做法（少数人的经验，同样值得了解）：\n" + "\n".join("· " + self._card_line(c) for c in mino))
        return "\n\n".join(out)

    def _llm_answer(self, q, hits):
        blocks = []
        for s, c in hits:
            x = c["内容"]
            blocks.append(f"[{c['卡片编号']}] 观点归属：{c['观点归属']}；贡献者：{who_label(c)}；场景：{c['场景'].get('任务','')} / {c['场景'].get('对象','')} {c['场景'].get('条件','')}\n"
                          + "".join(f"  {k}：{x[k]}\n" for k in CONTENT_KEYS if x.get(k))
                          + "".join(f"  原话：「{o['文本']}」\n" for o in c["原话"][:3]))
        prompt = f"""你是带教助手。新人问了一个问题，请只根据下面的经验卡片回答。
问题：{q}

经验卡片：
{chr(10).join(blocks)[:8000]}

要求：
1. 只用卡片里的内容，每句话后面用方括号注明它依据的卡片编号（就是每张卡片开头方括号里的那串编号）。卡片没有覆盖的部分，直接说"卡片里没有"。
2. 先写多数人（观点归属为"共识"）的做法；"少数意见"单独写成"另一种做法"，说明是谁、在什么情况下、为什么。不要把不同的做法合并成一个，也不要评判谁对谁错。
3. 用平实的中文，不超过 300 字。
只输出 JSON：{{"回答":"……","引用":["卡片编号"]}}"""
        try:
            out = parse_json_loose(self.llm.generate(prompt, want_json=True))
        except Exception:
            return None
        ids = {c["卡片编号"] for _, c in hits}
        text = str(out.get("回答", "")).strip() if isinstance(out, dict) else ""
        used = set(re.findall(r"EXP-\d{8}-[0-9a-f]{6}", text))
        if not text or not used or not used <= ids:
            return None                                   # 没引用、或引用了不存在的卡片：不采用
        return text
