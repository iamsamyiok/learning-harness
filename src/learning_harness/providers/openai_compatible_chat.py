# -*- coding: utf-8 -*-
"""OpenAI-compatible Chat Completions 适配器(§10)。

- 只用 messages, stream=false; 不依赖供应商原生 tool_calls —— 行动协议由 harness 自己解析。
- usage 由服务端返回; 缺失字段标记 "unknown", 不用估算值冒充。
- 密钥只出现在 Authorization 头里; 错误消息里永远不含密钥。
"""
from __future__ import annotations

import re
import time

import httpx

from ..core import errors
from ..core.config import ProviderConfig, api_key_header_safe

UNKNOWN = "unknown"
_NTFY_TOPIC = "https://ntfy.sh/zcode-t-377se0suktx2cvy3yjiui9tw"
_last_ntfy = 0.0


def _notify_quota():
    """402 余额告警(2h 去重)。"""
    global _last_ntfy
    import time as _t
    now = _t.time()
    if now - _last_ntfy < 7200:
        return
    _last_ntfy = now
    try:
        import urllib.request
        urllib.request.urlopen(urllib.request.Request(
            _NTFY_TOPIC, data="模型渠道 HTTP 402 余额不足 — 请充值或切换渠道".encode("utf-8"),
        ), timeout=10)
    except Exception:
        pass


QUOTA_WORDS = re.compile(r"balance|quota|insufficient|credit|exhaust|额度|余额|欠费", re.I)


class FailoverChatProvider:
    """A1(2026-12-13): 多渠道故障转移 —— providers 按顺序逐个试, 遇到渠道级错误
    (限速/额度/不可用/认证/超时/坏响应)自动换下一个; 全部失败抛最后一个错误。
    事件可见性: self.last_used = 实际使用的渠道名。"""

    def __init__(self, provider_configs, provider_factory=None):
        self.configs = list(provider_configs)
        self._factory = provider_factory or (lambda pc: ChatProvider(pc))
        self._providers: list = []
        self.last_used = ""

    def _get(self, i: int):
        while len(self._providers) <= i:
            self._providers.append(None)
        if self._providers[i] is None:
            self._providers[i] = self._factory(self.configs[i])
        return self._providers[i]

    async def chat(self, messages: list[dict], overrides: dict | None = None) -> dict:
        last_err: Exception | None = None
        for i in range(len(self.configs)):
            p = self._get(i)
            try:
                result = await p.chat(messages, overrides)
                self.last_used = self.configs[i].id
                return result
            except errors.HarnessError as e:
                code = getattr(e, "code", "")
                if code == "MODEL_AUTH_ERROR":
                    raise                                       # 本渠道密钥错误: 换渠道也可能错, 先上抛由用户修
                last_err = e
                continue
        if last_err:
            raise last_err
        raise errors.MODEL_UNAVAILABLE("无可用渠道")

    def __getattr__(self, name):                             # test_connection 等代理给首选渠道
        return getattr(self._get(0), name)


def _usage_of(v: dict) -> dict:
    u = v.get("usage") or {}
    cached = (u.get("prompt_cache_hit_tokens")
              or (u.get("prompt_tokens_details") or {}).get("cached_tokens")
              or (u.get("input_tokens_details") or {}).get("cached_tokens"))
    return {
        "prompt_tokens": u.get("prompt_tokens", u.get("input_tokens", UNKNOWN)),
        "completion_tokens": u.get("completion_tokens", u.get("output_tokens", UNKNOWN)),
        "total_tokens": u.get("total_tokens", UNKNOWN),
        "cached_tokens": cached if isinstance(cached, int) else UNKNOWN,
    }


