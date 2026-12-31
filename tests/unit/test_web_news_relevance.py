# -*- coding: utf-8 -*-
"""中文新闻搜索相关性回归(2026-12-22 实测: 「AI 新闻 2026年12月22日」前五
全是官网首页、「人工智能 最新消息」返回无关页, 英文带日期查询立刻准)。

覆盖: 新闻识别/英文补查生成 / 补查合并去重 / 官网首页与词典页降权 /
非新闻不补查不重排 / Google News RSS 条目并入 / 慢源不突破总预算。
零网络零 key(mock 渠道)。
"""
import time
from datetime import date

import pytest

from learning_harness.tools import web


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for env in ("KEENABLE_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    web._SEARCH_CACHE.clear()
    # 兜底渠道快速失败, 不让 mock 场景漏到真网络
    monkeypatch.setattr(web, "_search_keenable_public",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("off")))
    monkeypatch.setattr(web, "_search_exa_mcp",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("off")))
    monkeypatch.setattr(web, "_search_ddg",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("off")))


def _r(title, url, snippet=""):
    return {"title": title, "url": url, "snippet": snippet}


def test_english_news_query_mapping_and_date():
    assert web._english_news_query("AI 新闻 2026年12月22日") == \
        "AI latest news December 22, 2026"
    assert web._english_news_query("人工智能 最新消息", date(2026, 12, 22)) == \
        "artificial intelligence latest news December 22, 2026"
    assert web._english_news_query("OpenAI 大模型 新闻", date(2026, 12, 22)) == \
        "OpenAI large language models latest news December 22, 2026"
    # 英文查询/无核心词不补查
    assert web._english_news_query("AI latest news") == ""
    assert web._english_news_query("最新消息") == ""


def test_news_query_detection():
    assert web._is_news_query("AI 新闻 2026年12月22日")
    assert web._is_news_query("人工智能 最新消息")
    assert web._is_news_query("今天有什么头条")
    assert not web._is_news_query("Python 字典怎么用")
    assert not web._is_news_query("Python 最新版本下载")   # 带最新但不是找新闻
    assert not web._is_news_query("OpenAI 官网")


def test_news_supplement_merge_dedup_and_rank(monkeypatch):
    seen_queries = []

    def fake_bing(query, n, timeout_s=8):
        seen_queries.append(query)
        if "latest news" in query:
            return [_r("AI breakthrough announced today",
                       "https://www.reuters.com/technology/ai-2026-12-22/",
                       "December 22, 2026 - A major AI announcement"),
                    _r("重复条目", "https://news.example.com/a")]
        return [_r("OpenAI | Research & Deployment", "https://openai.com/",
                   "We believe our research will lead to AGI"),
                _r("重复条目", "https://news.example.com/a/")]

    def fake_rss(query, n, timeout_s, lang="zh"):
        return [{**_r(f"RSS 新闻 {lang}", f"https://rss.example.com/{lang}",
                      "Mon, 22 Dec 2026 08:00:00 GMT"), "_rss": True}]

    monkeypatch.setattr(web, "_search_bing", fake_bing)
    monkeypatch.setattr(web, "_search_google_news_rss", fake_rss)
    monkeypatch.setattr(web, "_search_bing_news_rss",
                        lambda q, n, timeout_s: [
                            {**_r("Bing RSS 新闻", "https://bingrss.example.com/x",
                                  "Mon, 22 Dec 2026 09:00:00 GMT"), "_rss": True}])
    provider, results = web._search_chain("AI 新闻 2026年12月22日", 5)
    assert any("latest news December 22, 2026" in q for q in seen_queries)
    urls = [r["url"] for r in results]
    assert urls.count("https://news.example.com/a") + \
        urls.count("https://news.example.com/a/") == 1        # 去重
    assert "reuters.com" in urls[0]                            # 新闻条目居首
    assert "https://openai.com/" not in urls[:3]               # 官网首页不进前三
    assert any("rss.example.com" in u for u in urls)           # RSS 并入
    assert "google_news_rss" in provider and "_rss" not in str(results)


def test_rank_demotes_homepage_and_dictionary():
    results = [
        _r("人工智能 - 词典", "https://dict.example.com/人工智能"),
        _r("某公司官网", "https://example.com/"),
        _r("Artificial intelligence | Britannica",
           "https://www.britannica.com/technology/artificial-intelligence"),
        _r("人工智能今日发布新模型", "https://www.36kr.com/p/123",
           "2小时前 · 人工智能新模型发布"),
    ]
    ranked = web._rank_news_results("人工智能 最新消息", results)
    assert ranked[0]["url"] == "https://www.36kr.com/p/123"
    demoted = {"https://dict.example.com/人工智能", "https://example.com/",
               "https://www.britannica.com/technology/artificial-intelligence"}
    assert {r["url"] for r in ranked[1:]} == demoted   # 词典/官网/百科全垫底


