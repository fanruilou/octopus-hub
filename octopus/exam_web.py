"""给网页考试：别的网站（以及恶意域名）能不能动到本机的卡片。任何一条不过都不要打开网页用。"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

from .cards import blank_card
from .config import ROOT

HOME = "http://127.0.0.1:8765"
EVIL = "http://evil.example"


def run_web_exam(verbose=True) -> dict:
    try:
        from .web import TOKEN_HEADER, create_app
    except ImportError as e:
        if verbose:
            print(f"✗ 网页防护没有考：缺少依赖（{e}）。先运行 pip install -r requirements.txt")
        return {"得分": 0.0, "明细": []}

    tmp = Path(tempfile.mkdtemp())                      # 用临时数据库，不碰真实数据
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    cfg["数据目录"], cfg["黑板数据库"] = str(tmp), str(tmp / "exam.db")
    cfg["本地模型"] = {"启用": False}
    (tmp / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    app = create_app(tmp / "config.json")
    cs, web = app.config["HUB"].cards, app.test_client()
    results = []

    def check(name, ok, detail=""):
        results.append((name, ok, detail))
        if verbose:
            print(("✓ " if ok else "✗ ") + name + ("" if ok else f"    {detail}"))

    def card():
        c = cs.add(blank_card(场景={"任务": "泵房巡查", "对象": "压力表"}, 内容={"看什么": "压力表", "为什么": "先看它"},
                              贡献者=[{"代号": "E1", "角色": "专家"}], 状态="待本人审核"))
        return cs.confirm(c["卡片编号"], by="E1", scope="培训组")["卡片编号"]

    def token_of(client):
        return re.search(r'name="octopus-token" content="([^"]+)"', client.get("/cards", base_url=HOME).get_data(as_text=True)).group(1)

    a, state = card(), lambda i: cs.get(i)["状态"]
    good = {TOKEN_HEADER: token_of(web), "Origin": HOME}
    payload = json.dumps({"by": "随便谁"})

    r = [web.post(f"/api/cards/{a}/{x}", base_url=HOME, data=payload, content_type=t, headers=h)
         for x in ("withdraw", "share") for t in ("text/plain", "application/json")
         for h in ({}, {TOKEN_HEADER: "猜的"}, {"Origin": EVIL}, {"Origin": "null"})]
    check("1. 没有令牌或令牌不对的撤回、共享，一律拒绝", all(x.status_code == 403 for x in r) and state(a) == "本人已确认",
          str([x.status_code for x in r]) + state(a))

    r = [web.post(f"/api/cards/{a}/withdraw", base_url=HOME, data=payload, content_type="application/json",
                  headers={**good, "Origin": o}) for o in (EVIL, "null", "http://127.0.0.1:9999", "https://127.0.0.1:8765")]
    check("2. 就算令牌泄露，从别的网站发来的提交也拒绝", all(x.status_code == 403 for x in r) and state(a) == "本人已确认", str([x.status_code for x in r]))

    r = [web.open(p, method=m, base_url="http://evil.example:8765", data=payload, content_type="application/json",
                  headers={**good, "Origin": "http://evil.example:8765"})
         for m, p in (("GET", "/"), ("GET", "/cards"), ("GET", "/api/cards"), ("GET", "/api/cards_export"), ("POST", f"/api/cards/{a}/withdraw"))]
    check("3. 恶意域名指到本机时，页面和数据都不给", all(x.status_code == 403 for x in r) and state(a) == "本人已确认", str([x.status_code for x in r]))

    r = [web.get(p, base_url=HOME, headers={"Sec-Fetch-Site": s}) for p in ("/api/cards", f"/api/cards/{a}", "/api/cards_export")
         for s in ("cross-site", "same-site")]
    check("4. 别的网站跨站来读卡片，拒绝", all(x.status_code == 403 for x in r), str([x.status_code for x in r]))

    r = [web.get(p, base_url=HOME) for p in ("/", "/cards")]
    ok5 = all(x.status_code == 200 and x.headers.get("X-Frame-Options") == "DENY" and "frame-ancestors 'none'" in x.headers.get("Content-Security-Policy", "")
              and "script-src 'nonce-" in x.headers.get("Content-Security-Policy", "") and "__TOKEN__" not in x.get_data(as_text=True)
              and "__NONCE__" not in x.get_data(as_text=True) for x in r)
    check("5. 页面不能被嵌进别的网页，混进来的脚本不执行", ok5, str(dict(r[1].headers)))

    r = web.post(f"/api/cards/{a}/edit", base_url=HOME, json={"by": "E1", "changes": {"内容.为什么": "改了", "贡献者.0.代号": "坏人", "共享范围": "经验交换仓库"}}, headers=good)
    c = cs.get(a)
    check("6. 网页接口也不能改贡献者和共享范围，夹带的整批不生效", r.status_code == 403 and c["贡献者"][0]["代号"] == "E1" and
          c["共享范围"] == "培训组" and c["内容"]["为什么"] == "先看它" and c["状态"] == "本人已确认", r.get_data(as_text=True))

    r1 = web.post(f"/api/cards/{a}/share", base_url=HOME, json={"by": "E1"}, headers=good); s1 = state(a)
    r2 = web.post(f"/api/cards/{a}/withdraw", base_url="http://localhost:8765", json={"by": "E1"}, headers={**good, "Origin": "http://localhost:8765"})
    check("7. 自己的页面照常能共享、撤回", r1.status_code == 200 and s1 == "已共享" and r2.status_code == 200 and state(a) == "已撤回", f"{r1.status_code} {s1} {r2.status_code}")

    other = create_app(tmp / "config.json")
    check("8. 令牌每次启动都换", token_of(other.test_client()) != good[TOKEN_HEADER] and len(good[TOKEN_HEADER]) >= 40)

    got = sum(1 for _, ok, _ in results if ok)
    score = round(100 * got / len(results), 1)
    if verbose:
        print(f"\n网页防护：{got}/{len(results)} = {score} 分")
    for x in (app, other):
        x.config["HUB"].bb.conn.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return {"得分": score, "明细": [{"题目": n, "通过": ok, "说明": d} for n, ok, d in results]}
