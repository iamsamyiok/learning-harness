# -*- coding: utf-8 -*-
"""0.18.3: 无 Key 联网搜索(Bing/Jina 借 Agent Reach 思想)、真实时间注入、
过程折叠一行、生成网页自动打开预览。"""
import base64
import datetime
import pathlib

import httpx
import pytest

from learning_harness.core.activity import ActivityCenter
from learning_harness.harness.orchestrator import current_time_line
from learning_harness.tools import web
from learning_harness.tools.workspace import ToolError

@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    import socket
    import types
    fake = types.SimpleNamespace(
        getaddrinfo=lambda h, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))],
        gaierror=socket.gaierror, AF_INET=socket.AF_INET,
        SOCK_STREAM=socket.SOCK_STREAM)
    monkeypatch.setattr(web, "socket", fake)

    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    monkeypatch.setattr(web, "_search_keenable_public",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("off")))
    web._SEARCH_CACHE.clear()


UI = (pathlib.Path(__file__).resolve().parents[2]
      / "src/learning_harness/ui/static/index.html").read_text(encoding="utf-8")


def _bing_html(url="https://example.com/news"):
    u = "a1" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return (f'<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?!&amp;u={u}'
            f'&amp;ntb=1">最新消息标题</a></h2><p>摘要内容在这里</p></li>')


def test_bing_search_no_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("EXA_API_KEY", raising=False)

    class R:
        status_code = 200
        text = _bing_html()

        def raise_for_status(self):
            pass

    monkeypatch.setattr(web._CappedClient, "get", lambda self, url, **kw: R())
    out = web.search(".", {"query": "最新消息"})
    assert "provider=bing" in out and "最新消息标题" in out
    assert "来源: https://example.com/news" in out      # ck/a 解码真实来源
    assert "标注来源" in out


def test_search_all_fail_human_not_fabricate(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(web._CappedClient, "get",
                        lambda self, url, **kw: (_ for _ in ()).throw(IOError("down")))
    monkeypatch.setattr(httpx.Client, "post",
                        lambda self, url, **kw: (_ for _ in ()).throw(IOError("down")))
    with pytest.raises(ToolError, match="不要凭记忆编造"):
        web.search(".", {"query": "x"})


def test_open_page_jina_fallback_on_403(monkeypatch):
    class R:
        def __init__(self, status, text):
            self.status_code, self.text = status, text
            self.headers = {"content-type": "text/plain"}
            self.url = "https://example.com/page"

    def fake_get(self, url, **kw):
        if "r.jina.ai" in url:
            return R(200, "Title: 真标题\n\n" + "正文内容。" * 30)
        return R(403, "forbidden")

    monkeypatch.setattr(web._CappedClient, "get", fake_get)
    out = web.open_page(".", {"url": "https://example.com/page"})
    assert "已打开" in out and "Jina Reader" in out and "真标题" in out


def test_proxy_env_no_proxy_bracket_does_not_crash(monkeypatch):
    # NO_PROXY 含 [::1] 时 httpx trust_env 解析崩溃的回归
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    client = web._http_client(timeout=5)
    client.close()


def test_current_time_line_real():
    moment = datetime.datetime(2026, 12, 21, 20, 5, 48,
                               tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    line = current_time_line(moment)
    assert "2026-12-21 20:05:48" in line and "星期一" in line
    assert "Today is 2026-12-21" in line


def test_system_prompt_has_fresh_time_and_web_rule():
    from learning_harness.core.config import HarnessConfig
    from learning_harness.harness.orchestrator import Orchestrator
    from learning_harness.harness.policy_engine import PolicyEngine
    from learning_harness.tools.registry import ToolRegistry

    orch = Orchestrator(HarnessConfig(), provider=None,
                        registry=ToolRegistry("."), policy=PolicyEngine("."))
    prompt = orch.system_prompt()
    today = datetime.date.today().isoformat()
    assert f"Today is {today}" in prompt               # 不是历史/训练日期
    assert "web.search" in prompt and "cannot browse" in prompt
    assert "AUTOMATICALLY opens the preview" in prompt


def test_activity_clock_and_server_time():
    ac = ActivityCenter()
    ev = ac.publish("tool", "正在写文件")
    assert len(ev["clock"]) == 8 and ev["clock"][2] == ":"
    snap = ac.snapshot()
    assert snap["server_clock"] and snap["server_time"]


def test_ui_fold_one_line_and_auto_preview_and_clock():
    assert "steps-fold" in UI and "点开看全部" in UI   # 默认折叠一行
    assert "step-time" in UI                            # 每步执行时刻
    assert "clockBar" in UI                             # 当前时间实时显示
    assert "autoOpenPreview(data)" in UI                # 生成网页自动打开
    assert "已自动打开预览" in UI
