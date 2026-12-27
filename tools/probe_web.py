"""Run against a real loopback HTTP server and two isolated Chrome contexts."""

import os
import socket
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

from moiraloom_server.auth import operator
from moiraloom_server.web import create_app

OUT = Path(".runs/m3")
CHROME = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")


def click(p, name):
    p.get_by_role("button", name=name, exact=name != "沟通").click()


def check(p, txt):
    expect(p.get_by_text(txt, exact=True).first).to_be_visible(timeout=15000)


def capture(p, key):
    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth"), key
    assert p.locator("aside button").evaluate_all(
        "nodes => nodes.every(el => el.scrollWidth <= el.clientWidth + 1)"
    ), key
    p.screenshot(path=str(OUT / (key + ".png")), full_page=True)


def listen(c, path, last):
    with c.stream("GET", path, headers={"Last-Event-ID": str(last)}) as response:
        assert response.status_code == 200
        lines = []
        for line in response.iter_lines():
            if line.startswith("id:"):
                lines.append(int(line[4:]))
            if line.startswith("data:"):
                lines.append(line)
            if line.startswith(": heartbeat"):
                return lines


def probe(browser, url, db):
    errors = []

    def start(ctx):
        p = ctx.new_page()
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.set_default_timeout(8000)
        p.goto(url, wait_until="networkidle")
        return p

    def join(name, width):
        ctx = browser.new_context(viewport={"width": width, "height": 900})
        p = start(ctx)
        capture(p, name + "-entry")
        click(p, "使用邀请码注册")
        p.get_by_label("账号").fill(name)
        p.get_by_label("密码").fill("example-long-pass")
        p.get_by_label("邀请码").fill(operator(db))
        click(p, "注册并登录")
        click(p, "新建游戏")
        check(p, "实时连接")
        capture(p, name + "-market")
        return p

    a = join("alice", 1320)
    b = join("bob", 390)
    ctx = a.context
    game = ctx.request.get(url + "/api/v1/games").json()[0]["game"]
    path = "/api/v1/games/" + game
    assert b.context.request.get(url + path + "/view").status == 404
    with httpx.Client(
        base_url=url, cookies={i["name"]: i["value"] for i in ctx.cookies()}
    ) as c:
        initial = listen(c, path + "/events", 0)
        assert len(initial) == 2 and "CREATED" in initial[1]
        assert listen(c, path + "/events", initial[0]) == []
        assert listen(c, path + "/events", 10**12) == [initial[0], "data: {}"]
        stale = start(ctx)
        stale.route("**/events?*", lambda route: route.abort())
        stale.locator(".save").first.click()
        check(stale, "等待你行动")
        click(a, "沟通")
        a.get_by_placeholder("输入消息", exact=False).fill("alice-only-123")
        click(a, "发送")
        a.get_by_text("第 1 天").wait_for()
        check(a, "alice-only-123")
        check(a, "想找一套自住房，能帮我确认一下最早交付日吗？")
        capture(a, "messages")
        click(stale, "等待一轮")
        expect(stale.get_by_role("alert")).to_contain_text("本轮已更新")
        stale.close()
        rows = listen(c, path + "/events", initial[0])
        assert (
            rows
            and rows[::2] == sorted(set(rows[::2]))
            and "alice-only" not in str(rows)
        )
        assert not listen(c, path + "/events", rows[-2])
        click(b, "沟通")
        capture(b, "mobile-chat")
        assert "alice-only" not in b.locator("body").inner_text()
        click(b, "等待一轮")
        b.get_by_text("第 1 天").wait_for()
        click(b, "暂停")
        check(b, "已暂停")
        click(b, "继续游戏")
        check(b, "等待你行动")
        click(a, "等待一轮")
        expect(a.get_by_test_id("state")).to_contain_text("角色行动中")
        a.close()
        for _ in range(120):
            state = c.get(path).json()
            if state["state"] == "READY":
                break
            time.sleep(0.1)
        assert state["seq"] == 18, state
        a = start(ctx)
        a.locator(".save").first.click()
        a.get_by_text("第 2 天").wait_for()
        click(a, "沟通")
        check(a, "alice-only-123")
        assert c.get(path).json()["seq"] == 18
        operator(db, "alice")
        check(a, "登录")
        assert c.get(path).status_code == 401
        click(b, "调查")
        click(b, "检索")
        check(b, "没有可见的相关记录。")
        click(b, "交易")
        check(b, "暂无协议")
        click(b, "退出登录")
        check(b, "登录")
    assert not errors, errors
    print(
        "PASS: two sessions, SSE replay/resync/revoke, stale menu, delivery, pause/resume, offline recovery, isolation, investigation, trades, logout"
    )


def main():
    OUT.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as d, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        db = Path(d) / "probe.db"
        app = create_app(db, url, demo=True, static="web/one-house/dist")
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3)
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    executable_path=os.getenv("CHROME_PATH")
                    or (str(CHROME) if CHROME.exists() else None),
                )
                try:
                    probe(browser, url, db)
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


if __name__ == "__main__":
    main()