def test_non_news_no_supplement_no_rerank(monkeypatch):
    calls = {"bing": 0, "rss": 0}

    def fake_bing(query, n, timeout_s=8):
        calls["bing"] += 1
        return [_r("Python 官网", "https://www.python.org/"),
                _r("Python 字典教程", "https://docs.example.com/dict")]

    def fake_rss(query, n, timeout_s, lang="zh"):
        calls["rss"] += 1
        return []

    monkeypatch.setattr(web, "_search_bing", fake_bing)
    monkeypatch.setattr(web, "_search_google_news_rss", fake_rss)
    monkeypatch.setattr(web, "_search_bing_news_rss",
                        lambda q, n, timeout_s: calls.__setitem__(
                            "rss", calls["rss"] + 1) or [])
    provider, results = web._search_chain("Python 字典怎么用", 5)
    assert calls == {"bing": 1, "rss": 0}
    assert provider == "bing"
    assert results[0]["url"] == "https://www.python.org/"      # 原序不变


def test_google_news_rss_parsing(monkeypatch):
    import httpx
    rss = ("<?xml version=\"1.0\"?><rss><channel>"
           "<item><title>AI 新闻标题 - 某新闻社</title>"
           "<link>https://news.google.com/rss/articles/abc</link>"
           "<pubDate>Mon, 22 Dec 2026 08:00:00 GMT</pubDate>"
           "<description>摘要</description></item>"
           "</channel></rss>")
    seen = {}

    class _Resp:
        text = rss
        status_code = 200

        def raise_for_status(self):
            pass

    def fake_get(self, url, **kw):
        seen["url"] = url
        seen["params"] = kw.get("params")
        return _Resp()

    monkeypatch.setattr(web._CappedClient, "get", fake_get)
    out = web._search_google_news_rss("AI 新闻", 5, 3.0, "zh")
    assert "news.google.com/rss/search" in seen["url"]
    assert seen["params"]["hl"] == "zh-CN"
    assert out[0]["title"].startswith("AI 新闻标题")
    assert "22 Dec 2026" in out[0]["snippet"] and out[0]["_rss"] is True


def test_slow_source_does_not_break_budget(monkeypatch):
    """一路渠道卡死(无视超时)时, 总预算到点就放弃它, 用已回来的一路作答。"""
    monkeypatch.setattr(web, "SEARCH_BUDGET_S", 1.0)

    def slow_bing(query, n, timeout_s=8):
        time.sleep(3)
        return [_r("慢结果", "https://slow.example.com/1")]

    def fast_rss(query, n, timeout_s, lang="zh"):
        return [{**_r("RSS 快讯", f"https://rss.example.com/{lang}"),
                 "_rss": True}]

    monkeypatch.setattr(web, "_search_bing", slow_bing)
    monkeypatch.setattr(web, "_search_google_news_rss", fast_rss)
    monkeypatch.setattr(web, "_search_bing_news_rss",
                        lambda q, n, timeout_s: (_ for _ in ()).throw(IOError("down")))
    started = time.monotonic()
    _provider, results = web._search_chain("AI 新闻", 5)
    assert time.monotonic() - started < 2.5
    assert any("rss.example.com" in r["url"] for r in results)


def test_news_all_sources_fail_human_error(monkeypatch):
    monkeypatch.setattr(web, "_search_bing",
                        lambda q, n, t=8: (_ for _ in ()).throw(IOError("down")))
    monkeypatch.setattr(web, "_search_google_news_rss",
                        lambda q, n, t, lang="zh": (_ for _ in ()).throw(
                            IOError("rss down")))
    monkeypatch.setattr(web, "_search_bing_news_rss",
                        lambda q, n, timeout_s: (_ for _ in ()).throw(
                            IOError("bing rss down")))
    with pytest.raises(Exception) as exc:
        web._search_chain("AI 新闻", 5)
    assert "没查到" in str(exc.value) and "不要凭记忆编造" in str(exc.value)


def test_english_news_query_detection():
    # 2026-12-29 实测: 模型把中文新闻任务翻成英文搜, 旧 hint 全未命中,
    # 补查/RSS/重排没触发, 结果全是官网首页
    assert web._is_news_query("AI news December 2026 breakthroughs")
    assert web._is_news_query(
        "AI news December 2026 OR latest artificial intelligence news")
    assert web._is_news_query("latest AI developments")
    assert not web._is_news_query("how to use Python dict")
    assert not web._is_news_query("newsletter signup page design")


def test_bing_news_rss_backs_up_when_google_rss_down(monkeypatch):
    # 2026-12-29 实测 Google News RSS 超时/503 全挂, 结果退回官网首页;
    # Bing News RSS 并行并入互为备份
    monkeypatch.setattr(web, "_search_bing", lambda q, n, timeout_s=8: [
        _r("OpenAI | Research & Deployment", "https://openai.com/")])
    def down(q, n, timeout_s, lang="zh"):
        raise web.ToolError("Google News RSS 不可达")
    monkeypatch.setattr(web, "_search_google_news_rss", down)
    monkeypatch.setattr(web, "_search_bing_news_rss", lambda q, n, timeout_s: [
        {**_r("AI chip launch reported", "https://www.reuters.com/tech/ai-chip/",
              "2 hours ago · AI chip launch"), "_rss": True}])
    provider, results = web._search_chain("AI news December 2026", 5)
    assert "bing_news_rss" in provider
    assert results[0]["url"] == "https://www.reuters.com/tech/ai-chip/"
    assert results[-1]["url"] == "https://openai.com/"
