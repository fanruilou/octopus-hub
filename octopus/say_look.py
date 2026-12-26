"""说的和看的对照（候鸟式的多线索核对）。

专家在回放访谈里"说的"，和眼动记录里"看的"，两种证据互相核对：
  说了没看     —— 说"这里我在看 X"的时候，视线其实在别处
  顺序不一样   —— 说"先看 X"，但眼动里先看的是别的
  看了没说     —— 眼动里看了很久的地方，访谈里一句也没提到
  做了没说     —— 看某个东西时蹲下、弯腰或伸手过去了，访谈里一句也没提到（需要肢体轨迹）
  回看新注意   —— 访谈时看回放，在某个东西上停了一会儿，而当时在现场并没有看它（需要访谈眼动）
                  这是"事后才觉得重要"的地方：要分清是当时的判断，还是现在的反思

有访谈眼动时，"这里""这个地方"指的是什么，按他说话时在回放画面上看的东西来理解。

不一致不等于谁错了。人说的和做的常常不一样，这往往正是专家自己没意识到的经验，
所以这里只把它们标出来，变成下一次访谈要问的问题，不改卡片内容，也不影响本人确认。
"""
from __future__ import annotations

import re

DEICTIC = re.compile(r"这里|这儿|这个地方|现在|正在|我在看|看的是|我看这|此时|这时")
FIRST = re.compile(r"(先|首先|第一眼|一进门就|进门就|最先|头一个)")


def aliases(names: set[str]) -> dict[str, str]:
    """区域名的简称：全名，或在所有区域里唯一的后缀（如"1号泵出口法兰"→"法兰"），至少 2 个字。"""
    out = {n: n for n in names if n}
    for n in names:
        for k in range(2, len(n)):
            suf = n[-k:]
            if sum(1 for m in names if m.endswith(suf) or suf in m) == 1 and suf not in out:
                out[suf] = n
    return out


def mentions(text: str, alias: dict[str, str]) -> list[tuple[int, str]]:
    """文本里提到了哪些区域，按出现位置排序。长的名字优先，避免"法兰"和"出口法兰"重复算。"""
    found, taken = [], [False] * len(text)
    for a in sorted(alias, key=len, reverse=True):
        for m in re.finditer(re.escape(a), text):
            if not any(taken[m.start():m.end()]):
                found.append((m.start(), alias[a]))
                for i in range(m.start(), m.end()):
                    taken[i] = True
    return sorted(found)


def eye_facts(cards: list[dict], who: str) -> dict[str, dict]:
    """从这个人的卡片里收集眼动和动作证据：每个区域的首次注视、停留秒数，以及看它时做的动作（来自眼动比对）。"""
    facts = {}
    for c in cards:
        if c.get("状态") == "已撤回" or not any(p.get("代号") == who for p in c.get("贡献者", [])):
            continue
        for e in c.get("证据", {}).get("眼动", []):
            a, f, d = e.get("兴趣区"), e.get("首次注视秒"), e.get("停留秒")
            if a and f is not None:
                if a not in facts or f < facts[a]["首次秒"]:
                    facts[a] = {**facts.get(a, {}), "首次秒": f, "停留秒": d or 0}
        for e in c.get("证据", {}).get("动作", []):
            a = e.get("兴趣区")
            if a in facts or a:
                q = facts.setdefault(a, {"首次秒": 1e9, "停留秒": 0})
                q.setdefault("动作", []).append(e)
    return {a: f for a, f in facts.items() if f["首次秒"] < 1e9 or f.get("动作")}


