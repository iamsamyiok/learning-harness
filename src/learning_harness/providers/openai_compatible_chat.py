# -*- coding: utf-8 -*-
"""OpenAI-compatible Chat Completions 适配器(§10)。

- 只用 messages, stream=false; 不依赖供应商原生 tool_calls —— 行动协议由 harness 自己解析。
- usage 由服务端返回; 缺失字段标记 "unknown", 不用估算值冒充。
- 密钥只出现在 Authorization 头里; 错误消息里永远不含密钥。
"""
from __future__ import annotations

import asyncio
import json
import re
import time

import httpx

from ..core import errors
from ..core.config import ProviderConfig, api_key_header_safe

UNKNOWN = "unknown"

QUOTA_WORDS = re.compile(r"balance|quota|insufficient|credit|exhaust|额度|余额|欠费", re.I)


class FailoverChatProvider:
    """A1(2026-12-13): 多渠道故障转移 —— providers 按顺序逐个试, 遇到渠道级错误
    (限速/额度/不可用/认证/超时/坏响应/空回答)自动换下一个。

    2026-12-30 闭环补强(用户下令 PDCA 整改):
    - 认证错误也换渠道: 首选渠道 Key 过期而备用渠道完好时, 旧行为直接
      报错让用户修 Key, 备用渠道形同虚设。全部渠道都认证失败时才报
      「检查 Key」的人话汇总。
    - 换渠道用户可感知: on_switch(from_id, to_id, code) 回调, 编排层
      转成 model.failover 事件与阶段行; attempts 记录每次尝试供审计。
    - 总预算封顶: 此前每渠道各吃满 timeout_s(90s), 三渠道全超时 =
      挂死 270s。现总预算默认 120s(单轮上限), 每渠道只分到剩余
      预算的一份, 限速秒失败时后面渠道拿到更多。"""

    def __init__(self, provider_configs, provider_factory=None,
                 total_budget_s: float = 120.0, on_switch=None,
                 route_stats=None):
        self.configs = list(provider_configs)
        self._factory = provider_factory or (lambda pc: ChatProvider(pc))
        self._providers: list = []
        self.last_used = ""
        self.total_budget_s = max(10.0, float(total_budget_s or 120.0))
        self.on_switch = on_switch
        self.attempts: list[dict] = []
        # 路由成功率自学习(2026-12-30 借 freehand-rs 路由池): 统计跨任务
        # 持久化, 空响应/限速渠道不再每轮被首选白等。None=静态顺序(旧行为)。
        self.route_stats = route_stats
        self.route_skipped: list[dict] = []
        self.complexity: float = 0.0   # 编排层按任务复杂度注入, 强力轮换排序用

    def _order(self) -> list[int]:
        if self.route_stats is None:
            return list(range(len(self.configs)))
        order, skipped = self.route_stats.order(self.configs, self.complexity)
        self.route_skipped = skipped
        if not order:
            ids = "、".join(s["id"] for s in skipped)
            raise errors.MODEL_QUOTA_EXHAUSTED(
                f"配置的模型渠道今天都达到日预算上限了({ids})。"
                "明天自动恢复; 也可以去「设置」里调大日预算或加一个渠道。")
        return order

    def _record(self, i: int, ok: bool, code: str = "") -> None:
        if self.route_stats is not None:
            try:
                self.route_stats.record(self.configs[i].id, ok, code)
            except Exception:
                pass            # 统计失败不能拖垮模型调用本身

    def _get(self, i: int):
        while len(self._providers) <= i:
            self._providers.append(None)
        if self._providers[i] is None:
            self._providers[i] = self._factory(self.configs[i])
        return self._providers[i]

    def _attempt_overrides(self, overrides, deadline: float,
                           remaining_channels: int) -> dict:
        ov = dict(overrides or {})
        remaining = deadline - time.monotonic()
        # 本渠道最多吃剩余预算的 1/剩余渠道数(至少 15s, 不超过剩余):
        # 首渠道挂死超时后, 后面渠道仍有预算真跑一轮。
        share = max(15.0, remaining / max(1, remaining_channels))
        cap = min(remaining, share) if remaining_channels > 1 else remaining
        existing = ov.get("timeout_s")
        ov["timeout_s"] = min(float(existing), cap) if existing else cap
        return ov

    def _notify_switch(self, from_id: str, to_id: str, code: str) -> None:
        self.attempts.append({"from": from_id, "to": to_id, "code": code})
        if self.on_switch:
            try:
                self.on_switch(from_id, to_id, code)
            except Exception:
                pass  # 可见性回调失败不能拖垮换渠道本身

    def _all_failed(self, errs: list[tuple[str, Exception]]) -> Exception:
        last_id, last_err = errs[-1]
        tried = "、".join(f"{cid}({getattr(e, 'code', 'ERROR')})"
                           for cid, e in errs)
        if all(getattr(e, "code", "") == "MODEL_AUTH_ERROR" for _, e in errs):
            err = errors.MODEL_AUTH_ERROR(
                f"配置的 {len(errs)} 个模型渠道都拒绝了请求(多半是 Key "
                f"不对或过期): {tried}。去「设置」里逐个检查 Key。")
            err.details = {"failover_attempts": [c for c, _ in errs]}
            return err
        err = type(last_err)(
            f"配置的 {len(errs)} 个模型渠道都失败了: {tried}。"
            f"最后一个渠道的提示: {getattr(last_err, 'message_safe', last_err)}")
        err.details = {"failover_attempts": [c for c, _ in errs]}
        return err

    async def chat(self, messages: list[dict], overrides: dict | None = None) -> dict:
        errs: list[tuple[str, Exception]] = []
        deadline = time.monotonic() + self.total_budget_s
        order = self._order()
        for pos, i in enumerate(order):
            if errs and time.monotonic() >= deadline:
                break
            p = self._get(i)
            try:
                ov = self._attempt_overrides(overrides, deadline,
                                             len(order) - pos)
                # 空响应自愈与换渠道分工(短板①): 非末渠道只同渠道
                # 重试 1 次就换渠道, 末渠道给满 2 次(压缩上下文),
                # 单渠道配置走 ChatProvider 默认同样给满。
                ov.setdefault("empty_retries",
                              2 if pos + 1 == len(order) else 1)
                result = await p.chat(messages, ov)
                self.last_used = self.configs[i].id
                self._record(i, True)
                return result
            except errors.HarnessError as e:
                self._record(i, False, getattr(e, "code", ""))
                errs.append((self.configs[i].id, e))
                if pos + 1 < len(order):
                    self._notify_switch(self.configs[i].id,
                                        self.configs[order[pos + 1]].id,
                                        getattr(e, "code", ""))
                continue
        if errs:
            raise self._all_failed(errs)
        raise errors.MODEL_UNAVAILABLE("无可用渠道")

    async def chat_stream(self, messages: list[dict], overrides: dict | None = None):
        """流式故障转移: 首个片段发出前失败可换渠道; 已发出片段后失败不重放
        (用户已看到半截, 换渠道重来会拼出两段不相干内容)。此前 __getattr__
        只代理首选渠道, 流式模式下故障转移形同虚设。"""
        errs: list[tuple[str, Exception]] = []
        order = self._order()
        for pos, i in enumerate(order):
            p = self._get(i)
            emitted = False
            buf: list[str] = []
            zero_output_break = False
            try:
                async for chunk in p.chat_stream(messages, overrides):
                    if "delta" in chunk:
                        emitted = True
                        buf.append(str(chunk["delta"]))
                    if chunk.get("complete") is False:
                        self._record(i, False,
                                     str(chunk.get("error_code")
                                         or "MODEL_BAD_RESPONSE"))
                        if str(chunk.get("content") or "").strip() or buf:
                            # 断流半截: 把部分内容交回上层断点续答,
                            # 不丢弃、不伪装完整
                            yield chunk
                            return
                        # 零输出断流: 当渠道失败, 继续换下一渠道
                        errs.append((self.configs[i].id,
                                     errors.MODEL_UNAVAILABLE(
                                         "流式回复中途断了且无已生成内容")))
                        if pos + 1 < len(order):
                            self._notify_switch(
                                self.configs[i].id,
                                self.configs[order[pos + 1]].id,
                                "MODEL_UNAVAILABLE")
                        zero_output_break = True
                        break
                    yield chunk
                if zero_output_break:
                    continue
                self.last_used = self.configs[i].id
                self._record(i, True)
                return
            except errors.HarnessError as e:
                self._record(i, False, getattr(e, "code", ""))
                if emitted:
                    # 已发出半截后断流: 不再整段丢弃报错, 把已生成
                    # 部分作为 partial 汇总交回, 上层续答/兜底输出
                    yield {"content": "".join(buf), "usage": {},
                           "model": self.configs[i].model_name,
                           "latency_ms": 0, "complete": False,
                           "partial": True, "error_code": e.code}
                    return
                errs.append((self.configs[i].id, e))
                if pos + 1 < len(order):
                    self._notify_switch(self.configs[i].id,
                                        self.configs[order[pos + 1]].id,
                                        getattr(e, "code", ""))
                continue
        if errs:
            raise self._all_failed(errs)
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
        # 本渠道实测出现过思考占满空回答 → 之后每次直接关思考, 不再先等一轮空转
        self._thinking_empty_seen = False
        self._thinking_unsupported = False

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
            return httpx.AsyncClient(timeout=provider.timeout_s, proxy=proxy,
                                     trust_env=False)
        # auto: 代理只取 *_PROXY 显式传入 + trust_env=False。httpx 默认
        # trust_env 解析 NO_PROXY 时 [::1] 写法直接抛 InvalidURL 崩任务
        # (2026-12-30 故障扩样实测, web 工具 12-21 已同法修复)
        import os
        env_proxy = next((os.environ[k] for k in
                          ("HTTPS_PROXY", "https_proxy", "ALL_PROXY",
                           "all_proxy", "HTTP_PROXY", "http_proxy")
                          if os.environ.get(k)), None)
        if env_proxy:
            return httpx.AsyncClient(timeout=provider.timeout_s,
                                     proxy=env_proxy, trust_env=False)
        return httpx.AsyncClient(timeout=provider.timeout_s, trust_env=False)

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
        if overrides and overrides.get("thinking") in ("disabled", "enabled"):
            body["thinking"] = {"type": overrides["thinking"]}
            return body
        thinking = self.p.thinking_param()
        if thinking is not None and "thinking" not in caps.incompatible_params \
                and (caps.supported_params is None or "thinking" in caps.supported_params):
            body["thinking"] = thinking
        return body

    @staticmethod
    def server_message(resp) -> str:
        """错误响应里的一段服务端说明(≤500 字符, 只供分类不展示给用户)。
        免费渠道常用 429 同时表示"限速"和"额度用完", 只有读说明才分得清;
        Gemini 的 retry 提示在 120 字符之后, 截太短会误判额度耗尽。"""
        try:
            v = resp.json()
        except ValueError:
            return " ".join((resp.text or "").split())[:500]
        err = v.get("error") if isinstance(v, dict) else None
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("msg") or ""
        else:
            msg = err if isinstance(err, str) else ""
        if not msg and isinstance(v, dict):
            msg = v.get("message") or v.get("detail") or ""
        return " ".join(str(msg).split())[:500]

    def _safe_server_message(self, resp) -> str:
        msg = self.server_message(resp)
        key = self.p.resolved_api_key
        return msg.replace(key, "***") if key else msg      # 万一服务端回显了密钥

    @staticmethod
    def classify_status(status: int, server: str = "") -> errors.HarnessError:
        # 0.14.0: 服务端英文技术细节不拼进给用户看的报错(只进日志 details),
        # 报错一律人话中文; server 仅用于区分 429 是限速还是额度用完。
        if status in (401, 403):
            return errors.MODEL_AUTH_ERROR(
                "模型渠道拒绝了这次请求, 多半是 Key 不对或过期了。"
                "去「设置」里检查一下 Key, 或重新填一个。")
        if status == 402:
            return errors.MODEL_QUOTA_EXHAUSTED(
                "模型账户余额不足。免费档也需要账户里有余额, 充值或换一个渠道试试。")
        if status == 429:
            # 每分钟限额也带 quota 字样(Gemini 免费档实测: "exceeded
            # your current quota ... Please retry in 12s"), 那是限速
            # 不是额度耗尽, 等一会儿重试有用, 不能判不可重试。
            if re.search(r"retry|per.?minute|rate.?limit|too many requests",
                         server, re.I):
                return errors.MODEL_RATE_LIMIT(
                    "请求太频繁, 被渠道限速了。稍等一分钟再试。")
            if QUOTA_WORDS.search(server):
                return errors.MODEL_QUOTA_EXHAUSTED(
                    "这个渠道的额度用完了, 重试也没用。换一个免费渠道, "
                    "或到渠道官网看看额度。")
            return errors.MODEL_RATE_LIMIT(
                "请求太频繁, 被渠道限速了。稍等一分钟再试。")
        if status >= 500:
            return errors.MODEL_UNAVAILABLE(
                "模型渠道那边暂时出问题了。稍等一会儿再试, 或换个模型。")
        if status == 404:
            err = errors.MODEL_BAD_RESPONSE(
                "找不到这个模型, 可能模型名字写错了, 或这个模型已经下线。"
                "去「设置」里换一个模型名试试。")
            err.retryable = False  # 模型名错重试没用, 别让用户白等
            return err
        err = errors.MODEL_BAD_RESPONSE(
            "模型渠道没接受这次请求。检查一下模型名和接口地址, 还不行就看日志排查。")
        err.retryable = False
        return err

    @staticmethod
    def _content_text(msg: dict) -> str:
        """归一化 content: 思考模型常返回 content=null + reasoning_content
        (Ark deepseek-v4-flash / Hy4-flash 实测: 思考占满 max_tokens 时正文为空);
        部分渠道返回分段列表。都转成文本, 空就是空, 由调用方降级重试。"""
        content = msg.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    parts.append(str(part.get("text") or part.get("content") or ""))
                elif isinstance(part, str):
                    parts.append(part)
            text = "".join(parts)
        elif isinstance(content, dict):
            text = str(content.get("text") or content.get("content") or "")
        else:
            text = ""
        return re.sub(r"(?s)^<think>.*?</think>\s*", "", text)

    @staticmethod
    def _compress_messages(messages: list[dict]) -> list[dict]:
        """空响应自愈的压缩上下文: 长消息只留头尾+错误行, 末尾加
        明确行动协议提醒。联网+文件合并类长上下文是空响应高发区
        (2026-12-30 实测 0/4), 原样重发大概率再空, 压缩后才有
        自愈机会。系统提示与目标不删, 只瘦身。"""
        err_re = re.compile(
            r"error|exception|traceback|failed|失败|错误|报错", re.I)
        out = []
        for m in messages:
            content = str(m.get("content") or "")
            if len(content) > 3000:
                errs = [ln for ln in content.splitlines()
                        if err_re.search(ln)][:20]
                content = (content[:1200] + "\n[…上下文已压缩…]\n"
                           + ("\n".join(errs) + "\n" if errs else "")
                           + content[-800:])
            out.append({**m, "content": content})
        out.append({"role": "user", "content":
                    "[framework] 上一次回复为空。请直接输出一个 JSON "
                    "行动对象(type=tool_call/final), 不要思考过程, "
                    "不要解释文字。"})
        return out

    async def chat(self, messages: list[dict], overrides: dict | None = None) -> dict:
        """返回 {content, usage, model, latency_ms}。失败抛 HarnessError 子类。

        空回答自愈(2026-12-30 短板①, 单渠道也要自愈不能直接失败):
        第 1 次空 → 关思考+加一倍额度重试; 第 2 次空 → 压缩上下文
        (长消息留头尾+错误行)+ temperature=0+行动协议提醒再试;
        空壳 choices/坏 JSON/坏 tool 参数同走有限重试。总尝试
        1+empty_retries(默认 2; 多渠道故障转移时非末渠道只给 1,
        早点换渠道, 末渠道给满)。全部尝试仍受 timeout_s 硬上限
        约束, 不重演 473 秒拖死; 本渠道出现过空回答后后续直接关思考。"""
        from ..core.logsys import log_event
        budget_s = max(5.0, float(self.p.timeout_s or 90))
        if (overrides or {}).get("timeout_s"):
            budget_s = min(budget_s, max(5.0, float(overrides["timeout_s"])))
        deadline = time.monotonic() + budget_s
        started_all = time.monotonic()
        # plan: (thinking_override 或 None, max_tokens 倍数, 压缩上下文?)
        first_thinking = None
        if self._thinking_empty_seen and not self._thinking_unsupported \
                and not (overrides or {}).get("thinking"):
            first_thinking = "disabled"
        try:
            empty_retries = max(0, min(3, int(
                (overrides or {}).get("empty_retries", 2))))
        except (TypeError, ValueError):
            empty_retries = 2
        plan: list[tuple[str | None, int, bool]] = [(first_thinking, 1, False)]
        attempt = 0
        empty_seen = 0
        last_bad: Exception | None = None

        def _queue_retry(already_off: bool) -> bool:
            """空/坏响应后排下一次自愈尝试; 额度用完返回 False。"""
            if empty_seen > empty_retries or len(plan) > empty_retries:
                return False
            if len(plan) == 1:
                nxt = None if (already_off
                               or self._thinking_unsupported) else "disabled"
                plan.append((nxt, 2, False))
            else:
                # 第二次自愈必须换打法: 压缩上下文+改参数, 不原样重发
                nxt = None if self._thinking_unsupported else "disabled"
                plan.append((nxt, 2, True))
            return True

        while attempt < len(plan):
            thinking, boost, compressed = plan[attempt]
            ov = dict(overrides or {})
            ov.pop("empty_retries", None)
            if thinking:
                ov["thinking"] = thinking
            if compressed:
                ov["temperature"] = 0
            send_messages = (self._compress_messages(messages)
                             if compressed else messages)
            body = self._body(send_messages, ov)
            if boost > 1:
                base = int((overrides or {}).get("max_tokens")
                           or self.p.max_tokens or 4096)
                body["max_tokens"] = min(base * boost, 32000)
            remaining = deadline - time.monotonic()
            if remaining < 3:
                break
            start = time.monotonic()
            try:
                resp = await asyncio.wait_for(
                    self.client.post(self.p.endpoint, headers=self._headers(),
                                     json=body, timeout=httpx.Timeout(remaining)),
                    timeout=remaining)
            except (httpx.TimeoutException, asyncio.TimeoutError) as e:
                waited = int(round(time.monotonic() - started_all))
                raise errors.MODEL_TIMEOUT(
                    f"等模型回复等了 {waited} 秒还没等到(上限 {int(budget_s)} 秒), "
                    "可能渠道太慢。稍等再试, 或换个模型。") from e
            except httpx.HTTPError as e:
                raise errors.MODEL_UNAVAILABLE("连不上模型渠道, 检查一下网络和接口地址。") from e
            latency = int((time.monotonic() - start) * 1000)
            if resp.status_code != 200:
                server = self._safe_server_message(resp)
                err = self.classify_status(resp.status_code, server)
                if resp.status_code in (400, 404, 422):
                    err.details = {"server_message": server}
                sent_thinking = "thinking" in body
                if sent_thinking and resp.status_code in (400, 422) \
                        and attempt + 1 < 3:
                    # 渠道不接受 thinking 参数: 去掉后重试一次, 并记住不再发送
                    self._thinking_unsupported = True
                    log_event("model", "WARN", "渠道不接受关思考参数, 去掉后重试",
                              code="THINKING_PARAM_REJECTED")
                    plan.append((None, boost, compressed))
                    attempt += 1
                    continue
                raise err
            try:
                v = resp.json()
            except ValueError as e:
                empty_seen += 1
                last_bad = errors.MODEL_BAD_RESPONSE(
                    "模型渠道返回的内容看不懂(不是正常格式), 多半是渠道"
                    "临时抖动。已自动重试, 还不行就换个模型。")
                if _queue_retry(False):
                    attempt += 1
                    continue
                last_bad.details = {"empty_attempts": attempt + 1,
                                    "self_healed": True}
                raise last_bad from e
            choices = v.get("choices") or []
            if not choices or not isinstance((choices[0] or {}).get("message"), dict):
                empty_seen += 1
                last_bad = errors.MODEL_BAD_RESPONSE(
                    "模型渠道返回了空壳响应(没有回答内容), 多半是渠道"
                    "临时抖动。已自动重试, 还不行就换个模型。")
                if _queue_retry(False):
                    attempt += 1
                    continue
                last_bad.details = {"empty_attempts": attempt + 1,
                                    "self_healed": True}
                raise last_bad
            msg = choices[0]["message"] or {}
            content = self._content_text(msg)
            if content.strip():
                return {"content": content, "usage": _usage_of(v),
                        "model": v.get("model", self.p.model_name),
                        "latency_ms": latency}
            # 原生 tool_calls 抢救(2026-12-30 故障扩样): 部分免费模型无视
            # 文本协议直接回原生 tool_calls 且 content 为空, 此前被当空回答
            # 反复重试并误报"想太久"。参数合法就转成行动协议 JSON 交上层
            # 校验(工具名/权限仍由 orchestrator 把关); 参数坏了按坏响应重试。
            tool_calls = msg.get("tool_calls") or []
            if tool_calls and isinstance(tool_calls[0], dict):
                fn = tool_calls[0].get("function") or {}
                name = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments")
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except ValueError:
                    args = None
                if name and isinstance(args, dict):
                    return {"content": json.dumps(
                                {"type": "tool_call", "name": name,
                                 "arguments": args}, ensure_ascii=False),
                            "usage": _usage_of(v),
                            "model": v.get("model", self.p.model_name),
                            "latency_ms": latency}
                empty_seen += 1
                last_bad = errors.MODEL_BAD_RESPONSE(
                    "模型想调用工具但参数格式坏了。已自动重试, 还不行就换个模型。")
                if _queue_retry(False):
                    attempt += 1
                    continue
                last_bad.details = {"empty_attempts": attempt + 1,
                                    "self_healed": True}
                raise last_bad
            reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
            # reasoning 抢救(2026-12-30 dl.new 真测): 部分免费模型
            # content 为空但 reasoning 里已写好行动 JSON, 原样重试
            # 三次仍空。只抢救可解析的行动对象(tool_call/final/
            # ask_user), 纯思考文本不冒充回答。
            for _start in (m.start() for m in
                           re.finditer(r"\{\s*\"type\"\s*:", reasoning)):
                _depth, _in_str, _esc, _end = 0, False, False, None
                for _i in range(_start, len(reasoning)):
                    _ch = reasoning[_i]
                    if _esc:
                        _esc = False
                    elif _ch == "\\" and _in_str:
                        _esc = True
                    elif _ch == '"':
                        _in_str = not _in_str
                    elif not _in_str and _ch == "{":
                        _depth += 1
                    elif not _in_str and _ch == "}":
                        _depth -= 1
                        if _depth == 0:
                            _end = _i + 1
                            break
                if _end is None:
                    continue
                try:
                    _obj = json.loads(reasoning[_start:_end])
                except ValueError:
                    continue
                if isinstance(_obj, dict) and _obj.get("type") in (
                        "tool_call", "final", "ask_user"):
                    return {"content": json.dumps(_obj, ensure_ascii=False),
                            "usage": _usage_of(v),
                            "model": v.get("model", self.p.model_name),
                            "latency_ms": latency}
            already_off = (body.get("thinking") or {}).get("type") == "disabled"
            log_event("model", "WARN",
                      f"模型返回空回答(第 {attempt + 1} 次), "
                      f"finish_reason={choices[0].get('finish_reason')}, "
                      f"思考内容 {len(reasoning)} 字"
                      + ("" if already_off else ", 立即关思考重试"),
                      code="MODEL_EMPTY_RESPONSE",
                      context={"model": self.p.model_name,
                               "max_tokens": body.get("max_tokens", "")})
            if reasoning or choices[0].get("finish_reason") == "length":
                self._thinking_empty_seen = True
            empty_seen += 1
            _queue_retry(already_off)
            attempt += 1
        err = errors.MODEL_EMPTY_RESPONSE(
            "模型这次没有给出回答(可能想太久, 把额度用完了)。已经自动"
            "关思考、压缩上下文重试过, 可以再发一次; 还不行就在「设置」"
            "里把思考模式改成「不用想, 直接答」或换个渠道。")
        err.details = {"empty_attempts": attempt, "self_healed": True}
        raise err

    async def chat_stream(self, messages: list[dict], overrides: dict | None = None):
        """A2 流式: 走 SSEStream(MOD-008) 逐块 yield {"delta": 文本}; 结束 yield 汇总。
        断流时 stream.complete=False —— 调用方按已收内容处理, 不伪装成完整响应。"""
        from .sse import SSEStream
        stream = SSEStream(self.p, messages, overrides, client=self.client)
        start = time.monotonic()
        try:
            async for delta in stream:
                yield {"delta": delta}
        except errors.HarnessError as e:
            if not stream.parts:
                raise  # 一个字都没出来: 照常报错, 上层可换渠道
            # 断流/超时但已有半截: 保留已生成内容交回上层断点续答,
            # 此前异常直接穿透, 半截内容随 stream 一起被丢弃
            yield {"content": stream.content, "usage": stream.usage or {},
                   "model": self.p.model_name,
                   "latency_ms": int((time.monotonic() - start) * 1000),
                   "complete": False, "partial": True,
                   "error_code": e.code}
            return
        if not stream.complete and not stream.parts:
            # 流结束无 [DONE] 且一个字没出: 报错让上层换渠道,
            # 不能以 partial 汇总挡住故障转移
            raise errors.MODEL_UNAVAILABLE(
                "模型流式回复中途断了且没有已生成内容。稍等再试, 或换个模型。")
        yield {"content": stream.content, "usage": stream.usage or {},
               "model": self.p.model_name,
               "latency_ms": int((time.monotonic() - start) * 1000),
               "complete": stream.complete,
               **({} if stream.complete else
                  {"partial": True, "error_code": "MODEL_UNAVAILABLE"})}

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
                return {"ok": True, "latency_ms": latency, "detail": "能连上"}
            # 部分渠道(如 Ark 套餐接口)不开放 /models, 返回 401/404 但聊天
            # 完全可用; 用最小聊天探测兜底, 避免 doctor/网页误报认证失败
            # (2026-12-20 Ark deepseek-v4-flash 真机实测)。
            probe = await self.probe_chat()
            if probe.get("ok"):
                return {"ok": True, "latency_ms": probe["latency_ms"],
                        "detail": "能连上(渠道不开放模型列表, 已用对话实测)"}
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
