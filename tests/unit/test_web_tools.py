# -*- coding: utf-8 -*-
"""web 工具测试: SSRF 硬闸(回环/内网/重定向逐跳)/正文提取/搜索降级链(mock)。零网络零 key。"""
import io
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from learning_harness.tools import web
from learning_harness.tools.workspace import ToolError


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """零网络: DNS 解析全部 mock。公网域名解析到公网 IP, .invalid 解析失败,
    IP 字面量原样返回(SSRF 闸据此判定)。宿主的 fake-IP DNS 不再污染测试。"""
    import ipaddress

    def fake_getaddrinfo(host, port, *a, **k):
        if host.endswith(".invalid"):
            raise socket.gaierror(f"Name or service not known: {host}")
        try:
            ip = str(ipaddress.ip_address(host))
        except ValueError:
            ip = "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    monkeypatch.setattr(web.socket, "getaddrinfo", fake_getaddrinfo)


@pytest.fixture
def local_server():
    """本地服务器 — web.fetch 的 SSRF 闸应当拒绝它(127.0.0.1 是私网)。"""
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_ssrf_blocks_loopback(local_server):
    with pytest.raises(ToolError, match="非公网|回环"):
        web.fetch(".", {"url": f"http://127.0.0.1:{local_server.server_address[1]}/x"})


def test_ssrf_blocks_private_and_link_local():
    for url in ("http://10.0.0.1/x", "http://192.168.1.1/x", "http://169.254.169.254/meta",
                "http://[::1]/x", "file:///etc/passwd", "ftp://example.com"):
        with pytest.raises(ToolError):
            web.fetch(".", {"url": url})


def test_ssrf_blocks_nonexistent_host():
    with pytest.raises(ToolError, match="解析失败"):
        web.fetch(".", {"url": "http://this-host-does-not-exist-lh-test.invalid/x"})


def test_fetch_redirect_revalidated(local_server, monkeypatch):
    """重定向到私网 = 第二跳被闸拦下(ToolError, 不会静默跟随)。"""
    import httpx

    class FakeResp:
        status_code = 302
        headers = {"location": "http://192.168.1.1/admin"}

        def __init__(self):
            self.text = ""

    calls = []

    def fake_get(self, url, **kw):
        calls.append(url)
        return FakeResp()

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    with pytest.raises(ToolError, match="SSRF|非公网"):
        web.fetch(".", {"url": "https://example.com/start"})
    assert len(calls) == 1


def test_fetch_success_extracts_body(monkeypatch):
    import httpx

    html = ("<html><head><title>T1</title><script>var x=1;</script></head>"
            "<body><p>hello <b>world</b></p><style>.a{}</style></body></html>")

    class FakeResp:
        status_code = 200
        text = html
        headers = {"content-type": "text/html; charset=utf-8"}
        url = "https://example.com/page"

    monkeypatch.setattr(httpx.Client, "get", lambda self, url, **kw: FakeResp())
    out = web.fetch(".", {"url": "https://example.com/page", "max_chars": 1000})
    assert "HTTP 200" in out and "T1" in out and "hello world" in out
    assert "var x" not in out and ".a{}" not in out


def test_fetch_truncates(monkeypatch):
    import httpx

    class FakeResp:
        status_code = 200
        text = "x" * 5000
        headers = {"content-type": "text/plain"}
        url = "https://example.com/big"

    monkeypatch.setattr(httpx.Client, "get", lambda self, url, **kw: FakeResp())
    out = web.fetch(".", {"url": "https://example.com/big", "max_chars": 100})
    assert "已截断" in out


def _patch_post(monkeypatch, payload):
    import httpx

    class FakeResp:
        status_code = 200
        text = json.dumps(payload)

        def raise_for_status(self):
            pass

        def json(self):
            return payload

    monkeypatch.setattr(httpx.Client, "post", lambda self, url, **kw: FakeResp())


def test_search_tavily_provider(monkeypatch):
    payload = {"results": [{"title": "T", "url": "https://a", "content": "内容"}]}
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    _patch_post(monkeypatch, payload)
    out = web.search(".", {"query": "test", "max_results": 3})
    assert "provider=tavily" in out and "https://a" in out and "内容" in out


def test_search_falls_back_to_ddg_when_no_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    html = ('<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fx.example%2Fa">'
            'Result One</a><a class="result__snippet" href="#">snippet text</a>')
    import httpx

    class FakeResp:
        status_code = 200
        text = html

        def raise_for_status(self):
            pass

    monkeypatch.setattr(httpx.Client, "post", lambda self, url, **kw: FakeResp())
    out = web.search(".", {"query": "test"})
    assert "provider=duckduckgo" in out and "Result One" in out
    assert "https://x.example/a" in out                 # uddg 解码
    assert "snippet text" in out


def test_search_provider_error_falls_back(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    import httpx

    def broken_post(self, url, **kw):
        raise IOError("network down")

    html = '<a class="result__a" href="https://b.example/">B</a>'
    state = {"n": 0}

    def post(self, url, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise IOError("network down")
        return type("R", (), {"status_code": 200, "text": html,
                              "raise_for_status": lambda s: None})()

    monkeypatch.setattr(httpx.Client, "post", post)
    out = web.search(".", {"query": "test"})
    assert "provider=duckduckgo" in out and "B" in out