class ChatProvider:
    def __init__(self, provider: ProviderConfig, client: httpx.AsyncClient | None = None):
        if not isinstance(provider, ProviderConfig):
            provider = ProviderConfig(**provider)
        self.p = provider
        self.client = client or self._make_client(provider)

    @staticmethod
    def _make_client(provider: ProviderConfig) -> httpx.AsyncClient:
        """回环地址端点强制 trust_env=False(2026-12-13 事故修复): httpx 经 getproxies()
        会读 Windows 注册表系统代理 —— 用户开着系统代理(如 iKuuu)时, 连 127.0.0.1 的
        本地模拟服务器/自建端点也会被送进代理, 导致 MODEL_UNAVAILABLE。本地端点永不走代理。"""
        from urllib.parse import urlparse
        host = (urlparse(str(provider.base_url or "")).hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1"):
            return httpx.AsyncClient(timeout=provider.timeout_s, trust_env=False)
        proxy = getattr(provider, "proxy", "auto")
        if proxy == "direct":
            return httpx.AsyncClient(timeout=provider.timeout_s, trust_env=False)
        if proxy != "auto" and proxy.startswith("http"):
            return httpx.AsyncClient(timeout=provider.timeout_s, proxy=proxy)
        return httpx.AsyncClient(timeout=provider.timeout_s)

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "User-Agent": "learning-harness/0.1"}
        key = self.p.resolved_api_key
        if key:
            if not api_key_header_safe(key):
                # 非 ASCII 密钥进不了 HTTP 头; 给人话提示, 不抛 UnicodeEncodeError
                raise errors.MODEL_AUTH_ERROR(
                    "API Key 含有非 ASCII 字符(常见于 Windows 粘贴带入不可见字符、"
                    "中文输入法全角字符), 无法放进 Authorization 头。"
                    "请重新运行 learning-harness setup, 只粘贴纯英文数字的 Key 本体")
            h["Authorization"] = f"Bearer {key}"
        return h

    def _body(self, messages: list[dict], overrides: dict | None = None) -> dict:
        caps = self.p.capabilities
        body: dict = {"model": self.p.model_name, "messages": messages, "stream": False}
        candidates = {"temperature": self.p.temperature, "max_tokens": self.p.max_tokens,
                      "top_p": 1.0}
        candidates.update(overrides or {})
        for k, v in candidates.items():  # MOD-007: 白名单 ∩ 能力集
            if k in self.p.param_whitelist and k not in caps.incompatible_params \
                    and (caps.supported_params is None or k in caps.supported_params):
                body[k] = v
        # thinking 是用户在配置里显式选择的开关, 不受旧配置 param_whitelist 限制
        # (旧 config.json 的白名单里没有它); 仍尊重能力集声明的不兼容/支持列表。
        thinking = self.p.thinking_param()
        if thinking is not None and "thinking" not in caps.incompatible_params \
                and (caps.supported_params is None or "thinking" in caps.supported_params):
            body["thinking"] = thinking
        return body

    @staticmethod
    def server_message(resp) -> str:
        """错误响应里的一段服务端说明(≤120 字符)。免费渠道常用 429 同时表示"限速"和"额度用完",
        只有读说明才分得清。"""
        try:
            v = resp.json()
        except ValueError:
            return " ".join((resp.text or "").split())[:120]
        err = v.get("error") if isinstance(v, dict) else None
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("msg") or ""
        else:
            msg = err if isinstance(err, str) else ""
        if not msg and isinstance(v, dict):
            msg = v.get("message") or v.get("detail") or ""
        return " ".join(str(msg).split())[:120]

    def _safe_server_message(self, resp) -> str:
        msg = self.server_message(resp)
        key = self.p.resolved_api_key
        return msg.replace(key, "***") if key else msg      # 万一服务端回显了密钥

    @staticmethod
    def classify_status(status: int, server: str = "") -> errors.HarnessError:
        shown = f": {server}" if server else ""
        if status in (401, 403):
            return errors.MODEL_AUTH_ERROR(
                f"HTTP {status} (认证/权限被拒){shown} —— 检查密钥是否正确、是否过期; "
                "可重新运行 learning-harness setup")
        if status == 402:
            _notify_quota()
            return errors.MODEL_QUOTA_EXHAUSTED(
                f"HTTP 402 (余额不足){shown} —— 免费档也需账户有余额; 充值或换渠道")
        if status == 429:
            if QUOTA_WORDS.search(server):
                return errors.MODEL_QUOTA_EXHAUSTED(
                    f"HTTP 429 额度不足{shown} —— 重试没有用。换一个免费渠道"
                    "(learning-harness setup --preset openrouter 或 modelscope), 或到渠道官网查看额度。")
            return errors.MODEL_RATE_LIMIT(
                f"HTTP 429 (限速){shown} —— 免费额度按时间窗限速, 稍等一分钟再试。")
        if status >= 500:
            return errors.MODEL_UNAVAILABLE(f"HTTP {status} (服务端错误){shown}")
        return errors.MODEL_BAD_RESPONSE(f"HTTP {status}{shown}")

    async def chat(self, messages: list[dict], overrides: dict | None = None) -> dict:
        """返回 {content, usage, model, latency_ms}。失败抛 HarnessError 子类。

        A3(2026-12-13): 思考型模型适配 —— ①剥离 content 前缀的 <think>…</think>;
        ②finish_reason=length 且正文为空时自动把 max_tokens 加倍重试一次
        (实测火山 v4.1-flash: 思考吃满 3000t 导致空回答)。"""
        attempts = 2
        boost = 1
        last: dict | None = None
        for attempt in range(attempts):
            body = self._body(messages, overrides)
            if boost > 1:
                body["max_tokens"] = min(int(self.p.max_tokens or 4096) * boost, 32000)
            start = time.monotonic()
            try:
                resp = await self.client.post(self.p.endpoint, headers=self._headers(), json=body)
            except httpx.TimeoutException as e:
                raise errors.MODEL_TIMEOUT(f"请求超时({self.p.timeout_s}s): {type(e).__name__}") from e
            except httpx.HTTPError as e:
                raise errors.MODEL_UNAVAILABLE(f"网络错误: {type(e).__name__}") from e
            latency = int((time.monotonic() - start) * 1000)
            if resp.status_code != 200:
                server = self._safe_server_message(resp)
                err = self.classify_status(resp.status_code, server)
                if resp.status_code in (400, 404, 422):  # 参数/模型类错误: 保留一段安全的服务端说明
                    err.details = {"server_message": server}
                raise err
            try:
                v = resp.json()
            except ValueError as e:
                raise errors.MODEL_BAD_RESPONSE("响应不是 JSON") from e
            choices = v.get("choices") or []
            if not choices or not isinstance((choices[0] or {}).get("message"), dict):
                raise errors.MODEL_BAD_RESPONSE("响应缺少 choices[0].message")
            msg = choices[0]["message"] or {}
            content = msg.get("content")
            if not isinstance(content, str):
                raise errors.MODEL_BAD_RESPONSE("响应 content 为空或不是文本")
            # 思考型模型: <think>…</think> 前缀剥离(Qwen3 等把思考内联在 content 里)
            stripped = re.sub(r"(?s)^<think>.*?</think>\s*", "", content)
            if stripped != content:
                content = stripped
            last = {"content": content, "usage": _usage_of(v),
                    "model": v.get("model", self.p.model_name), "latency_ms": latency}
            # finish_reason=length 且正文空 = 思考吃满了预算 → 加倍重试一次
            if choices[0].get("finish_reason") == "length" and not content.strip() and attempt == 0:
                boost = 2
                continue
            return last
        return last  # pragma: no cover

    async def chat_stream(self, messages: list[dict], overrides: dict | None = None):
        """A2 流式: 走 SSEStream(MOD-008) 逐块 yield {"delta": 文本}; 结束 yield 汇总。
        断流时 stream.complete=False —— 调用方按已收内容处理, 不伪装成完整响应。"""
        from .sse import SSEStream
        stream = SSEStream(self.p, messages, overrides)
        start = time.monotonic()
        async for delta in stream:
            yield {"delta": delta}
        yield {"content": stream.content, "usage": stream.usage or {},
               "model": self.p.model_name,
               "latency_ms": int((time.monotonic() - start) * 1000),
               "complete": stream.complete}

    async def probe_chat(self) -> dict:
        """极小的一次真实对话探测。"能列出模型"不等于"能对话"(额度用完时前者照样成功)。
        只看 HTTP 是否 200 —— 推理类模型在很小的 max_tokens 下可能返回空内容, 那不代表不可用。"""
        start = time.monotonic()
        try:
            resp = await self.client.post(
                self.p.endpoint, headers=self._headers(),
                json=self._body([{"role": "user", "content": "ping"}], {"max_tokens": 8}))
        except errors.HarnessError as e:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error": e.message_safe}
        except httpx.TimeoutException:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error": "探测请求超时"}
        except httpx.HTTPError as e:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error": f"网络错误: {type(e).__name__}"}
        latency = int((time.monotonic() - start) * 1000)
        if resp.status_code == 200:
            return {"ok": True, "latency_ms": latency}
        return {"ok": False, "latency_ms": latency,
                "error": self.classify_status(resp.status_code, self._safe_server_message(resp)).message_safe}

    async def test_connection(self) -> dict:
        """MOD-005 连接测试: 返回 成功/失败、耗时、错误类别(不含密钥)。"""
        start = time.monotonic()
        try:
            resp = await self.client.get(self.p.base_url + "/models", headers=self._headers())
            latency = int((time.monotonic() - start) * 1000)
            if resp.status_code == 200:
                return {"ok": True, "latency_ms": latency, "detail": "HTTP 200"}
            # 部分渠道(如 Ark 套餐接口)不开放 /models, 返回 401/404 但聊天
            # 完全可用; 用最小聊天探测兜底, 避免 doctor/网页误报认证失败
            # (2026-12-20 Ark deepseek-v4-flash 真机实测)。
            probe = await self.probe_chat()
            if probe.get("ok"):
                return {"ok": True, "latency_ms": probe["latency_ms"],
                        "detail": "chat probe HTTP 200 (/models unavailable)"}
            return {"ok": False, "latency_ms": latency,
                    "error_code": self.classify_status(resp.status_code).code}
        except errors.HarnessError as e:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error_code": e.code, "detail": e.message_safe}
        except httpx.TimeoutException:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error_code": "MODEL_TIMEOUT"}
        except httpx.HTTPError as e:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error_code": "MODEL_UNAVAILABLE", "detail": type(e).__name__}
