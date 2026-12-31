# -*- coding: utf-8 -*-
"""web — 网络工具面: web.fetch / web.open_page(只读打开页面) + web.search(无 Key 联网搜索)。

联网方案(借 Agent Reach 思想, 不借代码/不装其脚手架): 渠道可插拔、失败换源。
搜索: 有 Key 时 Keenable(每月约 10 万次免费, realtime 实测 <1 秒) → Tavily →
Exa → Brave → Jina Search(设置页填 Key 即用, 都有免费额度); 无 Key 走
Keenable 免 Key 公共端点(4 秒封顶, 不可达快速换) → Bing(国内可达) →
Exa 免 Key MCP → DuckDuckGo。
新闻类中文查询相关性修正(2026-12-22 实测: 「AI 新闻」前五全是官网首页、
「人工智能 最新消息」返回无关页, 英文带日期查询立刻准): 新闻/最新/今天类
中文查询自动并行补一条带日期的英文查询并合并去重, Google News RSS(中/英)
作来源之一并入, 排序对官网首页/词典/导航页降权、对带日期的新闻条目加权;
全部仍在同一 15 秒预算内并行跑, 慢源快速放弃。非新闻查询不补查不重排。
读页直连失败/超时/403/JS 空壳时降级 Jina Reader(r.jina.ai, 无 key 可用,
填 JINA_API_KEY 额度更高)。可靠性纪律(2026-12-21 实测教训: 单页超时
120 秒拖垮整任务): 搜索与读页各有 15 秒总预算, 单渠道短超时快速失败换
下一个, 绝不单工具拖死任务; 全部失败人话说明, 不编造结果。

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

import base64
import html as _html
import io
import os
import re
import socket
import ssl
import threading
import time
from datetime import date
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx

from .workspace import ToolError, tool

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 learning-harness/0.18")
MAX_REDIRECTS = 5
FETCH_DEFAULT_CHARS = 6000
FETCH_MAX_CHARS = 20000
SEARCH_MAX = 10
OPEN_DEFAULT_LINKS = 30
OPEN_MAX_LINKS = 100
SUMMARY_MAX_CHARS = 500
# 联网总预算: 单次搜索/读页最多 15 秒, 渠道之间分这块预算, 快速失败换源
SEARCH_BUDGET_S = 15.0
OPEN_BUDGET_S = 15.0
CHANNEL_TIMEOUT_S = 8.0     # 单渠道上限(有 Key 的 API 通常 1-3 秒)
SEARCH_CACHE_TTL_S = 600.0  # 同一查询 10 分钟内不重复联网
BODY_MAX_BYTES = 2_000_000  # 页面正文字节上限: 全量载入时大页面/压缩炸弹可 OOM


def _read_capped(resp) -> bytes:
    """流式读响应体, 超上限截断丢弃剩余(正文最终只返回 ≤20k 字符)。"""
    chunks, total = [], 0
    for chunk in resp.iter_bytes(65536):
        room = BODY_MAX_BYTES - total
        if room <= 0:
            break
        chunks.append(chunk[:room])
        total += len(chunk)
        if total > BODY_MAX_BYTES:
            break
    return b"".join(chunks)


class _CappedClient(httpx.Client):
    """get() 改流式有界读: 大页面/压缩炸弹不再全量载入内存。"""

    def get(self, url, **kw):  # type: ignore[override]
        with self.stream("GET", url, **kw) as resp:
            resp._content = _read_capped(resp)
            return resp


class _Deadline:
    """一块总时间预算: remaining() 给下一个渠道能用的秒数。"""

    def __init__(self, budget_s: float):
        self.end = time.monotonic() + budget_s
        self.budget_s = budget_s

    def remaining(self) -> float:
        return max(0.0, self.end - time.monotonic())

    def slice(self, cap: float = CHANNEL_TIMEOUT_S) -> float:
        return max(0.0, min(cap, self.remaining()))

    def expired(self) -> bool:
        return self.remaining() <= 0.3

# 只读边界的人话说明: 模型和用户都看得懂, 不用猜工具会不会去登录/提交
READ_ONLY_NOTE = "只读打开: 我只看了这个页面, 不会点击、填表、登录或提交任何东西。"
LOGIN_NOTE = ("这个页面看起来需要登录或要填表。我不会替你登录或填写——"
              "需要里面的内容时, 请你自己在浏览器里打开登录后, 把内容发给我。")

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def _http_client(timeout: float = 15, headers: dict | None = None,
                 follow_redirects: bool = False) -> httpx.Client:
    """构造 httpx 客户端: 代理只取 *_PROXY 显式传入。

    httpx 默认 trust_env 会解析 NO_PROXY, 其中 [::1] 这类写法会让它
    直接抛 Invalid port, 整个联网功能全挂(2026-12-21 实测)。这里只读
    代理地址本身, 不让它解析 NO_PROXY; 联网工具只访问公网, 不需要直连例外。
    """
    proxy = next((os.environ[k] for k in
                  ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy",
                   "HTTP_PROXY", "http_proxy") if os.environ.get(k)), None)
    # 用系统证书库: 企业/代理环境装的根证书 certifi 不认, 会误报证书错误
    t = max(0.5, float(timeout))
    kw = {"timeout": httpx.Timeout(connect=min(3.0, t), read=t,
                                   write=min(3.0, t), pool=min(3.0, t)),
          "follow_redirects": follow_redirects,
          "trust_env": False, "verify": ssl.create_default_context()}
    if headers:
        kw["headers"] = headers
    if proxy:
        kw["proxy"] = proxy
    return _CappedClient(**kw)


def _numeric_ipv4(host: str):
    """inet_aton 形态的数字 IPv4 归一化: 单整数(2130706433)/十六进制
    (0x7f000001)/八进制(0177.0.0.1)/短写(127.1) 都是回环的常见 SSRF
    编码绕过, ipaddress 不认、走代理时又跳过 DNS 校验(2026-12-30 审计
    实测全部放行)。返回 IPv4Address 或 None(非数字形态)。"""
    import ipaddress
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return None
    vals = []
    for part in parts:
        if not part:
            return None
        try:
            if part.lower().startswith("0x"):
                vals.append(int(part, 16))
            elif len(part) > 1 and part.startswith("0") and part.isdigit():
                vals.append(int(part, 8))
            elif part.isdigit():
                vals.append(int(part, 10))
            else:
                return None
        except ValueError:
            return None
    if any(v < 0 for v in vals):
        return None
    # inet_aton 语义: 前 n-1 段各占 1 字节, 最后一段占剩余字节
    if any(v > 255 for v in vals[:-1]):
        return None
    last_bits = 8 * (5 - len(vals))
    if vals[-1] >= (1 << last_bits):
        return None
    addr = vals[-1]
    for i, v in enumerate(vals[:-1]):
        addr |= v << (24 - 8 * i)
    return ipaddress.IPv4Address(addr)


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
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = _numeric_ipv4(host)  # 数字编码形态先归一化再判定
    if literal is not None:
        if (literal.is_private or literal.is_loopback or literal.is_link_local
                or literal.is_reserved or literal.is_multicast
                or literal.is_unspecified):
            raise ToolError(f"拒绝访问非公网地址: {host}(SSRF 防护)")
        return
    if any(os.environ.get(k) for k in
           ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
            "ALL_PROXY", "all_proxy")):
        return  # 走用户配置的代理时由代理解析域名; 本地 DNS 可能是假 IP, 校验无意义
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


def _get_public(url: str, deadline: _Deadline | None = None) -> dict:
    """只读 GET 一个公网 URL, 重定向逐跳过 SSRF 闸。fetch/open_page 共用。

    返回 {status, url(最终地址), content_type, text}; 重定向异常时 status 为
    重定向码且带 error="no_location"|"too_many_redirects", 由调用方人话呈现。
    SSRF 违规直接抛 ToolError(不静默降级)。"""
    _assert_public_url(url)
    headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5"}
    current = url
    deadline = deadline or _Deadline(OPEN_BUDGET_S)
    for hop in range(MAX_REDIRECTS + 1):
        if deadline.expired():
            raise ToolError(f"打开网页超时({deadline.budget_s:.0f} 秒预算用完), 已快速放弃这个来源")
        with _http_client(timeout=deadline.slice(), headers=headers) as client:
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


def _jina_read(url: str, deadline: _Deadline | None = None) -> str:
    """Jina Reader 降级读页(借 Agent Reach: r.jina.ai 无 key 转干净文本,
    填 JINA_API_KEY 后限额更高)。原 URL 先过 SSRF 闸; 失败抛 ToolError。"""
    _assert_public_url(url)
    deadline = deadline or _Deadline(OPEN_BUDGET_S)
    if deadline.expired():
        raise ToolError("读页预算用完, Jina Reader 没来得及试")
    headers = {"User-Agent": UA, "X-Return-Format": "markdown"}
    key = os.environ.get("JINA_API_KEY", "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    with _http_client(timeout=deadline.slice(10.0), headers=headers,
                      follow_redirects=True) as client:
        resp = client.get("https://r.jina.ai/" + url)
    if resp.status_code != 200 or len(resp.text.strip()) < 40:
        raise ToolError(f"Jina Reader 也没读到(HTTP {resp.status_code})")
    return resp.text.strip()


def _needs_reader_fallback(page: dict, body: str) -> bool:
    if page["status"] in (401, 403, 429) or page["status"] >= 500:
        return True
    # JS 空壳: 正文几乎为空但页面一堆脚本, 直连提取不到内容
    return (page["status"] == 200 and len(body.strip()) < 40
            and page["text"].lower().count("<script") >= 3)



def _parse_feed_items(text: str, max_items: int = 20) -> list[dict]:
    """RSS/Atom → 结构化条目 [{title,url,snippet,when}]; 非订阅源返回 []。"""
    head = text[:2000].lower()
    if "<rss" not in head and "<feed" not in head and "<rdf" not in head:
        return []
    items = re.findall(r"(?is)<(?:item|entry)\b[^>]*>(.*?)</(?:item|entry)>", text)
    out = []
    for it in items[:max_items]:
        def _tag(name, _it=it):
            m = re.search(rf"(?is)<{name}\b[^>]*>(.*?)</{name}>", _it)
            if not m:
                return ""
            v = re.sub(r"(?s)<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1))
            return _strip_tags(_html.unescape(v))
        title, link = _tag("title"), _tag("link")
        if not link:
            m = re.search(r"""(?is)<link\b[^>]*href\s*=\s*["']([^"']+)["']""", it)
            link = _html.unescape(m.group(1)) if m else ""
        if not title and not link:
            continue
        out.append({"title": title[:200], "url": link,
                    "snippet": (_tag("description") or _tag("summary"))[:300],
                    "when": (_tag("pubDate") or _tag("published")
                             or _tag("updated"))[:60]})
    return out


def _parse_feed(text: str, max_items: int = 20) -> str:
    """RSS/Atom 订阅源 → 条目清单(标题/时间/链接)。新闻类任务模型常打开
    Google News RSS, 原始 XML 又长又难读; 解析后直接可用。非订阅源返回空。"""
    lines = []
    for it in _parse_feed_items(text, max_items):
        line = f"- {it['title'][:140]}"
        if it["when"]:
            line += f" ({it['when'][:40]})"
        if it["url"]:
            line += f"\n  来源: {it['url']}"
        if it["snippet"]:
            line += f"\n  {it['snippet'][:200]}"
        lines.append(line)
    return "\n".join(lines)


def _is_ssrf_error(exc: Exception) -> bool:
    return any(k in str(exc) for k in ("SSRF", "非公网", "回环", "只允许 http"))


def _open_failure_text(tool: str, url: str, exc: Exception, elapsed_s: float) -> str:
    """读页全渠道失败: 人话 + 明确下一步, 让模型换源/用搜索摘要, 不重试同一网址。"""
    reason = str(exc)[:120] or type(exc).__name__
    return (f"[{tool}] 这个网页没打开({elapsed_s:.0f} 秒内已快速放弃, 不再等): {url}\n"
            f"原因: {reason}\n"
            "不要再重试这个网址。改用搜索结果里的摘要和来源作答, "
            "或打开另一个来源; 都不够就如实告诉用户这个来源没打开。\n"
            + READ_ONLY_NOTE)

@tool("web.fetch",
      "只读抓取一个公网页面并返回正文文本(HTML 已提取, 截断到 max_chars)。只允许 http/https "
      "公网地址; 重定向逐跳校验; 不点击、不填表、不登录; 每次访问入审计时间线。"
      "想同时看标题/摘要/页面链接时用 web.open_page。",
      args={"url": ("str", True), "max_chars": ("int", False)},
      risk="medium", side_effects=False, approval="never", idempotent=True)
def fetch(workspace_root: str, args: dict) -> str:
    url = str(args["url"]).strip()
    max_chars = max(200, min(int(args.get("max_chars", FETCH_DEFAULT_CHARS)), FETCH_MAX_CHARS))
    _assert_public_url(url)               # SSRF 违规直接抛, 不降级
    deadline = _Deadline(OPEN_BUDGET_S)
    started = time.monotonic()
    try:
        page = _get_public(url, deadline)
    except Exception as exc:
        if _is_ssrf_error(exc):
            raise
        try:
            text = _jina_read(url, deadline)
            return (f"[web.fetch] 已打开 · {url}\n(直连没读到, "
                    f"经 Jina Reader 读取)\n" + _clip(text, max_chars))
        except Exception:
            return _open_failure_text("web.fetch", url, exc,
                                      time.monotonic() - started)
    if page["error"] == "no_location":
        return f"[web.fetch] HTTP {page['status']} 重定向但无 Location 头: {page['url']}"
    if page["error"] == "too_many_redirects":
        return f"[web.fetch] 重定向超过 {MAX_REDIRECTS} 跳, 已停止"
    feed = _parse_feed(page["text"]) if page["status"] == 200 else ""
    if feed:
        return f"[web.fetch] 已打开订阅源 · {page['url']}\n" + _clip(feed, max_chars)
    if _is_html(page):
        title, body = _extract(page["text"])
    else:
        title, body = "", page["text"]
    if _needs_reader_fallback(page, body):
        try:
            text = _jina_read(url, deadline)
            return (f"[web.fetch] 已打开 · {url}\n(直连没读到正文, "
                    f"经 Jina Reader 读取)\n" + _clip(text, max_chars))
        except Exception:
            pass  # 降级也失败: 回到下面的人话说明, 不编造
    if page["status"] != 200:
        return (f"[web.fetch] 页面没打开(HTTP {page['status']}) · {page['url']}\n"
                "网站拒绝了自动访问或暂时不可用。可以换个来源搜, "
                "或请用户自己在浏览器打开后把内容发来。\n"
                + (page["text"][:400] if page["text"] else "(无响应体)"))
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
    _assert_public_url(url)               # SSRF 违规直接抛, 不降级
    deadline = _Deadline(OPEN_BUDGET_S)
    started = time.monotonic()
    try:
        page = _get_public(url, deadline)
    except Exception as exc:
        if _is_ssrf_error(exc):
            raise
        try:
            text = _jina_read(url, deadline)
            title_m = re.search(r"(?m)^Title:\s*(.+)$", text)
            return ("[web.open_page] 已打开 · " + url + "\n"
                    + (f"标题: {title_m.group(1).strip()[:200]}\n" if title_m else "")
                    + "(直连没读到, 经 Jina Reader 读取)\n正文:\n"
                    + _clip(text, max_chars) + "\n" + READ_ONLY_NOTE)
        except Exception:
            return _open_failure_text("web.open_page", url, exc,
                                      time.monotonic() - started)
    if page["error"] == "no_location":
        return (f"[web.open_page] 页面没打开: 网站让你跳转(HTTP {page['status']})"
                f"却没说跳到哪。地址: {page['url']}\n{READ_ONLY_NOTE}")
    if page["error"] == "too_many_redirects":
        return (f"[web.open_page] 页面没打开: 网站跳转太多次(超过 {MAX_REDIRECTS} 跳), "
                f"已停止, 免得绕圈。\n{READ_ONLY_NOTE}")
    _body0 = _extract(page["text"])[1] if _is_html(page) else page["text"]
    if _needs_reader_fallback(page, _body0):
        try:
            text = _jina_read(url, deadline)
            title_m = re.search(r"(?m)^Title:\s*(.+)$", text)
            return ("[web.open_page] 已打开 · " + url + "\n"
                    + (f"标题: {title_m.group(1).strip()[:200]}\n" if title_m else "")
                    + "(直连没读到正文, 经 Jina Reader 读取)\n正文:\n"
                    + _clip(text, max_chars) + "\n" + READ_ONLY_NOTE)
        except Exception:
            pass
    if page["status"] != 200:
        hint = ("网站拒绝了这次访问, 多半是要登录或不让自动访问。"
                if page["status"] in (401, 403) else "页面没打开成功。")
        note = LOGIN_NOTE if page["status"] in (401, 403) else READ_ONLY_NOTE
        return (f"[web.open_page] HTTP {page['status']} · {page['url']}\n{hint}\n"
                + (page["text"][:800] if page["text"] else "(无响应体)")
                + f"\n{note}")
    feed = _parse_feed(page["text"]) if page["status"] == 200 else ""
    if feed:
        return ("[web.open_page] 已打开订阅源 · " + page["url"] + "\n"
                + _clip(feed, max_chars) + "\n" + READ_ONLY_NOTE)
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


# ── 搜索: 无 Key 链 bing → duckduckgo; 有 tavily/exa 免费 key 时优先 ──


def _keenable_parse(payload: dict, n: int) -> list[dict]:
    out = []
    for r in (payload.get("results") or [])[:n]:
        if not r.get("url"):
            continue
        snippet = (r.get("snippet") or r.get("description") or "")[:300]
        when = (r.get("published_at") or "")[:10]
        if when:
            snippet = (when + (" · " + snippet if snippet else ""))[:300]
        out.append({"title": _strip_tags(r.get("title", "")),
                    "url": r.get("url", ""), "snippet": snippet})
    return out


def _search_keenable(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    """Keenable 搜索: 每月约 10 万次免费(2026-12-30 实测剩余 99998),
    realtime 模式实测约 0.7 秒; 设置页填 KEENABLE_API_KEY 即用。
    官方鉴权 X-API-Key(非 Bearer)。"""
    key = os.environ.get("KEENABLE_API_KEY", "")
    if not key:
        raise ToolError("KEENABLE_API_KEY 未设置")
    with _http_client(timeout=timeout_s) as client:
        resp = client.post("https://api.keenable.ai/v1/search",
                           json={"query": query, "max_results": n,
                                 "mode": "realtime", "snippet_max_length": 600},
                           headers={"User-Agent": UA, "X-API-Key": key,
                                    "X-Keenable-Title": "learning-harness"})
    resp.raise_for_status()
    return _keenable_parse(resp.json(), n)


def _search_keenable_public(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    """Keenable 免 Key 公共端点: 无需注册, 需 X-Keenable-Title 头, 有速率
    限制。4 秒封顶: 国内网络不可达时快速失败换 Bing, 不拖死整次搜索。"""
    with _http_client(timeout=min(timeout_s, 4.0)) as client:
        resp = client.post("https://api.keenable.ai/v1/search/public",
                           json={"query": query, "max_results": n,
                                 "snippet_max_length": 600},
                           headers={"User-Agent": UA,
                                    "X-Keenable-Title": "learning-harness"})
    resp.raise_for_status()
    return _keenable_parse(resp.json(), n)


def _search_tavily(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    key = os.environ.get("TAVILY_API_KEY", "")
    if not key:
        raise ToolError("TAVILY_API_KEY 未设置")
    with _http_client(timeout=timeout_s) as client:
        resp = client.post("https://api.tavily.com/search",
                           json={"api_key": key, "query": query, "max_results": n},
                           headers={"User-Agent": UA})
    resp.raise_for_status()
    out = []
    for r in resp.json().get("results", [])[:n]:
        out.append({"title": r.get("title", ""), "url": r.get("url", ""),
                    "snippet": (r.get("content") or "")[:300]})
    return out


def _search_exa(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    key = os.environ.get("EXA_API_KEY", "")
    if not key:
        raise ToolError("EXA_API_KEY 未设置")
    with _http_client(timeout=timeout_s) as client:
        resp = client.post("https://api.exa.ai/search",
                           json={"query": query, "numResults": n},
                           headers={"x-api-key": key, "User-Agent": UA})
    resp.raise_for_status()
    out = []
    for r in resp.json().get("results", [])[:n]:
        out.append({"title": r.get("title", ""), "url": r.get("url", ""),
                    "snippet": (r.get("text") or " ".join(r.get("highlights") or []))[:300]})
    return out


def _bing_real_url(href: str) -> str:
    """Bing 结果是 ck/a 跳转链, 真实地址在 u=a1<base64url> 参数里。"""
    href = _html.unescape(href)
    m = re.search(r"[?&]u=a1([^&]+)", href)
    if m:
        raw = m.group(1)
        raw += "=" * (-len(raw) % 4)
        try:
            return base64.urlsafe_b64decode(raw).decode("utf-8", "replace")
        except Exception:
            return href
    return href


def _parse_bing(html_text: str, n: int) -> list[dict]:
    out = []
    for m in re.finditer(r'<li class="b_algo".*?</li>', html_text, re.S):
        block = m.group(0)
        a = re.search(r'<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not a:
            continue
        snip = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        out.append({"title": _strip_tags(a.group(2)),
                    "url": _bing_real_url(a.group(1)),
                    "snippet": _strip_tags(snip.group(1))[:300] if snip else ""})
        if len(out) >= n:
            break
    return out


def _search_bing(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    """Bing 网页搜索: 无需 Key, 国内可达(cn.bing.com 优先, 国际版兜底)。"""
    errors = []
    per_host = max(2.0, timeout_s / 2)
    for host in ("https://cn.bing.com", "https://www.bing.com"):
        try:
            with _http_client(timeout=per_host, headers={"User-Agent": UA},
                              follow_redirects=True) as client:
                resp = client.get(host + "/search",
                                  params={"q": query, "setlang": "zh-CN"})
            resp.raise_for_status()
            results = _parse_bing(resp.text, n)
            if results:
                return results
            errors.append(f"{host}: 0 结果")
        except Exception as e:
            errors.append(f"{host}: {str(e)[:60]}")
    raise ToolError("; ".join(errors))


def _search_ddg(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    with _http_client(timeout=timeout_s, headers={"User-Agent": UA},
                      follow_redirects=True) as client:
        resp = client.post("https://html.duckduckgo.com/html/", data={"q": query})
    resp.raise_for_status()
    if "anomaly-modal" in resp.text:
        raise ToolError("DuckDuckGo 反爬拦截")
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



def _search_brave(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    """Brave Search API: 独立索引, 每月免费额度(需绑卡), 设置页填 BRAVE_API_KEY。"""
    key = os.environ.get("BRAVE_API_KEY", "")
    if not key:
        raise ToolError("BRAVE_API_KEY 未设置")
    with _http_client(timeout=timeout_s,
                      headers={"User-Agent": UA, "Accept": "application/json",
                               "X-Subscription-Token": key}) as client:
        resp = client.get("https://api.search.brave.com/res/v1/web/search",
                          params={"q": query, "count": n})
    resp.raise_for_status()
    out = []
    for r in ((resp.json().get("web") or {}).get("results") or [])[:n]:
        out.append({"title": _strip_tags(r.get("title", "")),
                    "url": r.get("url", ""),
                    "snippet": _strip_tags(r.get("description", ""))[:300]})
    return out


def _search_jina(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    """Jina Search(s.jina.ai): 搜索+正文一步到位, 新 Key 送免费 token。"""
    key = os.environ.get("JINA_API_KEY", "")
    if not key:
        raise ToolError("JINA_API_KEY 未设置")
    with _http_client(timeout=timeout_s,
                      headers={"User-Agent": UA, "Accept": "application/json",
                               "Authorization": f"Bearer {key}"}) as client:
        resp = client.get("https://s.jina.ai/", params={"q": query})
    resp.raise_for_status()
    out = []
    for r in (resp.json().get("data") or [])[:n]:
        out.append({"title": r.get("title", ""), "url": r.get("url", ""),
                    "snippet": (r.get("description") or r.get("content") or "")[:300]})
    return out


def _search_exa_mcp(query: str, n: int, timeout_s: float = CHANNEL_TIMEOUT_S) -> list[dict]:
    """Exa 免 Key MCP(Agent Reach 同款渠道): 无需注册即可语义搜索,
    有速率限制且部分网络不可达, 只作无 Key 兜底, 短超时快速失败。"""
    import json as _json
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "web_search_exa",
                          "arguments": {"query": query, "numResults": n}}}
    with _http_client(timeout=timeout_s,
                      headers={"User-Agent": UA, "Content-Type": "application/json",
                               "Accept": "application/json, text/event-stream"}) as client:
        resp = client.post("https://mcp.exa.ai/mcp", json=payload)
    resp.raise_for_status()
    text = resp.text
    # 响应可能是 JSON 或 SSE(data: {...}); 统一抽出文本块再解析 Title/URL 行
    chunks = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            try:
                obj = _json.loads(line)
            except ValueError:
                continue
            for item in ((obj.get("result") or {}).get("content") or []):
                if isinstance(item, dict) and item.get("text"):
                    chunks.append(item["text"])
    blob = "\n".join(chunks) or text
    out = []
    for m in re.finditer(r"(?im)^Title:\s*(.+?)\s*$.*?^URL:\s*(https?://\S+)",
                         blob, re.S):
        out.append({"title": m.group(1).strip()[:160], "url": m.group(2).strip(),
                    "snippet": ""})
        if len(out) >= n:
            break
    if not out:
        raise ToolError("Exa 免 Key 渠道没返回可解析结果")
    return out


# 联网渠道清单(设置页/doctor 人话说明): key_env 空=无需 Key
WEB_CHANNELS = [
    {"id": "keenable", "label": "Keenable 搜索", "key_env": "KEENABLE_API_KEY",
     "apply": "keenable.ai 注册", "free": "每月约 10 万次免费, 不用绑卡(推荐先填这个, 额度最大)"},
    {"id": "tavily", "label": "Tavily 搜索", "key_env": "TAVILY_API_KEY",
     "apply": "tavily.com 注册", "free": "每月 1000 次免费, 不用绑卡(推荐先填这个)"},
    {"id": "exa", "label": "Exa 搜索", "key_env": "EXA_API_KEY",
     "apply": "exa.ai 注册", "free": "每月约 10 美元免费额度, 不用绑卡"},
    {"id": "brave", "label": "Brave 搜索", "key_env": "BRAVE_API_KEY",
     "apply": "brave.com/search/api 注册", "free": "每月约 5 美元免费额度(需绑卡)"},
    {"id": "jina", "label": "Jina 搜索+读页", "key_env": "JINA_API_KEY",
     "apply": "jina.ai/reader 注册", "free": "新 Key 送免费额度; 不填也能读网页, 只是限速"},
    {"id": "keenable_public", "label": "Keenable 免 Key 搜索", "key_env": "",
     "apply": "", "free": "无需 Key, 有速率限制(默认渠道)"},
    {"id": "bing", "label": "Bing 搜索", "key_env": "",
     "apply": "", "free": "无需 Key, 国内可达(默认渠道)"},
    {"id": "exa_mcp", "label": "Exa 免 Key 搜索", "key_env": "",
     "apply": "", "free": "无需 Key, 有速率限制(兜底)"},
    {"id": "duckduckgo", "label": "DuckDuckGo 搜索", "key_env": "",
     "apply": "", "free": "无需 Key(兜底)"},
]


def web_channels() -> list[dict]:
    """各联网渠道配置状态(只报填没填, 永不回显 Key)。"""
    return [{**c, "configured": bool(os.environ.get(c["key_env"])) if c["key_env"] else True}
            for c in WEB_CHANNELS]

_SEARCH_CACHE: dict = {}
_SEARCH_CACHE_LOCK = threading.Lock()


# ── 新闻类查询相关性: 英文补查 + RSS 并入 + 官网/词典降权 ──

_NEWS_HINTS = ("新闻", "最新消息", "头条", "资讯", "快讯", "最新", "今天",
               "今日", "最近", "刚刚", "latest news", "breaking news",
               "news today", "headlines")
# 英文新闻意图(模型常把中文新闻任务翻成英文查询再搜, 如
# "AI news December 2026"): 独立词 news/latest/breaking 即算新闻意图
_NEWS_HINTS_EN = ("news", "latest", "breaking", "headlines", "today")
# 这些意图不是找新闻, 即使带「最新」也不补查不重排(防搞坏正常查询)
_NON_NEWS_HINTS = ("版本", "下载", "官网", "文档", "教程", "怎么", "如何",
                   "价格", "多少钱", "什么意思")
# 常见中文核心词 → 英文(只映射高频词; 专名/英文词原样保留, 未映射中文也保留,
# 英文搜索引擎对「中文核心词 + latest news + 日期」同样能命中新闻条目)
_NEWS_TERM_MAP = {
    "人工智能": "artificial intelligence", "大模型": "large language models",
    "芯片": "semiconductor chips", "半导体": "semiconductors",
    "机器人": "robots", "自动驾驶": "self-driving cars",
    "新能源汽车": "electric vehicles", "电动汽车": "electric vehicles",
    "股市": "stock market", "股票": "stocks", "经济": "economy",
    "科技": "technology", "手机": "smartphones", "天气": "weather",
    "地震": "earthquake", "战争": "war", "选举": "election",
    "奥运会": "Olympics", "世界杯": "World Cup", "足球": "football",
    "篮球": "basketball", "电影": "movies", "游戏": "video games",
    "航天": "spaceflight", "火箭": "rockets", "气候": "climate",
    "疫情": "outbreak", "疫苗": "vaccine", "医疗": "healthcare",
    "教育": "education", "房地产": "real estate", "油价": "oil prices",
    "金价": "gold prices", "汇率": "exchange rates", "关税": "tariffs",
    "贸易": "trade", "外交": "diplomacy", "军事": "military",
}
_NEWS_DOMAINS = ("reuters.com", "apnews.com", "bbc.com", "bbc.co.uk",
                 "cnn.com", "cnbc.com", "bloomberg.com", "wsj.com",
                 "nytimes.com", "theguardian.com", "techcrunch.com",
                 "theverge.com", "arstechnica.com", "wired.com",
                 "xinhuanet.com", "people.com.cn", "caixin.com", "36kr.com",
                 "ithome.com", "jiqizhixin.com", "qbitai.com", "jiemian.com",
                 "yicai.com", "cls.cn", "stcn.com", "thepaper.cn",
                 "guancha.cn", "huanqiu.com", "chinanews.com",
                 "sina.com.cn", "sohu.com", "163.com", "qq.com")


def _is_news_query(query: str) -> bool:
    q = query.lower()
    if any(h in q for h in _NON_NEWS_HINTS):
        return False
    if any(h in q for h in _NEWS_HINTS):
        return True
    words = set(re.findall(r"[a-z]+", q))
    return bool(words & set(_NEWS_HINTS_EN))


def _news_core(query: str) -> str:
    """去掉新闻意图词与日期, 留下核心词(排序加权/补查共用)。"""
    core = re.sub(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?", " ", query)
    core = re.sub(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", " ", core)
    for w in ("最新消息", "新闻", "头条", "资讯", "快讯", "最新", "今天",
              "今日", "最近", "刚刚", "消息", "动态", "报道"):
        core = core.replace(w, " ")
    return re.sub(r"\s+", " ", core).strip(" ,，、")


def _english_news_query(query: str, today: date | None = None) -> str:
    """中文新闻查询 → 带日期的英文补查; 无中文/无核心词返回空(不补查)。"""
    if not re.search(r"[\u4e00-\u9fff]", query):
        return ""
    core = _news_core(query)
    if not core:
        return ""
    mapped = core
    for zh, en in sorted(_NEWS_TERM_MAP.items(), key=lambda kv: -len(kv[0])):
        mapped = mapped.replace(zh, f" {en} ")
    mapped = re.sub(r"\s+", " ", mapped).strip()
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})", query)
    if m:
        try:
            when = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            when = today or date.today()
    else:
        when = today or date.today()
    return f"{mapped} latest news {when.strftime('%B')} {when.day}, {when.year}"


def _search_google_news_rss(query: str, n: int, timeout_s: float,
                            lang: str = "zh") -> list[dict]:
    """Google News RSS 作新闻来源: 无 Key, 条目自带时间; 超时由调用方封顶,
    慢/不可达快速放弃, 不拖死整次搜索。"""
    if lang == "en":
        params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    else:
        params = {"q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
    with _http_client(timeout=max(0.5, timeout_s), headers={"User-Agent": UA},
                      follow_redirects=True) as client:
        resp = client.get("https://news.google.com/rss/search", params=params)
    resp.raise_for_status()
    out = []
    for it in _parse_feed_items(resp.text, n):
        snippet = it["snippet"]
        if it["when"]:
            snippet = (it["when"] + (" · " + snippet if snippet else ""))[:300]
        out.append({"title": it["title"], "url": it["url"],
                    "snippet": snippet, "_rss": True})
    if not out:
        raise ToolError("Google News RSS 无条目")
    return out


def _search_bing_news_rss(query: str, n: int, timeout_s: float) -> list[dict]:
    """Bing News RSS 作新闻来源: 无 Key、条目自带时间; 与 Google News RSS
    互为备份(任一不可达不拖死, 调用方封顶超时)。"""
    with _http_client(timeout=max(0.5, timeout_s), headers={"User-Agent": UA},
                      follow_redirects=True) as client:
        resp = client.get("https://www.bing.com/news/search",
                          params={"q": query, "format": "rss"})
    resp.raise_for_status()
    out = []
    for it in _parse_feed_items(resp.text, n):
        snippet = it["snippet"]
        if it["when"]:
            snippet = (it["when"] + (" · " + snippet if snippet else ""))[:300]
        url = it["url"]
        # Bing RSS 链接是 apiclick 跳转, 解出真实来源 URL 给用户看
        m = re.search(r"[?&]url=([^&]+)", url)
        if "bing.com/news/apiclick" in url and m:
            from urllib.parse import unquote
            url = unquote(m.group(1))
        out.append({"title": it["title"], "url": url,
                    "snippet": snippet, "_rss": True})
    if not out:
        raise ToolError("Bing News RSS 无条目")
    return out


def _rank_news_results(query: str, results: list[dict]) -> list[dict]:
    """新闻排序: 官网首页/词典/导航/概念解释页降权, 带日期的新闻条目、
    新闻域名、标题含核心词加权。只用于新闻类查询, 非新闻原样返回。"""
    core = _news_core(query).lower()
    ascii_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", core)]
    cjk = re.sub(r"[^\u4e00-\u9fff]", "", core)
    cjk_tokens = [cjk[i:i + 2] for i in range(len(cjk) - 1)] or ([cjk] if cjk else [])
    this_year = date.today().year

    def score(idx_r):
        idx, r = idx_r
        url = r.get("url", "")
        p = urlparse(url)
        host = (p.hostname or "").lower()
        title = (r.get("title") or "").lower()
        text = title + " " + (r.get("snippet") or "").lower()
        s = -0.3 * idx
        if r.get("_rss"):
            s += 3.0
        if any(host == d or host.endswith("." + d) for d in _NEWS_DOMAINS):
            s += 4.0
        if "news" in host or "/news/" in p.path or "xinwen" in host:
            s += 3.0
        if re.search(r"\d+\s*(分钟前|小时前|天前)|\b\d+\s*(hours?|days?)\s+ago\b",
                     text):
            s += 3.0
        years = [int(y) for y in re.findall(r"\b(20\d{2})\b", text)]
        if years:
            s += 3.0 if max(years) >= this_year else -3.0
        dm = re.search(r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|"
                       r"Oct|Nov|Dec)\s+(20\d{2})\b", r.get("snippet") or "")
        if dm:
            months = {m: i + 1 for i, m in enumerate(
                ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
                 "Sep", "Oct", "Nov", "Dec"))}
            try:
                age = (date.today() - date(int(dm.group(3)),
                                           months[dm.group(2)],
                                           int(dm.group(1)))).days
            except ValueError:
                age = 0
            if age > 30:
                s -= 5.0
            elif age > 7:
                s -= 2.0
        if any(t in title for t in ascii_tokens + cjk_tokens):
            s += 2.0
        if p.path in ("", "/") and not p.query:
            s -= 8.0                      # 官网首页: 不是新闻条目
        if (re.search(r"(^|\.)(dict|dictionary|cidian)\.", host)
                or any(w in title for w in ("词典", "字典", "dictionary",
                                            "definition", "是什么意思",
                                            "百科全书"))
                or host.endswith("britannica.com") or "baike." in host):
            s -= 8.0                      # 词典/百科页
        if "导航" in title or "daohang" in host:
            s -= 6.0
        if re.match(r"\s*(what is|什么是|何为)", title):
            s -= 4.0                      # 概念解释页不是新闻
        return s

    ranked = [r for _i, r in sorted(enumerate(results),
                                    key=lambda ir: -score(ir))]
    for r in ranked:
        r.pop("_rss", None)
    return ranked


def _run_chain(query: str, n: int, deadline: _Deadline):
    """一条渠道链: 有 Key 的可靠 API 优先 → 无 Key 链; 每渠道分总预算一小块,
    失败/超时立刻换下一个。返回 (provider, results, errors), 不抛错。"""
    keyed = [("keenable", _search_keenable, "KEENABLE_API_KEY"),
             ("tavily", _search_tavily, "TAVILY_API_KEY"),
             ("exa", _search_exa, "EXA_API_KEY"),
             ("brave", _search_brave, "BRAVE_API_KEY"),
             ("jina", _search_jina, "JINA_API_KEY")]
    chain = [(pid, fn) for pid, fn, env in keyed if os.environ.get(env)]
    chain += [("keenable_public", _search_keenable_public),
              ("bing", _search_bing), ("exa_mcp", _search_exa_mcp),
              ("duckduckgo", _search_ddg)]
    errors = []
    for provider, fn in chain:
        if deadline.expired():
            errors.append("总预算用完")
            break
        try:
            results = fn(query, n, deadline.slice())
            if results:
                return provider, results, errors
            errors.append(f"{provider}: 0 结果")
        except Exception as e:
            errors.append(f"{provider}: {str(e)[:60]}")
    return "", [], errors


def _search_chain(query: str, n: int) -> tuple[str, list[dict]]:
    """搜索总入口: 总时长封顶 15 秒, 结果缓存 10 分钟。

    非新闻查询走原渠道链原样返回; 新闻类查询在同一预算内并行跑
    原查询 + 英文带日期补查(中文时) + Google News RSS(中/英),
    合并去重后按新闻相关性重排, 慢源超时放弃不拖死。"""
    present = tuple(env for env in ("KEENABLE_API_KEY", "TAVILY_API_KEY",
                                    "EXA_API_KEY", "BRAVE_API_KEY",
                                    "JINA_API_KEY")
                    if os.environ.get(env))
    cache_key = (query.lower(), n, present)
    with _SEARCH_CACHE_LOCK:
        hit = _SEARCH_CACHE.get(cache_key)
        if hit and time.monotonic() - hit[0] < SEARCH_CACHE_TTL_S:
            return hit[1], [dict(r) for r in hit[2]]
    deadline = _Deadline(SEARCH_BUDGET_S)
    if not _is_news_query(query):
        provider, results, errors = _run_chain(query, n, deadline)
        if not results:
            raise ToolError(_search_failure_text(errors))
        with _SEARCH_CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (time.monotonic(), provider,
                                        [dict(r) for r in results])
        return provider, results

    en_query = _english_news_query(query)
    rss_timeout = min(6.0, deadline.slice())
    jobs = [("main", lambda: _run_chain(query, n, deadline))]
    if en_query:
        jobs.append(("en", lambda: _run_chain(en_query, n, deadline)))
        jobs.append(("rss_en", lambda: ("google_news_rss_en",
                                        _search_google_news_rss(
                                            en_query, n, rss_timeout, "en"),
                                        [])))
    if not en_query and not re.search(r"[\u4e00-\u9fff]", query):
        # 纯英文新闻查询: 英文 RSS 并入(中文 RSS 对英文查询命中差)
        jobs.append(("rss_en", lambda: ("google_news_rss_en",
                                        _search_google_news_rss(
                                            query, n, rss_timeout, "en"),
                                        [])))
    jobs.append(("rss_bing", lambda: ("bing_news_rss",
                                      _search_bing_news_rss(
                                          en_query or query, n, rss_timeout),
                                      [])))
    jobs.append(("rss_zh", lambda: ("google_news_rss",
                                    _search_google_news_rss(
                                        query, n, rss_timeout, "zh"), [])))
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=len(jobs))
    futures = {name: pool.submit(fn) for name, fn in jobs}
    providers, merged, seen, errors = [], [], set(), []
    try:
        for name, fut in futures.items():
            try:
                provider, results, errs = fut.result(
                    timeout=max(0.5, deadline.remaining()))
            except Exception as e:      # 超时/渠道全挂: 放弃这一路, 不拖死
                errors.append(f"{name}: {str(e)[:60] or type(e).__name__}")
                continue
            errors.extend(errs)
            if not results:
                continue
            providers.append(provider if name == "main" else f"{name}:{provider}"
                             if not provider.startswith("google_news")
                             else provider)
            for r in results:
                key = re.sub(r"^https?://(www\.)?", "",
                             (r.get("url") or "").lower()).rstrip("/")
                if not key or key in seen:
                    continue
                seen.add(key)
                merged.append(dict(r))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if not merged:
        raise ToolError(_search_failure_text(errors))
    ranked = _rank_news_results(query, merged)[:n]
    provider_label = "+".join(dict.fromkeys(providers)) or "news"
    with _SEARCH_CACHE_LOCK:
        _SEARCH_CACHE[cache_key] = (time.monotonic(), provider_label,
                                    [dict(r) for r in ranked])
    return provider_label, ranked


def _search_failure_text(errors: list[str]) -> str:
    return ("联网搜索这次没成功(各渠道都不可达: " + "; ".join(errors) +
            ")。请如实告诉用户没查到, 不要凭记忆编造最新信息; "
            "可以在设置里填一个免费搜索 Key(Keenable 每月约 10 万次/Tavily/Exa)让联网更稳, "
            "或请用户检查网络/代理。")


@tool("web.search",
      "联网搜索(无需 API Key): 查最新信息、新闻、价格、版本、事实核查时用它, "
      "不要凭记忆回答时效性问题。返回标题/URL/摘要; 重要结论再用 web.open_page "
      "打开来源核对, 回答里标注来源 URL。渠道自动降级(有 Tavily/Exa/Brave/Jina "
      "key 时优先 → Bing → Exa 免 key → DuckDuckGo), 单次最多 15 秒。"
      "中文新闻/最新类查询会自动补英文带日期查询与新闻 RSS 并重排, 直接搜中文即可。"
      "搜索结果够回答就立刻作答, 不要换着说法反复搜。",
      args={"query": ("str", True), "max_results": ("int", False)},
      risk="medium", side_effects=False, approval="never", idempotent=True)
def search(workspace_root: str, args: dict) -> str:
    query = str(args["query"]).strip()
    n = max(1, min(int(args.get("max_results", 6)), SEARCH_MAX))
    provider, results = _search_chain(query, n)
    out = [f"[web.search] provider={provider} · {len(results)} 结果 · 查询: {query}"]
    for i, r in enumerate(results, 1):
        out.append(f"{i}. {r['title'][:120]}")
        out.append(f"   来源: {r['url']}")
        if r["snippet"]:
            out.append(f"   {r['snippet']}")
    out.append("(引用时标注来源 URL。结果够回答就立刻作答, 不要再搜; "
               "重要结论最多打开 1-2 个来源核对, 打开失败就用上面摘要, 别追着重试。)")
    return "\n".join(out)
