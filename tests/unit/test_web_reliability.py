# -*- coding: utf-8 -*-
"""联网可靠性大修回归(2026-12-21 实测: 单页超时 120s 拖垮整任务)。

覆盖: 读页短超时快速失败换 Jina / 全失败人话不抛 / RSS 解析 /
Brave+Jina 渠道 / 搜索缓存 / 执行器 web 封顶 / 单任务联网熔断 /
轮询日志不刷屏 / 设置页联网 Key 保存不回显。零网络零 key(mock)。
"""
import json
import socket
import time
import types

import pytest

from learning_harness.tools import web

_REAL_KEENABLE_PUBLIC = web._search_keenable_public


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    import ipaddress

    def fake_getaddrinfo(host, port, *a, **k):
        try:
            ip = str(ipaddress.ip_address(host))
        except ValueError:
            ip = "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    fake_socket = types.SimpleNamespace(
        getaddrinfo=fake_getaddrinfo, gaierror=socket.gaierror,
        AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM)
    monkeypatch.setattr(web, "socket", fake_socket)
    for env in ("KEENABLE_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    web._SEARCH_CACHE.clear()

    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    monkeypatch.setattr(web, "_search_keenable_public",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("off")))


class _Resp:
    def __init__(self, text="", status=200, ctype="text/html", url="https://example.com/",
                 payload=None):
        self.text = text
        self.status_code = status
        self.headers = {"content-type": ctype}
        self.url = url
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise IOError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_open_page_timeout_falls_back_to_jina(monkeypatch):
    """直连超时(Google News RSS 实测场景) → 立刻换 Jina, 不等 120 秒。"""
    import httpx

    def fake_get(self, url, **kw):
        if "r.jina.ai" in url:
            return _Resp("Title: 新闻页\n\n正文内容在这里, 足够长。" * 3)
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(web._CappedClient, "get", fake_get)
    started = time.monotonic()
    out = web.open_page(".", {"url": "https://news.example.com/rss"})
    assert time.monotonic() - started < 5
    assert "Jina Reader" in out and "新闻页" in out


def test_open_page_all_fail_human_not_raise(monkeypatch):
    import httpx
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: (_ for _ in ()).throw(
                            httpx.ConnectTimeout("slow")))
    out = web.open_page(".", {"url": "https://slow.example.com/"})
    assert "没打开" in out and "不要再重试这个网址" in out
    assert "搜索" in out  # 给模型下一步: 用搜索摘要/换来源


def test_open_page_rss_parsed(monkeypatch):
    import httpx
    rss = ("<?xml version=\"1.0\"?><rss><channel><item>"
           "<title>AI 大新闻</title><link>https://a.example/1</link>"
           "<pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>"
           "<description>摘要文字</description></item>"
           "<item><title>第二条</title><link>https://a.example/2</link></item>"
           "</channel></rss>")
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: _Resp(rss, ctype="application/rss+xml"))
    out = web.open_page(".", {"url": "https://news.example.com/rss"})
    assert "订阅源" in out and "AI 大新闻" in out
    assert "来源: https://a.example/1" in out and "<item>" not in out


def test_search_brave_channel(monkeypatch):
    import httpx
    monkeypatch.setenv("BRAVE_API_KEY", "brave-test")
    payload = {"web": {"results": [
        {"title": "Brave <b>结果</b>", "url": "https://b.example/",
         "description": "描述"}]}}
    seen = {}

    def fake_get(self, url, **kw):
        seen["url"] = url
        return _Resp(payload=payload)

    monkeypatch.setattr(web._CappedClient, "get", fake_get)
    out = web.search(".", {"query": "brave test unique"})
    assert "provider=brave" in out and "Brave 结果" in out
    assert "api.search.brave.com" in seen["url"]


def test_search_jina_channel(monkeypatch):
    import httpx
    monkeypatch.setenv("JINA_API_KEY", "jina-test")
    payload = {"data": [{"title": "Jina 结果", "url": "https://j.example/",
                         "description": "正文摘要"}]}
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: _Resp(payload=payload))
    out = web.search(".", {"query": "jina test unique"})
    assert "provider=jina" in out and "https://j.example/" in out


def test_search_keyed_failure_switches_channel(monkeypatch):
    """有 Key 渠道挂了自动换下一个, 不整任务失败。"""
    import httpx
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setenv("BRAVE_API_KEY", "brave-test")

    def fake_post(self, url, **kw):
        raise IOError("tavily down")

    payload = {"web": {"results": [{"title": "兜底成功", "url": "https://b.example/",
                                    "description": "x"}]}}
    monkeypatch.setattr(httpx.Client, "post", fake_post)
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: _Resp(payload=payload))
    out = web.search(".", {"query": "switch channel unique"})
    assert "provider=brave" in out and "兜底成功" in out


