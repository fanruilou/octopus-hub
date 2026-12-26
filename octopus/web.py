"""本地网页界面。只监听本机（127.0.0.1），数据不出这台电脑。

你浏览别的网站时，那些网页也能悄悄往 127.0.0.1 发请求。这里用四道关挡住它们，由 python -m octopus exam 检查：
  1. 只认本机地址：地址栏不是 127.0.0.1 / localhost 的一律拒绝（防止恶意域名解析到本机）
  2. 只认本页面：别的网站发来的提交、跨站来读接口的，一律拒绝（看 Origin 和 Sec-Fetch-Site）
  3. 令牌：每次启动随机生成，只写在本页面里；提交时不带或带错，一律拒绝
  4. 不许被嵌进别的网页（防止套框骗点击），页面里也只执行自己的脚本
挡不住的：能在这台电脑上运行程序的人。页面没有登录，"当前操作人"是自己填的。
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request
from werkzeug.exceptions import HTTPException

from .arms.base import InFile
from .cards import card_text
from .hub import COMPLIANCE_TEXT, Hub, Request

STATIC = Path(__file__).parent / "static"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
TOKEN_HEADER = "X-Octopus-Token"


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def create_app(config_path=None, host: str = "127.0.0.1") -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
    app.json.sort_keys = False          # 保持栏目顺序和模板一致
    app.json.ensure_ascii = False
    hub = Hub(config_path)
    app.config["HUB"] = hub

    token = secrets.token_urlsafe(32)   # 每次启动都换
    allowed = LOOPBACK | {host.strip("[]").lower()}
    any_ip = host in ("0.0.0.0", "::")  # 明确要对外监听时，也认本机的其他 IP；域名仍然不认

    # ———————————————— 四道关 ————————————————
    def deny(msg, **more):
        return jsonify({"错误": msg, **more}), 403

    @app.before_request
    def gate():
        try:
            name = (urlsplit("//" + request.host).hostname or "").lower()
        except ValueError:
            name = ""
        if name not in allowed and not (any_ip and _is_ip(name)):
            return deny("只能用本机地址打开，例如 http://127.0.0.1:8765")
        origin = request.headers.get("Origin")
        if origin is not None and origin != f"{request.scheme}://{request.host}":
            return deny("请求来自别的网站，已拒绝")
        if request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
            return deny("请求来自别的网站，已拒绝")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            got = request.headers.get(TOKEN_HEADER, "")
            if not hmac.compare_digest(got.encode("utf-8"), token.encode("utf-8")):
                return deny("页面令牌不对或已过期，请刷新页面再试", 令牌过期=True)

    @app.after_request
    def seal(resp):
        h = resp.headers
        h["X-Frame-Options"] = "DENY"
        h["X-Content-Type-Options"] = "nosniff"
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["Referrer-Policy"] = "no-referrer"
        h["Cache-Control"] = "no-store"
        h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        return resp

    @app.errorhandler(HTTPException)
    def http_error(e):
        return jsonify({"错误": f"没有完成（{e.code} {e.name}）"}), e.code

    def page(name: str) -> Response:
        """把令牌和脚本口令写进页面。口令每次打开都换，混进页面里的别的脚本没有口令，不会执行。"""
        nonce = secrets.token_urlsafe(16)
        html = (STATIC / name).read_text(encoding="utf-8").replace("__TOKEN__", token).replace("__NONCE__", nonce)
        resp = Response(html, mimetype="text/html")
        resp.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
            "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        return resp

    def body() -> dict:
        d = request.get_json(silent=True)          # 只收 application/json
        return d if isinstance(d, dict) else {}

    # ———————————————— 页面和处理 ————————————————
    @app.get("/")
    def index():
        return page("index.html")

    @app.get("/api/status")
    def status():
        return jsonify({
            "本地模型": "已连接" if hub.llm.available() else ("已启用但连不上" if hub.llm.enabled else "未启用"),
            "视觉模型": hub.llm.vision_model if hub.llm.enabled else "",
            "表单识别后端": hub.cfg.get("表单腕", {}).get("识别后端", "auto"),
            "腕": list(hub.arms),
            "合规声明": COMPLIANCE_TEXT,
            "阈值": {"需复核": hub.review_th, "直连下游": hub.link_th},
        })

    @app.post("/api/process")
    def process():
        files = [InFile(f.filename or "upload", f.read()) for f in request.files.getlist("files") if f]
        req = Request(
            text=request.form.get("text", ""),
            files=files,
            compliance_ok=request.form.get("compliance") == "1",
            arm_hint=request.form.get("arm") or None,
        )
        return jsonify(hub.process(req))

    @app.post("/api/correct")
    def correct():
        d = body()
        res = hub.correct(d.get("receipt_id", ""), d.get("field", ""), str(d.get("value", "")))
        return (jsonify(res), 200) if res else (jsonify({"错误": "找不到回执"}), 404)

    @app.get("/api/stats")
    def stats():
        return jsonify({**hub.bb.stats(), "经验卡片": hub.cards.stats()})

    # ———————————————— 经验卡片 ————————————————
    @app.get("/cards")
    def cards_page():
        return page("cards.html")

    @app.get("/api/cards")
    def cards_list():
        rows = hub.cards.list(status=request.args.get("status") or None, who=request.args.get("who") or None)
        q = (request.args.get("q") or "").strip()
        if q:
            rows = [c for c in rows if q in card_text(c) or q in c["卡片编号"]]
        return jsonify([{"编号": c["卡片编号"], "状态": c["状态"], "类型": c["类型"], "对象": c["场景"].get("对象", ""),
                         "任务": c["场景"].get("任务", ""), "观点归属": c["观点归属"],
                         "贡献者": [p.get("代号", "") for p in c["贡献者"]], "更新": c["更新"],
                         "有内容": any(c["内容"].values()), "原话数": len(c["原话"]),
                         "说看不一致": len(c.get("说看对照", []))} for c in rows])

    @app.get("/api/cards/<cid>")
    def card_get(cid):
        c = hub.cards.get(cid)
        return (jsonify({"卡片": c, "操作记录": hub.cards.events(cid)}), 200) if c else (jsonify({"错误": "找不到卡片"}), 404)

    @app.post("/api/cards/<cid>/<action>")
    def card_action(cid, action):
        d = body()
        by = str(d.get("by") or "").strip()
        if not by:
            return jsonify({"错误": "请先在页面上方填写当前操作人"}), 400
        try:
            if action == "edit":
                changes = d.get("changes")
                c = hub.cards.edit_many(cid, changes if isinstance(changes, dict) else {}, by, seen=d.get("seen") or None)
            elif action == "submit":
                c = hub.cards.submit(cid, by)
            elif action == "confirm":
                c = hub.cards.confirm(cid, by, d.get("sign") or None, d.get("scope") or None, d.get("name") or None,
                                      seen=d.get("seen") or None)
            elif action == "share":
                c = hub.cards.share(cid, by)
            elif action == "withdraw":
                c = hub.cards.withdraw(cid, by, str(d.get("reason") or ""))
            else:
                return jsonify({"错误": "未知操作"}), 400
        except PermissionError as e:
            return jsonify({"错误": str(e)}), 403
        except (KeyError, ValueError) as e:
            return jsonify({"错误": str(e)}), 400
        return jsonify({"卡片": c, "操作记录": hub.cards.events(cid)})

    @app.get("/api/cards_export")
    def cards_export():
        pack = json.dumps(hub.cards.export_shared(), ensure_ascii=False, indent=1)
        return Response(pack, mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''%E5%85%B1%E4%BA%AB%E5%8D%A1%E7%89%87.json"})

    @app.post("/api/ask")
    def ask():
        d = body()
        res = hub.process(Request(text="问经验：" + str(d.get("q") or ""), arm_hint="经验腕",
                                  options={"提问人": str(d.get("who") or "")}))
        r = res["回执"][0]
        return jsonify({"回答": r["结论"].get("回答", ""), "摘要": r["结论"].get("摘要", ""),
                        "引用卡片": r["结论"].get("引用卡片", []), "提示": r["提示"]})

    return app


def serve(host="127.0.0.1", port=8765):
    app = create_app(host=host)
    print(f"\n章鱼中枢已启动：在浏览器打开 http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}\n按 Ctrl+C 停止。\n")
    if host.strip("[]").lower() not in LOOPBACK:
        print("⚠ 现在同一网络里的其他电脑也能打开。页面没有登录，谁打开都能看到、修改全部卡片。不是必须的话，请改回 127.0.0.1。\n")
    app.run(host=host, port=port, debug=False)
