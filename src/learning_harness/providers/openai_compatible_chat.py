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
from ..core.config import ProviderConfig

UNKNOWN = "unknown"
QUOTA_WORDS = re.compile(r"balance|quota|insufficient|credit|exhaust|额度|余额|欠费", re.I)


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
        return httpx.AsyncClient(timeout=provider.timeout_s)

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "User-Agent": "learning-harness/0.1"}
        key = self.p.resolved_api_key
        if key:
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
        """返回 {content, usage, model, latency_ms}。失败抛 HarnessError 子类。"""
        body = self._body(messages, overrides)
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
        content = (choices[0]["message"] or {}).get("content")
        if not isinstance(content, str):
            raise errors.MODEL_BAD_RESPONSE("响应 content 为空或不是文本")
        return {"content": content, "usage": _usage_of(v),
                "model": v.get("model", self.p.model_name), "latency_ms": latency}

    async def probe_chat(self) -> dict:
        """极小的一次真实对话探测。"能列出模型"不等于"能对话"(额度用完时前者照样成功)。
        只看 HTTP 是否 200 —— 推理类模型在很小的 max_tokens 下可能返回空内容, 那不代表不可用。"""
        start = time.monotonic()
        try:
            resp = await self.client.post(
                self.p.endpoint, headers=self._headers(),
                json=self._body([{"role": "user", "content": "ping"}], {"max_tokens": 8}))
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
            return {"ok": False, "latency_ms": latency,
                    "error_code": self.classify_status(resp.status_code).code}
        except httpx.TimeoutException:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error_code": "MODEL_TIMEOUT"}
        except httpx.HTTPError as e:
            return {"ok": False, "latency_ms": int((time.monotonic() - start) * 1000),
                    "error_code": "MODEL_UNAVAILABLE", "detail": type(e).__name__}