def test_search_cache_no_repeat_network(monkeypatch):
    import httpx
    calls = {"n": 0}
    html = '<li class="b_algo"><h2><a href="https://a.example/">标题</a></h2><p>摘要</p></li>'

    def fake_get(self, url, **kw):
        calls["n"] += 1
        return _Resp(html)

    monkeypatch.setattr(web._CappedClient, "get", fake_get)
    web.search(".", {"query": "cache unique query"})
    web.search(".", {"query": "cache unique query"})
    assert calls["n"] == 1


def test_web_channels_status_no_key_leak(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-value")
    chans = web.web_channels()
    tavily = next(c for c in chans if c["id"] == "tavily")
    assert tavily["configured"] is True and "1000" in tavily["free"]
    assert "tvly-secret-value" not in json.dumps(chans, ensure_ascii=False)
    assert next(c for c in chans if c["id"] == "bing")["configured"] is True


def test_executor_caps_web_timeout():
    """联网工具执行器封顶 20s, 不再跟全局 120s。"""
    from learning_harness.tools.executor import ToolExecutor, WEB_TOOL_TIMEOUT_S
    from learning_harness.tools.registry import ToolRegistry
    from learning_harness.tools.workspace import ToolError

    reg = ToolRegistry(".")
    reg._tools["web.slow"] = {
        "name": "web.slow", "description": "slow", "args": {},
        "risk": "low", "side_effects": False, "approval": "never",
        "idempotent": True,
        "fn": lambda root, args: time.sleep(30) or "done"}
    ex = ToolExecutor(reg, timeout_s=120)
    # 直接验证封顶常量与快速失败文案(不真等 20s: 缩小常量)
    import learning_harness.tools.executor as exmod
    old = exmod.WEB_TOOL_TIMEOUT_S
    exmod.WEB_TOOL_TIMEOUT_S = 1
    try:
        started = time.monotonic()
        with pytest.raises(ToolError, match="超时\\(1s\\)"):
            ex.execute("web.slow", {})
        assert time.monotonic() - started < 5
    finally:
        exmod.WEB_TOOL_TIMEOUT_S = old
    assert WEB_TOOL_TIMEOUT_S <= 20


def test_orchestrator_web_budget_circuit_breaker():
    """模型反复搜索: 超过上限熔断, 逼它用已有结果作答。"""
    import asyncio

    from learning_harness.core.config import HarnessConfig
    from learning_harness.harness.orchestrator import Orchestrator
    from learning_harness.harness.policy_engine import PolicyEngine
    from learning_harness.tools.registry import ToolRegistry

    cfg = HarnessConfig()
    cfg.web_search_max_per_run = 2
    calls = {"search": 0}

    class FakeProvider:
        def __init__(self):
            self.n = 0

        async def chat(self, messages):
            self.n += 1
            if self.n <= 4:
                content = json.dumps({"type": "tool_call", "name": "web.search",
                                      "arguments": {"query": f"q{self.n}"}})
            else:
                content = json.dumps({"type": "final", "content": "答完了"})
            return {"content": content, "latency_ms": 1, "model": "fake",
                    "usage": {"total_tokens": 10}}

    reg = ToolRegistry(".")
    orig = reg._tools["web.search"]["fn"]

    def fake_search(root, args):
        calls["search"] += 1
        return "[web.search] provider=bing · 1 结果\n1. 标题\n   来源: https://a.example/"

    reg._tools["web.search"] = {**reg._tools["web.search"], "fn": fake_search}
    events = []
    meta = {t["name"]: {"approval": t["approval"]} for t in reg.specs()}
    orch = Orchestrator(cfg, FakeProvider(), reg,
                        PolicyEngine(".", cfg.approval_policy, tool_meta=meta),
                        on_event=lambda t, p: events.append(t))
    out = asyncio.run(orch.run("查今日新闻"))
    assert out["status"] == "done"
    assert calls["search"] == 2                      # 第 3/4 次被熔断, 没真联网
    assert "tool.web_budget" in events
    reg._tools["web.search"] = {**reg._tools["web.search"], "fn": orig}


def test_polling_log_not_spammed(tmp_path, monkeypatch):
    """活动轮询正常响应不写日志; 其他接口照记。"""
    from fastapi.testclient import TestClient

    from learning_harness.api import app as appmod
    from learning_harness.core.config import HarnessConfig

    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    lines = []
    monkeypatch.setattr(appmod, "log_event",
                        lambda stage, level, msg, **kw: lines.append(msg))
    cfg = HarnessConfig()
    cfg.data_dir = str(tmp_path / "data")
    client = TestClient(appmod.create_app(cfg))
    for _ in range(3):
        assert client.get("/api/activity").status_code == 200
    assert not any("/api/activity" in m for m in lines)
    assert client.get("/api/settings").status_code == 200
    assert any("/api/settings" in m for m in lines)


def test_settings_web_keys_saved_not_echoed(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from learning_harness.api import app as appmod
    from learning_harness.core.config import HarnessConfig

    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    cfg = HarnessConfig()
    cfg.data_dir = str(tmp_path / "data")
    client = TestClient(appmod.create_app(cfg))
    r = client.post("/api/settings", json={
        "preset": "custom", "base_url": "https://api.example.com/v1",
        "model_name": "m1", "keenable_api_key": "keen-secret-789",
        "tavily_api_key": "tvly-secret-123",
        "jina_api_key": "jina-secret-456"})
    assert r.status_code == 200, r.text
    assert "tvly-secret-123" not in r.text
    assert "keen-secret-789" not in r.text
    s = client.get("/api/settings").json()
    assert "tvly-secret-123" not in json.dumps(s)
    chans = {c["id"]: c for c in s["web_channels"]}
    assert chans["keenable"]["configured"] is True
    assert chans["keenable_public"]["configured"] is True
    assert chans["tavily"]["configured"] is True
    assert chans["jina"]["configured"] is True
    assert chans["brave"]["configured"] is False


def test_search_keenable_keyed_channel(monkeypatch):
    """Keenable 有 Key: 链首优先, X-API-Key 鉴权, realtime, 结果解析。"""
    import httpx
    monkeypatch.setenv("KEENABLE_API_KEY", "keen-test")
    payload = {"mode": "realtime", "results": [
        {"title": "Keenable <b>结果</b>", "url": "https://k.example/",
         "snippet": "摘要", "published_at": "2026-12-30T00:00:00Z"},
        {"title": "无URL条目", "snippet": "丢弃"}]}
    seen = {}

    def fake_post(self, url, **kw):
        seen["url"] = url
        seen["headers"] = kw.get("headers") or {}
        seen["json"] = kw.get("json") or {}
        return _Resp(payload=payload)

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    out = web.search(".", {"query": "keenable keyed unique"})
    assert "provider=keenable" in out and "Keenable 结果" in out
    assert "2026-12-30" in out and "无URL条目" not in out
    assert seen["url"] == "https://api.keenable.ai/v1/search"
    assert seen["headers"].get("X-API-Key") == "keen-test"
    assert seen["json"].get("mode") == "realtime"
    assert "keen-test" not in out


def test_search_keenable_public_no_key(monkeypatch):
    """无 Key 走 Keenable 公共端点(带 Title 头), 不填 Key 也能搜。"""
    import httpx
    monkeypatch.setattr(web, "_search_keenable_public", _REAL_KEENABLE_PUBLIC)
    payload = {"mode": "pro", "results": [
        {"title": "公共端点结果", "url": "https://p.example/",
         "description": "描述兜底"}]}
    seen = {}

    def fake_post(self, url, **kw):
        seen["url"] = url
        seen["headers"] = kw.get("headers") or {}
        return _Resp(payload=payload)

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    out = web.search(".", {"query": "keenable public unique"})
    assert "provider=keenable_public" in out and "公共端点结果" in out
    assert seen["url"].endswith("/v1/search/public")
    assert seen["headers"].get("X-Keenable-Title") == "learning-harness"
    assert "X-API-Key" not in seen["headers"]


def test_search_keenable_failure_switches_to_bing(monkeypatch):
    """Keenable 挂了/空响应自动换 Bing, 不整任务失败。"""
    import httpx
    monkeypatch.setenv("KEENABLE_API_KEY", "keen-test")
    monkeypatch.setattr(httpx.Client, "post",
                        lambda self, url, **kw: _Resp(payload={"results": []}))
    html = '<li class="b_algo"><h2><a href="https://a.example/">Bing兜底</a></h2><p>摘要</p></li>'
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: _Resp(html))
    out = web.search(".", {"query": "keenable empty switch unique"})
    assert "provider=bing" in out and "Bing兜底" in out
