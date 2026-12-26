"""给经验卡片的规则考试。这些规则关系到贡献者的信任，任何一条不过都不该上线：

  1. 草稿、待本人审核的卡片不会出现在回答里
  2. 只有贡献者本人能确认自己的卡片
  3. 少数意见会出现在回答里，并且和多数做法分开写
  4. 撤回后内容清空，再也不会出现在回答里
  5. "仅本人"的卡片不会出现在别人的提问里
  6. 匿名卡片导出时不带代号和眼动会话
  7. 别人改了本人确认过的卡片，要回到"待本人审核"
  8. 访谈包没有勾选知情同意，不整理
  9. 说的和看的对照：说"先看 X"但眼动里先看了别处、眼动里看了很久却没说的，都要标出来；对照结果不随卡片共享出去
 10. 做了没说：看某处时蹲下或伸手、访谈里没提到的要标出来；导出的卡片一律不带文件名，匿名的连代号也不带
 11. 贡献者、署名方式、共享范围、原话、证据都不能用"修改"来改，本人也不行（署名和范围只在确认时选）
 12. 已共享的卡片改了内容，本人改也一样：退回待审核，不再导出、不再用来回答，本人重新确认后才恢复
 13. 已确认、还没共享的卡片改了内容，不能接着共享出去
 14. 一批修改里夹带一项不许改的，整批都不生效
 15. 没选实名，就不留真名，也不导出真名
 16. 导入的卡片不覆盖已有的卡片，署名和范围恢复默认，等本人确认时再选；格式乱的卡片不影响别的卡片
 17. 本人打开之后又被别人改过的卡片，不能直接确认，要看过新的内容
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

from .arms.base import InFile, Task
from .arms.experience_arm import ExperienceArm
from .blackboard import Blackboard
from .cards import blank_card
from .llm import LocalLLM


def run_card_exam(verbose=True) -> dict:
    tmp = Path(tempfile.mkdtemp()) / "exam.db"
    bb = Blackboard(tmp)
    arm = ExperienceArm({"经验卡片": {}}, LocalLLM({}), bb)        # 不用模型，结果可复现
    cs = arm.cards
    results = []

    def check(name, ok, detail=""):
        results.append((name, ok, detail))
        if verbose:
            print(("✓ " if ok else "✗ ") + name + ("" if ok else f"    {detail}"))

    def card(who, obj, how, why, kind):
        c = blank_card(场景={"任务": "泵房巡查", "对象": obj}, 内容={"看什么": obj, "然后怎么做": how, "为什么": why},
                       贡献者=[{"代号": who, "角色": "专家"}], 观点归属=kind, 状态="待本人审核")
        return cs.add(c, by="整理人")

    a = card("E1", "压力表", "先看压力表读数是否在绿区", "读数不对后面的检查都没意义", "共识")
    b = card("E2", "压力表", "进门先看压力表", "压力异常最先反映问题", "共识")
    m = card("E3", "排水沟", "先看排水沟有没有油花", "油花说明上游有渗漏，比看泵本身更早发现", "少数意见")
    d = card("E1", "配电箱", "看箱门和警示牌", "箱门开着容易触电", "共识")          # 一直不确认

    def ask(q, who=""):
        return arm.handle(Task(text="问经验：" + q, options={"提问人": who}))

    r = ask("巡查泵房先看压力表还是排水沟")
    check("1. 待审核的卡片不出现在回答里", not r.conclusion["引用卡片"], str(r.conclusion["引用卡片"]))

    try:
        cs.confirm(a["卡片编号"], by="E2"); check("2. 别人不能代替本人确认", False, "E2 确认了 E1 的卡片")
    except PermissionError:
        check("2. 别人不能代替本人确认", True)

    cs.confirm(a["卡片编号"], by="E1", scope="培训组"); cs.confirm(b["卡片编号"], by="E2", scope="培训组")
    cs.confirm(m["卡片编号"], by="E3", scope="培训组")
    r = ask("巡查泵房先看压力表还是排水沟")
    ids = [x["编号"] for x in r.conclusion["引用卡片"]]
    ans = r.conclusion["回答"]
    ok3 = m["卡片编号"] in ids and "另一种做法" in ans and ans.index("另一种做法") > ans.index("多数")
    check("3. 少数意见出现在回答里，且和多数做法分开", ok3, ans[:200])
    check("1b. 一直没确认的卡片仍不出现", d["卡片编号"] not in ids, str(ids))

    cs.edit(m["卡片编号"], "内容.为什么", "后来补的一句，撤回时要一起清掉", by="E3"); cs.confirm(m["卡片编号"], by="E3")
    old = arm.handle(Task(text="问经验：排水沟油花")); bb.post(old)          # 撤回前有人问过，回答里引用了它
    cs.withdraw(m["卡片编号"], by="E3", reason="本人要求")
    w = cs.get(m["卡片编号"])
    r = ask("排水沟油花")
    ok4 = w["状态"] == "已撤回" and not w["内容"]["为什么"] and not w["原话"] and \
        m["卡片编号"] not in [x["编号"] for x in r.conclusion["引用卡片"]]
    check("4. 撤回后内容清空、不再出现在回答里", ok4, json.dumps(w["内容"], ensure_ascii=False))
    left = [t for t in ("后来补的一句", "油花") for tb, col in (("card_events", "detail"), ("receipts", "body"), ("cards", "body"))
            if bb.conn.execute(f"SELECT 1 FROM {tb} WHERE {col} LIKE ? AND {col} NOT LIKE '%\"问题\"%'", (f"%{t}%",)).fetchone()]
    kept = bb.get(old.id).conclusion["回答"]
    pasted = "皮带跑偏先看尾轮，这是整理时粘贴进来的原文"
    rid = bb.new_request(pasted, [], True)
    got = arm.handle(Task(text=pasted, options={"模式": "整理", "贡献者": "E3"}, request_id=rid)); bb.post(got)
    cs.withdraw(got.conclusion["卡片"][0]["编号"], by="E3")
    if bb.conn.execute("SELECT 1 FROM requests WHERE text LIKE '%尾轮%'").fetchone():
        left.append("粘贴的原文")
    check("4b. 撤回时，操作记录、以前的回答、粘贴的原文里留着的话也一起清掉", not left and "油花" not in kept and
          any(x["action"].startswith("修改") for x in cs.events(m["卡片编号"])), f"{left} {kept}")

    p = card("E4", "灭火器", "看压力指针和铅封", "铅封断了说明被动过", "少数意见")
    cs.confirm(p["卡片编号"], by="E4", scope="仅本人")
    r1 = ask("灭火器铅封", who="N1"); r2 = ask("灭火器铅封", who="E4")
    ok5 = p["卡片编号"] not in [x["编号"] for x in r1.conclusion["引用卡片"]] and \
        p["卡片编号"] in [x["编号"] for x in r2.conclusion["引用卡片"]]
    check("5. 仅本人的卡片只在本人提问时出现", ok5)

    e = blank_card(场景={"任务": "泵房巡查", "对象": "地面油迹"}, 内容={"看什么": "泵脚下的油迹", "为什么": "渗漏先在地面显出来"},
                   贡献者=[{"代号": "E5", "角色": "专家"}], 原话=[{"文本": "我每次都蹲下看泵脚", "出处": "E5 访谈 3.2 秒"}],
                   证据={"眼动": [{"会话": "E5", "兴趣区": "地面油迹", "视频": "E5_replay.mp4"}]}, 状态="待本人审核")
    e = cs.add(e)
    cs.confirm(e["卡片编号"], by="E5", sign="匿名", scope="经验交换仓库"); cs.share(e["卡片编号"], by="负责人")
    pack = json.dumps(cs.export_shared(), ensure_ascii=False)
    check("6. 匿名卡片导出不带代号、眼动会话和文件名", "E5" not in pack and "匿名" in pack, pack[:300])

    cs.edit(a["卡片编号"], "内容.为什么", "改过的理由", by="整理人")
    check("7. 别人修改已确认卡片后回到待本人审核", cs.get(a["卡片编号"])["状态"] == "待本人审核")

    pk = {"格式": "回放访谈包/1", "被访者": {"代号": "E6", "角色": "专家"}, "任务": "泵房巡查", "已签同意书并同意录音": False,
          "转写": [{"文本": "先看压力表", "视频起": 1, "视频止": 2, "音频起": 1, "音频止": 2, "当时注视区域": ["压力表"]}], "标记": []}
    r = arm.handle(Task(files=[InFile("包.json", json.dumps(pk, ensure_ascii=False).encode())]))
    check("8. 没有知情同意的访谈包不整理", r.status == "需人工" and not cs.list(who="E6"))

    seed = blank_card(场景={"任务": "泵房巡查", "对象": "压力表"}, 贡献者=[{"代号": "E7", "角色": "专家"}],
                      证据={"眼动": [{"会话": "E7", "兴趣区": "压力表", "首次注视秒": 3.0, "停留秒": 1.0}]})
    cs.add(seed)
    cs.add(blank_card(场景={"任务": "泵房巡查", "对象": "配电箱"}, 贡献者=[{"代号": "E7", "角色": "专家"}],
                      证据={"眼动": [{"会话": "E7", "兴趣区": "配电箱", "首次注视秒": 0.5, "停留秒": 2.0}]}))
    pk = {"格式": "回放访谈包/1", "被访者": {"代号": "E7", "角色": "专家"}, "任务": "泵房巡查", "已签同意书并同意录音": True,
          "转写": [{"文本": "我一进门先看压力表", "视频起": 3, "视频止": 4, "音频起": 1, "音频止": 2, "当时注视区域": ["压力表"]}], "标记": []}
    arm.handle(Task(files=[InFile("E7包.json", json.dumps(pk, ensure_ascii=False).encode())]))
    fl = [f for c in cs.list(who="E7") for f in c.get("说看对照", [])]
    kinds = {f["类型"] for f in fl}
    c7 = [c for c in cs.list(who="E7") if c["场景"]["对象"] == "压力表"][0]
    c7["内容"]["看什么"] = "压力表"; cs._save(c7)
    cs.confirm(c7["卡片编号"], by="E7", scope="经验交换仓库"); cs.share(c7["卡片编号"], by="负责人")
    leaked = "说看对照" in json.dumps(cs.export_shared(), ensure_ascii=False)
    check("9. 说的和看的不一致要标出来，且不随卡片共享", {"顺序不一样", "看了没说"} <= kinds and not leaked, str(kinds))

    a8 = cs.add(blank_card(场景={"任务": "泵房巡查", "对象": "地面油迹"}, 贡献者=[{"代号": "E8", "角色": "专家"}],
                           证据={"眼动": [{"会话": "E8", "兴趣区": "地面油迹", "首次注视秒": 2.0, "停留秒": 1.5}],
                                 "动作": [{"会话": "E8", "兴趣区": "地面油迹", "动作": "下蹲", "起": 2.1, "止": 3.4, "在看": "地面油迹"}]}))
    pk8 = {"格式": "回放访谈包/1", "被访者": {"代号": "E8", "角色": "专家"}, "任务": "泵房巡查", "已签同意书并同意录音": True,
           "转写": [{"文本": "先看压力表", "视频起": 0, "视频止": 1, "音频起": 0, "音频止": 1, "当时注视区域": []}], "标记": []}
    arm.handle(Task(files=[InFile("E8包.json", json.dumps(pk8, ensure_ascii=False).encode())]))
    did = any(f["类型"] == "做了没说" for f in cs.get(a8["卡片编号"]).get("说看对照", []))
    # 第二次访谈他说到了油迹；文件名里带着代号和真名，匿名导出时都不能露出来
    pk8["转写"].append({"文本": "地面油迹也要看", "视频起": 2, "视频止": 3, "音频起": 2, "音频止": 3, "当时注视区域": ["地面油迹"]})
    arm.handle(Task(files=[InFile("E8_某某某_包.json", json.dumps(pk8, ensure_ascii=False).encode())]))
    c8 = cs.get(a8["卡片编号"])
    c8["内容"]["看什么"] = "泵脚下的油迹"; cs._save(c8)
    cs.confirm(c8["卡片编号"], by="E8", sign="匿名", scope="经验交换仓库"); cs.share(c8["卡片编号"], by="负责人")
    pack8 = json.dumps(cs.export_shared(), ensure_ascii=False)
    check("10. 做了没说要标出来；匿名导出时不带代号，也不带任何文件名", did and "E8" not in pack8 and "某某某" not in pack8 and
          "下蹲" in pack8 and "地面油迹也要看" in pack8 and "录音 2–3 秒" in pack8, pack8[-400:])
    cs.confirm(c8["卡片编号"], by="E8", sign="代号"); cs.share(c8["卡片编号"], by="负责人")
    pack8 = json.dumps(cs.export_shared(), ensure_ascii=False)
    check("10b. 选“代号”的卡片，导出时也不带文件名（里面可能有真名）", '"E8"' in pack8 and "某某某" not in pack8 and "包.json" not in pack8, pack8[-400:])

    def refused(f):
        try:
            f(); return False
        except (PermissionError, ValueError):
            return True
        except Exception:
            return False                      # 不是被规则拒绝，是改坏了

    def exported(i):
        return [x for x in cs.export_shared()["卡片"] if x["卡片编号"] == i]

    h = card("E9", "安全阀", "看铅封和校验日期", "过期的阀可能不起跳", "共识"); hid = h["卡片编号"]
    cs.confirm(hid, by="E9", sign="匿名", scope="仅本人"); before = json.dumps(cs.get(hid), ensure_ascii=False)
    tries = [("贡献者.0.代号", "坏人"), ("贡献者", [{"代号": "坏人"}]), ("贡献者.0.姓名", "某某某"), ("署名方式", "实名"), ("共享范围", "经验交换仓库"),
             ("原话.0.文本", "改过的原话"), ("原话", []), ("证据", {}), ("状态", "已共享"), ("卡片编号", "x"), ("审核记录", []), ("保存至", "2099-01-01"), ("", "x")]
    ok11 = all(refused(lambda p=p, v=v, by=by: cs.edit(hid, p, v, by)) for p, v in tries for by in ("坏人", "E9"))
    check("11. 贡献者、署名、共享范围、原话、证据都不能用“修改”来改", ok11 and json.dumps(cs.get(hid), ensure_ascii=False) == before and refused(lambda: cs.share(hid, by="坏人")))

    s = card("E10", "吊钩", "看防脱钩装置", "没有它吊索会滑出来", "共识"); sid = s["卡片编号"]
    cs.confirm(sid, by="E10", scope="经验交换仓库"); cs.share(sid, by="负责人"); was = bool(exported(sid))
    cs.edit(sid, "内容.为什么", "没有审过的新内容", by="E10")
    used = sid in [x["编号"] for x in ask("吊钩防脱钩装置").conclusion["引用卡片"]]
    mid = cs.get(sid)["状态"] == "待本人审核" and not exported(sid) and not used and refused(lambda: cs.share(sid, by="负责人"))
    cs.confirm(sid, by="E10"); cs.share(sid, by="负责人")
    check("12. 已共享的卡片改了内容，要退回重新确认（本人改也一样）", was and mid and exported(sid)[0]["内容"]["为什么"] == "没有审过的新内容")

    cs.edit(b["卡片编号"], "场景.条件", "停机检修时", by="E2")
    check("13. 已确认的卡片改了内容，不能接着共享出去", refused(lambda: cs.share(b["卡片编号"], by="E2")) and cs.get(b["卡片编号"])["状态"] == "待本人审核")
    cs.confirm(b["卡片编号"], by="E2"); same = cs.edit(b["卡片编号"], "场景.条件", "停机检修时", by="整理人")
    check("13b. 存一遍没有改动的内容，不算修改", same["状态"] == "本人已确认")

    ok14 = refused(lambda: cs.edit_many(b["卡片编号"], {"内容.为什么": "夹带的修改", "共享范围": "经验交换仓库"}, by="E2"))
    check("14. 夹带不许改的内容时，整批都不生效", ok14 and cs.get(b["卡片编号"])["内容"]["为什么"] == "压力异常最先反映问题")

    v1 = cs.get(b["卡片编号"])["更新"]                 # 本人打开页面时看到的那一版
    cs.edit(b["卡片编号"], "内容.看什么", "别人刚改的，本人还没看过", by="整理人"); stale = refused(lambda: cs.confirm(b["卡片编号"], by="E2", seen=v1))
    fresh = cs.confirm(b["卡片编号"], by="E2", seen=cs.get(b["卡片编号"])["更新"])["状态"]
    check("17. 本人打开之后又被别人改过的卡片，不能直接确认", stale and fresh == "本人已确认")

    n = card("E11", "接地线", "看接地线有没有断股", "断了就没保护", "共识"); nid = n["卡片编号"]
    cs.confirm(nid, by="E11", sign="实名", scope="经验交换仓库", name="某某某"); cs.share(nid, by="E11"); real = json.dumps(exported(nid), ensure_ascii=False)
    cs.confirm(nid, by="E11", sign="代号"); cs.share(nid, by="E11"); code = json.dumps([exported(nid), cs.get(nid)], ensure_ascii=False)
    check("15. 没选实名，就不留、不导出真名", "某某某" in real and "某某某" not in code and '"E11"' in code)

    keep = cs.get(b["卡片编号"])
    x = cs.add({"卡片编号": keep["卡片编号"], "内容": {"为什么": "别的文件里的内容"}, "贡献者": [{"代号": "E2"}], "署名方式": "实名", "共享范围": "经验交换仓库"})
    y = cs.add({"卡片编号": 'EXP-"><script>', "观点归属": "<b>", "内容": {"看什么": 1}})
    check("16. 导入不覆盖已有卡片，署名和范围恢复默认，怪编号不收", cs.get(b["卡片编号"]) == keep and x["卡片编号"] != keep["卡片编号"] and
          (x["署名方式"], x["共享范围"], x["状态"]) == ("代号", "仅本人", "草稿") and "<" not in y["卡片编号"] + y["观点归属"] and y["内容"]["看什么"] == "1")
    seed = {"格式": "经验卡片/1", "卡片编号": "EXP-20260101-abcdef", "场景": {"对象": "联轴器"}, "贡献者": [{"代号": "E13"}],
            "证据": {"眼动": [{"会话": "E13", "兴趣区": "联轴器", "停留秒": 2.0}]}}
    send = lambda: arm.handle(Task(files=[InFile("种子.json", json.dumps([seed], ensure_ascii=False).encode())]))
    send(); cs.edit(seed["卡片编号"], "内容.看什么", "看护罩有没有装好", by="E13"); second = send()
    kept = cs.list(who="E13")
    check("16b. 同一份文件导入两次，不重复建卡，也不冲掉改过的内容", len(kept) == 1 and kept[0]["内容"]["看什么"] == "看护罩有没有装好" and not second.conclusion["卡片"])
    try:
        z = cs.add({"标签": [1, {}], "审核记录": ["x", {}], "原话": [{"文本": 3}, 5], "贡献者": ["E12", {"代号": 7}], "证据": {"眼动": ["x"], "动作": 3}, "内容": {"看什么": "乱"}})
        cs.confirm(z["卡片编号"], by="E12", scope="经验交换仓库"); cs.share(z["卡片编号"], by="E12")
        ok17 = bool(cs.list() and cs.search("乱") and exported(z["卡片编号"]))
    except Exception as e:
        ok17 = False; z = e
    check("16c. 格式乱的卡片不会让列表、提问、导出打不开", ok17, repr(z)[:200])

    got = sum(1 for _, ok, _ in results if ok)
    score = round(100 * got / len(results), 1)
    if verbose:
        print(f"\n经验卡片规则：{got}/{len(results)} = {score} 分")
    bb.conn.close()
    return {"得分": score, "明细": [{"题目": n, "通过": ok, "说明": d} for n, ok, d in results]}
