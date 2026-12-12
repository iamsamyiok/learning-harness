# -*- coding: utf-8 -*-
"""web — 网络工具面(2026-12-13, v0.3.0): web.fetch(SSRF 硬闸) + web.search(免费链降级)。

安全架构(与 shell.run 同一哲学):
- web.fetch 只允许 http/https; **SSRF 硬闸**: 目标主机的所有解析 IP 必须是公网
  (拒绝回环/内网/链路本地/保留/组播) — 防抓取 127.0.0.1/169.254.169.254/内网管理页;
  重定向**逐跳重新校验**(最多 5 跳, 手动跟随); 已知限制: 校验后 httpx 再解析存在
  TOCTOU 窗口(DNS rebinding 的彻底防御=IP 钉扎, 留待后续版本)
- web.search 只读 GET/POST 搜索 API; key 只在工具内部使用, 永不进入模型可见输出
- 输出截断; 只读不改工作区; approval=never(免审批)但全量入事件时间线
"""
from __future__ import annotations

import html as _html
import io
import os
import re
import socket
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx

from .workspace import ToolError, tool

UA = "learning-harness/0.3 (+https://github.com/iamsamyiok/learning-harness)"
MAX_REDIRECTS = 5
FETCH_DEFAULT_CHARS = 6000
FETCH_MAX_CHARS = 20000
SEARCH_MAX = 10

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def _assert_public_url(url: str) -> None:
    """SSRF 硬闸: scheme 白名单 + 主机全部解析 IP 必须公网。"""
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        raise ToolError(f"只允许 http/https, 收到: {p.scheme or '(空)'}")
    host = (p.hostname or "").lower()
    if not host:
        raise ToolError("URL 缺少主机名")
    if host == "localhost" or host.endswith(".localhost") or host == "::1":
        raise ToolError(f"拒绝访问回环地址: {host}")
    import ipaddress
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise ToolError(f"主机名解析失败: {host} ({e})")
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise ToolError(f"拒绝访问非公网地址: {host} → {ip}(SSRF 防护)")


def _extract(html: str) -> tuple[str, str]:
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
    title = _html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).strip() if m else ""
    t = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", html)
    body = re.sub(r"(?is)<(br|/p|/div|/li|/h[1-6]|/tr|/table)[^>]*>", "\n", t)
    body = re.sub(r"(?s)<[^>]+>", " ", body)
    body = _html.unescape(body)
    body = re.sub(r"[ \t\r\f]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n\n", body)
    return title, body.strip()


def _strip_tags(s: str) -> str:
    return _html.unescape(re.sub(r"(?s)<[^>]+>", "", s)).strip()


@tool("web.fetch",
      "抓取一个公网页面并返回正文文本(HTML 已提取, 截断到 max_chars)。只允许 http/https 公网地址;"
      "重定向逐跳校验; 每次访问入审计时间线。",
      args={"url": ("str", True), "max_chars": ("int", False)},
      risk="medium", side_effects=False, approval="never", idempotent=True)
def fetch(workspace_root: str, args: dict) -> str:
    url = str(args["url"]).strip()
    _assert_public_url(url)
    max_chars = max(200, min(int(args.get("max_chars", FETCH_DEFAULT_CHARS)), FETCH_MAX_CHARS))
    headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5"}
    current = url
    with httpx.Client(follow_redirects=False, timeout=30, headers=headers) as client:
        for hop in range(MAX_REDIRECTS + 1):
            resp = client.get(current)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    return f"[web.fetch] HTTP {resp.status_code} 重定向但无 Location 头: {current}"
                current = urljoin(current, loc)
                _assert_public_url(current)          # 每一跳重新过 SSRF 闸
                continue
            break
        else:
            return f"[web.fetch] 重定向超过 {MAX_REDIRECTS} 跳, 已停止"
        if resp.status_code != 200:
            return (f"[web.fetch] HTTP {resp.status_code} · {current}\n"
                    + (resp.text[:800] if resp.text else "(无响应体)"))
        ctype = resp.headers.get("content-type", "")
        final_url = str(resp.url)
        if "html" in ctype or "<html" in resp.text[:600].lower():
            title, body = _extract(resp.text)
        else:
            title, body = "", resp.text
        parts = [f"[web.fetch] HTTP {resp.status_code} · {final_url}"]
        if title:
            parts.append(f"标题: {title[:200]}")
        parts.append(_clip(body, max_chars))
        return "\n".join(parts)