def check(segs: list[dict], marks: list[dict], facts: dict[str, dict], min_dwell_unsaid: float = 1.0,
          min_dwell_noticed: float = 0.3, hindsight: list[dict] | None = None) -> list[dict]:
    hind = {h["区域"]: h for h in (hindsight or []) if h.get("区域")}
    names = set(facts) | {a for s in segs for a in s.get("看", []) + s.get("回看", [])} | \
        {m.get("注视区域") for m in marks if m.get("注视区域")} | set(hind)
    alias = aliases(names)
    order = [a for a, _ in sorted(((a, f["首次秒"]) for a, f in facts.items() if f["停留秒"] >= min_dwell_noticed and f["首次秒"] < 1e9),
                                  key=lambda x: x[1])]
    out, said = [], set()
    for s in segs:
        text = s["文本"]
        ms = mentions(text, alias)
        looked, now = s.get("看", []), s.get("回看", [])
        if DEICTIC.search(text) and not ms and now:
            ms = [(0, now[0])]                     # "这里"没说名字：按说话时在回放画面上看的东西理解
        said |= {a for _, a in ms}
        # 1. 说了没看：用了"这里、现在"之类指当下的词，提到的区域却不在当时的视线里
        if DEICTIC.search(text) and looked:
            for _, a in ms:
                if a in hind:
                    hind[a]["_片段"] = s["号"]; hind[a]["_原话"] = text
                    continue                       # 当时没看、回看才注意：归到"回看新注意"
                if a not in looked:
                    out.append({"类型": "说了没看", "区域": a, "片段": s["号"],
                                "说明": f"说「{text[:40]}」时，视线在「{'、'.join(looked)}」，不在「{a}」。",
                                "建议追问": f"您说这里在看「{a}」，回放里视线停在「{looked[0]}」。是从「{looked[0]}」看出了「{a}」的情况吗？"})
        # 2. 顺序不一样：说"先看 X"，眼动里 X 不是最先注意到的
        for fm in FIRST.finditer(text):
            after = [(p, a) for p, a in ms if 0 <= p - fm.end() <= 8]
            if not after or not order:
                continue
            a = after[0][1]
            if a in order and order.index(a) > 0:
                before = order[:order.index(a)]
                out.append({"类型": "顺序不一样", "区域": a, "片段": s["号"],
                            "说明": f"说先看「{a}」，眼动里在它之前先看了「{'、'.join(before)}」"
                                    f"（「{before[0]}」{facts[before[0]]['首次秒']} 秒，「{a}」{facts[a]['首次秒']} 秒）。",
                            "建议追问": f"进门时您先看了一眼「{before[0]}」，那一眼是在确认什么？还是只是顺路扫过？"})
            break
    # 2b. 回看新注意
    for a, h in hind.items():
        said_txt = f"，说「{h['_原话'][:30]}」" if h.get("_原话") else ""
        out.append({"类型": "回看新注意", "区域": a, "片段": h.get("_片段"),
                    "说明": f"看回放时在「{a}」停了 {h.get('停留秒')} 秒{said_txt}；当时在现场前后几秒都没看它。",
                    "建议追问": f"回头看时您注意到了「{a}」。当时在现场是没看到，还是余光已经看到了？这是当时就会注意的，还是现在回头看才觉得重要？"})
    # 3. 看了没说：眼动里停留很久，访谈里没提到（标记备注里提到也算说了）
    for m in marks:
        said |= {a for _, a in mentions(m.get("备注", ""), alias)}
    for a, f in sorted(facts.items(), key=lambda x: x[1]["首次秒"]):
        if a in said:
            continue
        acts = f.get("动作") or []
        if acts:                                    # 做了没说：比"看了没说"更具体，有动作就只报这一条
            desc = "、".join(sorted({("伸手" if x["动作"] == "手接近" else x["动作"]) for x in acts}))
            dur = sum((x.get("止", 0) - x.get("起", 0)) for x in acts if x["动作"] != "手接近")
            out.append({"类型": "做了没说", "区域": a, "片段": None,
                        "说明": f"看「{a}」时{desc}了" + (f"（共 {dur:.1f} 秒）" if dur else "") + "，访谈里没有提到。",
                        "建议追问": f"您在「{a}」前{desc}，是要看到或确认什么？站着、不伸手会漏掉什么？"})
            continue
        if f["停留秒"] >= min_dwell_unsaid:
            out.append({"类型": "看了没说", "区域": a, "片段": None,
                        "说明": f"眼动里在「{a}」停留了 {f['停留秒']} 秒，访谈里没有提到。",
                        "建议追问": f"您在「{a}」看了比较久，当时在看什么？看到什么情况会让您停下来处理？"})
    return out
