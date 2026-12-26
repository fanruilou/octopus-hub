"""命令行入口。在项目根目录下运行：

  python -m octopus web                         启动本地网页（推荐）
  python -m octopus run --text-file 表.txt       处理一段粘贴的表格文字
  python -m octopus run --image 照片.jpg --ok    处理一张照片（--ok 表示确认合规）
  python -m octopus correct 回执编号 字段 新值      人工纠正一个字段
  python -m octopus exam                        考试：表单腕、语义腕、经验卡片规则、网页防护
  python -m octopus export                      夜间整理：导出训练数据
  python -m octopus stats                       看各腕的统计

  经验卡片：
  python -m octopus run --arm 经验腕 --file 访谈包.json        整理回放访谈（也可以是眼动比对的经验卡片种子.json）
  python -m octopus run --arm 经验腕 --file 文章.txt --opt 贡献者=E2   整理专家文章
  python -m octopus ask "巡查泵房时先看哪里" [--who N1]         问经验：只用本人确认过的卡片回答
  python -m octopus card list [--status 待本人审核] [--who E1]
  python -m octopus card show 卡片编号
  python -m octopus card edit 卡片编号 内容.为什么 "……" --by E1
  python -m octopus card confirm 卡片编号 --by E1 [--sign 实名|代号|匿名] [--name 实名时显示的名字] [--scope 仅本人|培训组|单位内|经验交换仓库]
  python -m octopus card share 卡片编号 --by 负责人
  python -m octopus card withdraw 卡片编号 --by E1 [--reason ……]
  python -m octopus card export [--out data/共享卡片.json]      导出给经验交换仓库
"""
import argparse
import json
import sys
from pathlib import Path

from .config import ROOT


def main(argv=None):
    p = argparse.ArgumentParser(prog="octopus", description="章鱼中枢：本地小模型协作骨架")
    sub = p.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("web", help="启动本地网页界面")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--host", default="127.0.0.1", help="默认只允许本机访问。页面没有登录，不要改成 0.0.0.0")

    r = sub.add_parser("run", help="处理一次请求")
    r.add_argument("--text", default="")
    r.add_argument("--text-file")
    r.add_argument("--image", action="append", default=[])
    r.add_argument("--file", action="append", default=[], help="访谈包、卡片种子、文章等任意文件")
    r.add_argument("--opt", action="append", default=[], help="附加选项，例如 贡献者=E2、任务=泵房巡查、提问人=N1")
    r.add_argument("--arm", help="直接指定腕：表单腕/语义腕/因果腕/视觉腕")
    r.add_argument("--ok", action="store_true", help="确认内容只含安全/行政数据、可以处理")

    c = sub.add_parser("correct", help="人工纠正回执里的一个字段")
    c.add_argument("receipt_id")
    c.add_argument("field")
    c.add_argument("value")

    sub.add_parser("exam", help="考试：表单腕、语义腕、经验卡片规则、网页防护")
    e = sub.add_parser("export", help="导出训练数据（纠正样本 + 回放样本）")
    e.add_argument("--out", help="默认放在数据目录里：训练数据_表单腕.jsonl")
    e.add_argument("--replay", type=float, default=1.0, help="回放样本与纠正样本的比例")
    sub.add_parser("stats", help="统计")

    q = sub.add_parser("ask", help="问经验")
    q.add_argument("question"); q.add_argument("--who", default="", help="提问人代号")

    cd = sub.add_parser("card", help="经验卡片：查看、修改、本人确认、共享、撤回、导出")
    cd.add_argument("action", choices=["list", "show", "edit", "submit", "confirm", "share", "withdraw", "export"])
    cd.add_argument("card_id", nargs="?"); cd.add_argument("path", nargs="?"); cd.add_argument("value", nargs="?")
    cd.add_argument("--status"); cd.add_argument("--who"); cd.add_argument("--by", default="")
    cd.add_argument("--sign"); cd.add_argument("--name"); cd.add_argument("--scope"); cd.add_argument("--reason", default="")
    cd.add_argument("--out", help="默认放在数据目录里：共享卡片.json")

    a = p.parse_args(argv)

    if a.cmd == "web":
        from .web import serve
        serve(a.host, a.port)
        return
    if a.cmd == "exam":
        from .exam import run_form_exam, run_semantic_exam
        from .exam_cards import run_card_exam
        from .exam_web import run_web_exam
        scores = []
        for title, run in (("表单腕", run_form_exam), ("语义腕", run_semantic_exam), ("经验卡片规则", run_card_exam), ("网页防护", run_web_exam)):
            print(f"\n—— {title} ——")
            try:
                scores.append(run()["得分"])
            except Exception as e:             # 规则被改坏时可能考到一半就出错，按没过算
                print(f"✗ 考到一半出错，按没过算：{type(e).__name__}: {e}")
                scores.append(0)
        ok = all(s == 100 for s in scores)
        print("\n全部通过，可以用。" if ok else "\n有题没过，先别用。")
        sys.exit(0 if ok else 1)

    from .hub import Hub, Request
    from .arms.base import InFile
    hub = Hub()

    if a.cmd == "run":
        text = a.text
        if a.text_file:
            text = Path(a.text_file).read_text(encoding="utf-8")
        files = [InFile(Path(f).name, Path(f).read_bytes()) for f in a.image + a.file]
        opts = dict(o.split("=", 1) for o in a.opt if "=" in o)
        res = hub.process(Request(text=text, files=files, compliance_ok=a.ok, arm_hint=a.arm, options=opts))
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif a.cmd == "correct":
        res = hub.correct(a.receipt_id, a.field, a.value)
        print(json.dumps(res, ensure_ascii=False, indent=2) if res else "找不到这张回执")
    elif a.cmd == "export":
        from .training import export_training
        print(json.dumps(export_training(hub.bb, _out(hub, a.out, "训练数据_表单腕.jsonl"), replay_ratio=a.replay), ensure_ascii=False, indent=2))
    elif a.cmd == "stats":
        print(json.dumps({**hub.bb.stats(), "经验卡片": hub.cards.stats()}, ensure_ascii=False, indent=2))
    elif a.cmd == "ask":
        res = hub.process(Request(text="问经验：" + a.question, arm_hint="经验腕", options={"提问人": a.who}))
        print(res["综合"])
    elif a.cmd == "card":
        print(card_cmd(hub, a))


