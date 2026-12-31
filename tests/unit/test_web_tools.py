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

    # 只换 web 模块里的 socket 引用, 不动全局 socket 模块:
    # 直接改 web.socket.getaddrinfo 会污染同进程所有 DNS(含本地服务器/
    # 其他测试), Windows 上更容易串扰出偶发失败
    import types
    fake_socket = types.SimpleNamespace(
        getaddrinfo=fake_getaddrinfo, gaierror=socket.gaierror,
        AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM)
    monkeypatch.setattr(web, "socket", fake_socket)

    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    monkeypatch.setattr(web, "_search_keenable_public",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("off")))
    web._SEARCH_CACHE.clear()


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
    srv.daemon_threads = True
    th = threading.Thread(target=lambda: srv.serve_forever(poll_interval=0.05),
                          daemon=True)
    th.start()
    yield srv
    srv.shutdown()
    srv.server_close()
    th.join(timeout=30)
    assert not th.is_alive(), "本地服务器线程未结束, Windows 会锁端口/tmp"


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

    monkeypatch.setattr(web._CappedClient, "get", fake_get)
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

    monkeypatch.setattr(web._CappedClient, "get", lambda self, url, **kw: FakeResp())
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

    monkeypatch.setattr(web._CappedClient, "get", lambda self, url, **kw: FakeResp())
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
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: (_ for _ in ()).throw(IOError("bing down")))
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
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: (_ for _ in ()).throw(IOError("bing down")))
    out = web.search(".", {"query": "test"})
    assert "provider=duckduckgo" in out and "B" in out


# ── web.open_page: 只读打开(标题/摘要/链接列表), 不填表不登录 ──

def _patch_get(monkeypatch, html, url="https://example.com/page", status=200,
               ctype="text/html; charset=utf-8"):
    import httpx

    class FakeResp:
        status_code = status
        text = html
        headers = {"content-type": ctype}

        def __init__(self):
            self.url = url

    monkeypatch.setattr(web._CappedClient, "get", lambda self, u, **kw: FakeResp())


def test_open_page_title_summary_links(monkeypatch):
    html = ('<html><head><title>示例页</title>'
            '<meta name="description" content="这是页面简介"></head><body>'
            '<p>第一段正文内容足够长。</p><p>第二段。</p>'
            '<a href="/about">关于我们</a>'
            '<a href="https://other.example/x">外部链接</a>'
            '<a href="/about#team">关于(锚点重复)</a>'
            '<a href="mailto:a@example.com">写信</a>'
            '<a href="http://192.168.1.1/admin">内网管理</a>'
            '<a href="#top">回顶部</a>'
            '</body></html>')
    _patch_get(monkeypatch, html)
    out = web.open_page(".", {"url": "https://example.com/page"})
    assert "标题: 示例页" in out
    assert "正文摘要: 这是页面简介" in out
    assert "第一段正文内容足够长" in out
    assert "关于我们 — https://example.com/about" in out      # 相对链接补全
    assert "外部链接 — https://other.example/x" in out
    assert out.count("https://example.com/about") == 1          # 锚点去重
    assert "mailto:" not in out and "已省略" in out
    assert "内网地址, 不会打开" in out
    assert "只读打开" in out and "不会点击、填表、登录" in out


def test_open_page_summary_from_body_without_meta(monkeypatch):
    _patch_get(monkeypatch, "<html><head><title>T</title></head>"
                            "<body><p>没有简介时用正文开头做摘要。</p></body></html>")
    out = web.open_page(".", {"url": "https://example.com/page"})
    assert "正文摘要: 没有简介时用正文开头做摘要。" in out
    assert "页面链接: 无" in out


def test_open_page_login_form_explained_not_attempted(monkeypatch):
    html = ('<html><head><title>登录</title></head><body>'
            '<form action="/login" method="post">'
            '<input name="u"><input type="password" name="p">'
            '<button>登录</button></form></body></html>')
    _patch_get(monkeypatch, html, url="https://example.com/login")
    out = web.open_page(".", {"url": "https://example.com/login"})
    assert "需要登录或要填表" in out and "不会替你登录" in out


def test_open_page_rejects_non_readonly_action():
    with pytest.raises(ToolError, match="只支持只读"):
        web.open_page(".", {"url": "https://example.com/", "action": "submit"})


def test_open_page_ssrf_still_blocked():
    for url in ("http://127.0.0.1/admin", "http://10.0.0.1/", "file:///etc/passwd"):
        with pytest.raises(ToolError):
            web.open_page(".", {"url": url})


def test_open_page_403_human_note(monkeypatch):
    _patch_get(monkeypatch, "forbidden", status=403, ctype="text/plain")
    out = web.open_page(".", {"url": "https://example.com/page"})
    assert "HTTP 403" in out and "要登录" in out and "不会替你登录" in out


def test_open_page_max_links(monkeypatch):
    links = "".join(f'<a href="/p{i}">页{i}</a>' for i in range(10))
    _patch_get(monkeypatch, f"<html><body>{links}</body></html>")
    out = web.open_page(".", {"url": "https://example.com/page", "max_links": 3})
    assert "页面链接(3 条" in out and "/p2" in out and "/p3" not in out


def test_open_page_registered_in_registry():
    from learning_harness.tools.registry import ToolRegistry
    names = ToolRegistry(".").names()
    assert "web.open_page" in names and "web.fetch" in names and "web.search" in names
    spec = next(s for s in ToolRegistry(".").specs() if s["name"] == "web.open_page")
    assert spec["side_effects"] is False and "只读" in spec["description"]


def test_ssrf_numeric_ip_encodings_blocked(monkeypatch):
    # 2026-12-30 安全审计: 数字编码回环曾在有代理时全部放行
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:8080")
    for url in ("http://2130706433/", "http://0x7f000001/",
                "http://0177.0.0.1/", "http://127.1/", "http://0177.1/",
                "http://2852039166/", "http://3232235521/"):  # 169.254.x / 192.168.0.1
        with pytest.raises(ToolError):
            web._assert_public_url(url)
    web._assert_public_url("http://134744072/")  # 8.8.8.8 数字形态公网放行


def test_read_capped_bounds_body():
    # 大页面/压缩炸弹: 流式读超上限即停, 不全量载入
    class FakeResp:
        encoding = "utf-8"
        def iter_bytes(self, n):
            for _ in range(100):
                yield b"x" * 65536
    text = web._read_capped(FakeResp())
    assert len(text) == web.BODY_MAX_BYTES and isinstance(text, bytes)
