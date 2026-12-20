# -*- coding: utf-8 -*-
"""web — 网络工具面: web.fetch / web.open_page(只读打开页面) + web.search(免费链降级)。

安全架构(与 shell.run 同一哲学):
- web.fetch / web.open_page 只允许 http/https; **SSRF 硬闸**: 目标主机的所有解析 IP
  必须是公网(拒绝回环/内网/链路本地/保留/组播) — 防抓取 127.0.0.1/169.254.169.254/
  内网管理页; 重定向**逐跳重新校验**(最多 5 跳, 手动跟随); 已知限制: 校验后 httpx
  再解析存在 TOCTOU 窗口(DNS rebinding 的彻底防御=IP 钉扎, 留待后续版本)
- 只读优先: 三个工具都不点击、不填表、不登录、不提交任何东西; 页面需要登录或
  有表单时只用人话说明, 不尝试绕过。web.open_page 额外返回标题/正文摘要/链接列表
  (链接只列出不自动打开, 内网字面地址会标注)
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
OPEN_DEFAULT_LINKS = 30
OPEN_MAX_LINKS = 100
SUMMARY_MAX_CHARS = 500

# 只读边界的人话说明: 模型和用户都看得懂, 不用猜工具会不会去登录/提交
READ_ONLY_NOTE = "只读打开: 我只看了这个页面, 不会点击、填表、登录或提交任何东西。"
LOGIN_NOTE = ("这个页面看起来需要登录或要填表。我不会替你登录或填写——"
              "需要里面的内容时, 请你自己在浏览器里打开登录后, 把内容发给我。")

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


def _get_public(url: str) -> dict:
    """只读 GET 一个公网 URL, 重定向逐跳过 SSRF 闸。fetch/open_page 共用。

    返回 {status, url(最终地址), content_type, text}; 重定向异常时 status 为
    重定向码且带 error="no_location"|"too_many_redirects", 由调用方人话呈现。
    SSRF 违规直接抛 ToolError(不静默降级)。"""
    _assert_public_url(url)
    headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5"}
    current = url
    with httpx.Client(follow_redirects=False, timeout=30, headers=headers) as client:
        for hop in range(MAX_REDIRECTS + 1):
            resp = client.get(current)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    return {"status": resp.status_code, "url": current, "content_type": "",
                            "text": "", "error": "no_location"}
                current = urljoin(current, loc)
                _assert_public_url(current)          # 每一跳重新过 SSRF 闸
                continue
            return {"status": resp.status_code, "url": str(resp.url),
                    "content_type": resp.headers.get("content-type", ""),
                    "text": resp.text, "error": ""}
        return {"status": resp.status_code, "url": current, "content_type": "",
                "text": "", "error": "too_many_redirects"}


def _is_html(page: dict) -> bool:
    return "html" in page["content_type"] or "<html" in page["text"][:600].lower()


@tool("web.fetch",
      "只读抓取一个公网页面并返回正文文本(HTML 已提取, 截断到 max_chars)。只允许 http/https "
      "公网地址; 重定向逐跳校验; 不点击、不填表、不登录; 每次访问入审计时间线。"
      "想同时看标题/摘要/页面链接时用 web.open_page。",
      args={"url": ("str", True), "max_chars": ("int", False)},
      risk="medium", side_effects=False, approval="never", idempotent=True)
def fetch(workspace_root: str, args: dict) -> str:
    url = str(args["url"]).strip()
    max_chars = max(200, min(int(args.get("max_chars", FETCH_DEFAULT_CHARS)), FETCH_MAX_CHARS))
    page = _get_public(url)
    if page["error"] == "no_location":
        return f"[web.fetch] HTTP {page['status']} 重定向但无 Location 头: {page['url']}"
    if page["error"] == "too_many_redirects":
        return f"[web.fetch] 重定向超过 {MAX_REDIRECTS} 跳, 已停止"
    if page["status"] != 200:
        return (f"[web.fetch] HTTP {page['status']} · {page['url']}\n"
                + (page["text"][:800] if page["text"] else "(无响应体)"))
    if _is_html(page):
        title, body = _extract(page["text"])
    else:
        title, body = "", page["text"]
    parts = [f"[web.fetch] HTTP {page['status']} · {page['url']}"]
    if title:
        parts.append(f"标题: {title[:200]}")
    parts.append(_clip(body, max_chars))
    return "\n".join(parts)


def _meta_description(html: str) -> str:
    for m in re.finditer(r"(?is)<meta\b[^>]*>", html):
        tag = m.group(0)
        if not re.search(r"""(?i)\bname\s*=\s*["']description["']""", tag):
            continue
        c = re.search(r"""(?is)\bcontent\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag)
        if c:
            return _html.unescape(c.group(1) or c.group(2) or "").strip()
    return ""


def _summarize(body: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    """正文摘要: 取开头有内容的段落拼到 limit 内(不做模型摘要, 确定性可测)。"""
    picked: list[str] = []
    total = 0
    for line in body.splitlines():
        line = line.strip()
        if len(line) < 2:
            continue
        if total + len(line) > limit and picked:
            break
        picked.append(line)
        total += len(line) + 1
        if total >= limit:
            break
    text = " ".join(picked)
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _obviously_private_host(url: str) -> bool:
    """不做 DNS 的字面判断: 链接指向 localhost/内网 IP 时标注(链接只列不打开)。"""
    host = (urlparse(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    import ipaddress
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _extract_links(html: str, base_url: str, max_links: int) -> tuple[list[dict], int]:
    """提取页面链接: 只保留 http/https, 去重保序; 返回 (链接列表, 省略的非网页链接数)。"""
    links: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    pattern = re.compile(
        r"""(?is)<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>(.*?)</a>""")
    for m in pattern.finditer(html):
        href = _html.unescape(m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not href or href.startswith("#"):
            continue
        absolute = urljoin(base_url, href)
        if urlparse(absolute).scheme not in ("http", "https"):
            skipped += 1                       # mailto:/tel:/javascript: 等不列
            continue
        key = absolute.split("#", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        text = re.sub(r"\s+", " ", _strip_tags(m.group(4))).strip()
        links.append({"text": text[:80], "url": absolute,
                      "private": _obviously_private_host(absolute)})
        if len(links) >= max_links:
            break
    return links, skipped


def _needs_login_or_form(html: str, final_url: str, title: str) -> bool:
    if re.search(r"(?is)<form\b", html) or re.search(
            r"""(?is)<input\b[^>]*\btype\s*=\s*["']?password""", html):
        return True
    path = urlparse(final_url).path.lower()
    if any(seg in path for seg in ("/login", "/signin", "/sign-in", "/auth")):
        return True
    return bool(re.search(r"登录|登陆|sign\s*in|log\s*in", title, re.I))


@tool("web.open_page",
      "只读打开一个公网页面: 返回标题、正文摘要、正文(截断到 max_chars)和页面链接列表"
      "(最多 max_links 条, 只列出不自动打开)。只允许 http/https 公网地址, 重定向逐跳校验;"
      "不会点击、填表、登录或提交——页面需要登录时只会说明, 不会尝试绕过。",
      args={"url": ("str", True), "max_chars": ("int", False),
            "max_links": ("int", False)},
      risk="medium", side_effects=False, approval="never", idempotent=True)
def open_page(workspace_root: str, args: dict) -> str:
    action = str(args.get("action", "") or "").strip().lower()
    if action and action not in ("open", "read"):
        raise ToolError("web.open_page 只支持只读打开页面, 不支持点击、填表、登录或提交。"
                        "需要登录/填表的内容, 请你自己在浏览器里操作后把内容发给我。")
    url = str(args["url"]).strip()
    max_chars = max(200, min(int(args.get("max_chars", FETCH_DEFAULT_CHARS)), FETCH_MAX_CHARS))
    max_links = max(0, min(int(args.get("max_links", OPEN_DEFAULT_LINKS)), OPEN_MAX_LINKS))
    page = _get_public(url)
    if page["error"] == "no_location":
        return (f"[web.open_page] 页面没打开: 网站让你跳转(HTTP {page['status']})"
                f"却没说跳到哪。地址: {page['url']}\n{READ_ONLY_NOTE}")
    if page["error"] == "too_many_redirects":
        return (f"[web.open_page] 页面没打开: 网站跳转太多次(超过 {MAX_REDIRECTS} 跳), "
                f"已停止, 免得绕圈。\n{READ_ONLY_NOTE}")
    if page["status"] != 200:
        hint = ("网站拒绝了这次访问, 多半是要登录或不让自动访问。"
                if page["status"] in (401, 403) else "页面没打开成功。")
        note = LOGIN_NOTE if page["status"] in (401, 403) else READ_ONLY_NOTE
        return (f"[web.open_page] HTTP {page['status']} · {page['url']}\n{hint}\n"
                + (page["text"][:800] if page["text"] else "(无响应体)")
                + f"\n{note}")
    if _is_html(page):
        title, body = _extract(page["text"])
        summary = _meta_description(page["text"])[:SUMMARY_MAX_CHARS] or _summarize(body)
        links, skipped = _extract_links(page["text"], page["url"], max_links)
        needs_login = _needs_login_or_form(page["text"], page["url"], title)
    else:
        title, body = "", page["text"]
        summary, links, skipped, needs_login = _summarize(body), [], 0, False
    parts = [f"[web.open_page] HTTP {page['status']} · {page['url']}"]
    if title:
        parts.append(f"标题: {title[:200]}")
    if summary:
        parts.append(f"正文摘要: {summary}")
    parts.append("正文:\n" + _clip(body, max_chars))
    if links:
        parts.append(f"页面链接({len(links)} 条, 只列出、没有自动打开):")
        for i, link in enumerate(links, 1):
            label = link["text"] or "(无文字)"
            suffix = "  ← 内网地址, 不会打开" if link["private"] else ""
            parts.append(f"{i}. {label} — {link['url']}{suffix}")
    else:
        parts.append("页面链接: 无")
    if skipped:
        parts.append(f"(另有 {skipped} 条非网页链接如邮箱/电话, 已省略)")
    parts.append(LOGIN_NOTE if needs_login else READ_ONLY_NOTE)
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
      "只读网络搜索, 返回标题/URL/摘要列表(不自动打开结果页, 打开用 web.open_page)。"
      "免费链自动降级(tavily 有 key 时优先 → duckduckgo 零 key 兜底); "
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