def _out(hub, given, name) -> Path:
    return ROOT / (given or Path(hub.cfg["数据目录"]) / name)


def card_cmd(hub, a) -> str:
    cs = hub.cards
    try:
        if a.action == "list":
            rows = cs.list(status=a.status, who=a.who)
            return "\n".join(f"{c['卡片编号']}  {c['状态']:<6}  {c['观点归属']:<4}  {c['类型']:<5}  "
                             f"{c['场景'].get('对象') or '—':<10}  {'、'.join(p.get('代号','') for p in c['贡献者'])}"
                             for c in rows) or "没有卡片。"
        if a.action == "export":
            out = _out(hub, a.out, "共享卡片.json")
            out.parent.mkdir(parents=True, exist_ok=True)
            pack = cs.export_shared()
            out.write_text(json.dumps(pack, ensure_ascii=False, indent=1), encoding="utf-8")
            return f"已导出 {len(pack['卡片'])} 张共享到经验交换仓库的卡片：{out}"
        if not a.card_id:
            return "请写卡片编号。"
        if a.action == "show":
            c = cs.get(a.card_id)
            return json.dumps({**c, "操作记录": cs.events(a.card_id)}, ensure_ascii=False, indent=1) if c else "找不到这张卡片。"
        if not a.by:
            return "请用 --by 写明是谁在操作（贡献者本人的代号，或试点负责人）。"
        if a.action == "edit":
            c = cs.edit(a.card_id, a.path, a.value, a.by)
        elif a.action == "submit":
            c = cs.submit(a.card_id, a.by)
        elif a.action == "confirm":
            c = cs.confirm(a.card_id, a.by, a.sign, a.scope, a.name)
        elif a.action == "share":
            c = cs.share(a.card_id, a.by)
        else:
            c = cs.withdraw(a.card_id, a.by, a.reason)
        return f"{c['卡片编号']} 现在的状态：{c['状态']}"
    except (KeyError, ValueError, PermissionError) as e:
        return f"没有完成：{e}"


if __name__ == "__main__":
    main()