def _clip(text: str, limit: int) -> str:
    if len(text) > limit:
        return text[:limit] + f"\n[…已截断, 共 {len(text)} 字符…]"
    return text or "(空)"


# ── 搜索: provider 降级链 tavily(有 key 时) → duckduckgo(零 key) ──

def _search_tavily(query: str, n: int) -> list[dict]:
    key = os.environ.get("TAVILY_API_KEY", "")
    if not key:
        raise ToolError("TAVILY_API_KEY 未设置")
    with httpx.Client(timeout=30) as client:
        resp = client.post("https://api.tavily.com/search",
                           json={"api_key": key, "query": query, "max_results": n},
                           headers={"User-Agent": UA})
    resp.raise_for_status()
    out = []
    for r in resp.json().get("results", [])[:n]:
        out.append({"title": r.get("title", ""), "url": r.get("url", ""),
                    "snippet": (r.get("content") or "")[:300]})
    return out


def _search_exa(query: str, n: int) -> list[dict]:
    key = os.environ.get("EXA_API_KEY", "")
    if not key:
        raise ToolError("EXA_API_KEY 未设置")
    with httpx.Client(timeout=30) as client:
        resp = client.post("https://api.exa.ai/search",
                           json={"query": query, "numResults": n},
                           headers={"x-api-key": key, "User-Agent": UA})
    resp.raise_for_status()
    out = []
    for r in resp.json().get("results", [])[:n]:
        out.append({"title": r.get("title", ""), "url": r.get("url", ""),
                    "snippet": (r.get("text") or "")[:300]})
    return out


def _search_ddg(query: str, n: int) -> list[dict]:
    with httpx.Client(timeout=30, headers={"User-Agent": UA},
                      follow_redirects=True) as client:
        resp = client.post("https://html.duckduckgo.com/html/", data={"q": query})
    resp.raise_for_status()
    html_text = resp.text
    links = [(m.group(1), _strip_tags(m.group(2)))
             for m in re.finditer(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                                  html_text, re.I | re.S)]
    snippets = [_strip_tags(m.group(1))
                for m in re.finditer(r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
                                     html_text, re.I | re.S)]
    out = []
    for i, (href, title) in enumerate(links[:n]):
        uddg = re.search(r"uddg=([^&]+)", href)
        url = unquote(uddg.group(1)) if uddg else (href if href.startswith("http") else
                                                  urljoin("https://duckduckgo.com", href))
        out.append({"title": title, "url": url,
                    "snippet": snippets[i][:300] if i < len(snippets) else ""})
    return out


def _search_chain(query: str, n: int) -> tuple[str, list[dict]]:
    errors = []
    for provider in ("tavily", "exa"):                 # 有 key 的免费档先试
        if os.environ.get(provider.upper() + "_API_KEY"):
            try:
                results = ({"tavily": _search_tavily, "exa": _search_exa}[provider])(query, n)
                return provider, results
            except Exception as e:
                errors.append(f"{provider}: {str(e)[:80]}")
    try:                                               # 零 key 兜底(部分网络会被反爬)
        return "duckduckgo", _search_ddg(query, n)
    except Exception as e:
        errors.append(f"duckduckgo: {str(e)[:80]}")
    raise ToolError("所有搜索渠道失败 — " + "; ".join(errors))


@tool("web.search",
      "网络搜索, 返回标题/URL/摘要列表。免费链自动降级(tavily 有 key 时优先 → duckduckgo 零 key 兜底); "
      "搜索 key 只在工具内部使用, 不会出现在结果或日志里。",
      args={"query": ("str", True), "max_results": ("int", False)},
      risk="medium", side_effects=False, approval="never", idempotent=True)
def search(workspace_root: str, args: dict) -> str:
    query = str(args["query"]).strip()
    n = max(1, min(int(args.get("max_results", 6)), SEARCH_MAX))
    provider, results = _search_chain(query, n)
    if not results:
        return f"[web.search] provider={provider} · 0 结果"
    out = [f"[web.search] provider={provider} · {len(results)} 结果"]
    for i, r in enumerate(results, 1):
        out.append(f"{i}. {r['title'][:120]}")
        out.append(f"   {r['url']}")
        if r["snippet"]:
            out.append(f"   {r['snippet']}")
    return "\n".join(out)
