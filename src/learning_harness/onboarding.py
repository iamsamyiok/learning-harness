# -*- coding: utf-8 -*-
"""onboarding — 首次配置三步状态 + 连通测试结果人话化(差距项4)。

纯判断函数, 不写配置、不联网、不回显 Key:
- onboarding_status(cfg): 选渠道 / 填 Key / 选工作文件夹三步是否完成,
  以及下一步该做什么(人话)。cfg 可为 HarnessConfig、其 redacted() dict,
  或 /api/settings 的响应 dict(带 has_api_key / workspace_effective);
  None 表示什么都还没配。
- humanize_connection_result(result): 把 test_connection()/probe_chat()
  的结果({ok, latency_ms, error_code/detail/error})翻成人话标题+提示。
  原始 detail/error 不原样回显(可能含英文技术细节), 只按错误码/关键词归类。

口径:
- 选渠道完成 = 有执行模型且接口地址(http/https)+模型名都填了;
- 填 Key 完成 = 执行模型的 Key 能解析出来且字符合法(只报有无, 不报内容);
- 选工作文件夹完成 = workspace_root 显式填了且不是一个文件。
  没填时即使有默认当前目录也不算完成——向导要让用户明确选一次。
  文件夹还不存在不算未完成: 保存设置/启动时会自动创建, detail 里说明。
"""
from __future__ import annotations

import os
from pathlib import Path

from .core.config import PRESETS, api_key_header_safe, sanitize_api_key

_STEP_TITLES = {
    "channel": "选一家模型",
    "api_key": "填你的 Key",
    "workspace": "选工作文件夹",
}


def _get(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _executor(cfg):
    """执行模型: 优先 role=executor, 否则第一个; cfg 对象/dict 通吃。"""
    if cfg is None:
        return None
    executor_fn = getattr(cfg, "executor", None)
    if callable(executor_fn):
        try:
            return executor_fn()
        except Exception:
            pass
    providers = _get(cfg, "providers") or []
    if isinstance(providers, dict):
        providers = [providers]
    elif not isinstance(providers, (list, tuple)):
        providers = []  # 畸形形态按没配处理, 不崩状态页
    for p in providers:
        if _get(p, "role") == "executor":
            return p
    return providers[0] if providers else None


def _channel_label(provider) -> str:
    pid = str(_get(provider, "id") or "")
    if pid in PRESETS:
        return PRESETS[pid]["label"]
    model = str(_get(provider, "model_name") or "").strip()
    return f"自己填的模型（{model}）" if model else "自己填的模型"


def _key_state(cfg, provider, has_api_key) -> tuple[bool, str, str]:
    """返回 (完成, state, detail)。永不返回 Key 内容。"""
    if provider is None:
        return False, "todo", "先选一家模型，再填它对应的 Key。"
    if has_api_key is None:
        has_api_key = _get(cfg, "has_api_key")
    if has_api_key is not None:
        if has_api_key:
            return True, "done", "Key 已经填好了（只保存在你电脑上，不会显示出来）。"
        return False, "todo", "还没填 Key，填好保存就能用了。"
    # cfg 对象: resolved_api_key 读环境变量/keys.env 装入的值
    raw = _get(provider, "resolved_api_key")
    if raw is None:
        # dict 形态: api_key 只可能是空或脱敏占位, 真值走 api_key_env 指向的环境变量
        raw = _get(provider, "api_key") or ""
        if raw == "***REDACTED***":
            raw = ""
        if not raw:
            env_name = str(_get(provider, "api_key_env") or "")
            raw = os.environ.get(env_name, "") if env_name else ""
    key = sanitize_api_key(str(raw or ""))
    if not key:
        return False, "todo", "还没填 Key，填好保存就能用了。"
    if not api_key_header_safe(key):
        return False, "needs_fix", "这个 Key 里有奇怪字符，多半是复制时带进了中文或空格，请只粘贴 Key 本体。"
    return True, "done", "Key 已经填好了（只保存在你电脑上，不会显示出来）。"


def _workspace_state(cfg) -> tuple[bool, str, str, str]:
    """返回 (完成, state, detail, 显式选的路径)。"""
    root = str(_get(cfg, "workspace_root") or "").strip()
    if not root:
        effective = str(_get(cfg, "workspace_effective") or "").strip()
        detail = "还没选。它只会在你选的文件夹里干活，文件夹外碰不了。"
        if effective:
            detail += f"现在先用的是 {effective}。"
        return False, "todo", detail, ""
    path = Path(root).expanduser()
    if path.exists() and not path.is_dir():
        return False, "needs_fix", f"{root} 是个文件，不是文件夹，换一个文件夹路径。", root
    if not path.exists():
        return True, "done", f"工作文件夹选好了：{root}（还不存在，保存时会自动创建）。", root
    if not os.access(path, os.R_OK | os.W_OK):
        return False, "needs_fix", f"{root} 读不了或写不了，换一个你能正常使用的文件夹。", root
    return True, "done", f"工作文件夹选好了：{root}。它只在这个文件夹里干活。", root


def onboarding_status(cfg=None, *, has_api_key: bool | None = None) -> dict:
    """首次配置三步状态。has_api_key 可由调用方显式传入(覆盖自动判断)。"""
    provider = _executor(cfg)
    base_url = str(_get(provider, "base_url") or "").strip() if provider else ""
    model = str(_get(provider, "model_name") or "").strip() if provider else ""
    channel_done = bool(provider and model
                        and base_url.startswith(("http://", "https://")))
    if channel_done:
        channel_state, channel_detail = "done", f"已经选好：{_channel_label(provider)}。"
    elif provider and (base_url or model):
        channel_state = "needs_fix"
        channel_detail = "模型还没填完整：接口地址要以 http:// 或 https:// 开头，模型名也要填。"
    else:
        channel_state = "todo"
        channel_detail = "还没选模型。新手选带免费额度的就行，不用自己填地址。"

    key_done, key_state, key_detail = _key_state(cfg, provider, has_api_key)
    if not channel_done and key_done:
        # Key 有了但渠道没填完整, 不能算能用; 当前步仍是选渠道
        key_detail = "Key 已经有了，但模型还没选完整，先把上一步补好。"
    ws_done, ws_state, ws_detail, ws_root = _workspace_state(cfg)

    raw_steps = [
        ("channel", channel_done, channel_state, channel_detail),
        ("api_key", key_done, key_state, key_detail),
        ("workspace", ws_done, ws_state, ws_detail),
    ]
    steps = [{
        "id": key, "key": key,
        "title": _STEP_TITLES[key], "label": _STEP_TITLES[key],
        "done": done, "completed": done,
        "state": state, "detail": detail,
    } for key, done, state, detail in raw_steps]
    completed = sum(1 for s in steps if s["done"])
    current = next((s for s in steps if not s["done"]), None)
    ready = current is None

    pid = str(_get(provider, "id") or "") if provider else ""
    key_hint = PRESETS.get(pid, {}).get("key_hint", "")
    if ready:
        next_hint = "都准备好了，可以开始让它干活了。"
    elif current["id"] == "channel":
        next_hint = ("先选一家模型：新手选带免费额度的就行，"
                     "选好后下一步填 Key。" if current["state"] == "todo"
                     else "把模型填完整：接口地址以 http:// 或 https:// 开头，模型名别空着。")
    elif current["id"] == "api_key":
        if current["state"] == "needs_fix":
            next_hint = "Key 里有奇怪字符，请删掉重粘，只粘贴 Key 本体，不要带中文和空格。"
        else:
            next_hint = "把 Key 粘贴进来再保存。"
            if key_hint:
                next_hint += f"Key 在这里拿：{key_hint}。"
    else:
        next_hint = ("最后选一个工作文件夹：它只在这个文件夹里读写文件、干活，"
                     "文件夹外碰不了。填好保存就行，不存在会自动创建。"
                     if current["state"] == "todo" else current["detail"])

    return {
        "ready": ready,
        "completed_count": completed,
        "total_steps": len(steps),
        "progress_label": f"已完成 {completed}/{len(steps)} 步",
        "current_step": current["id"] if current else None,
        "next_step": current["id"] if current else None,
        "next_step_title": current["title"] if current else None,
        "next_hint": next_hint,
        "steps": steps,
        "channel_label": _channel_label(provider) if provider else None,
        "model_name": model or None,
        "has_api_key": key_done,
        "workspace_root": ws_root or None,
    }


# 别名: 父级集成时按 setup 语义取用也可
setup_status = onboarding_status


# ── 连通测试结果人话化 ──
_FAILURES = {
    "MODEL_AUTH_ERROR": (
        "连不上：Key 可能不对",
        "模型渠道拒绝了这次请求，多半是 Key 填错或过期了。检查一下 Key，或重新填一个。"),
    "MODEL_QUOTA_EXHAUSTED": (
        "连不上：额度或余额用完了",
        "这个渠道的额度/余额用完了，重试也没用。换一个免费渠道，或到渠道官网看看额度。"),
    "MODEL_RATE_LIMIT": (
        "连不上：请求太频繁",
        "被渠道限速了。稍等一分钟再试。"),
    "MODEL_TIMEOUT": (
        "连不上：等太久没回应",
        "网络或渠道太慢。检查一下网络，稍后再试一次。"),
    "MODEL_UNAVAILABLE": (
        "连不上模型渠道",
        "可能是网络不通，或渠道那边暂时出问题。检查网络后稍后再试，或换一家模型。"),
    "MODEL_BAD_RESPONSE": (
        "连上了，但回答不对劲",
        "多半是模型名写错、模型已下线，或接口地址不对。检查一下模型名和地址。"),
    "MODEL_EMPTY_RESPONSE": (
        "连上了，但模型没回答",
        "它可能想太久把额度用完了。再试一次；还不行就在设置里把思考模式改成「不用想，直接答」。"),
}
_GENERIC_FAILURE = (
    "连不上模型",
    "检查一下接口地址和 Key，再试一次；还不行就下载日志包贴给 Muse 排查。")

# probe_chat 只有 error 人话文本、没有 error_code 时按关键词归类
_KEYWORD_CODES = (
    (("401", "403", "auth", "unauthorized", "key 不对", "key不对", "拒绝"), "MODEL_AUTH_ERROR"),
    (("402", "quota", "balance", "insufficient", "额度", "余额"), "MODEL_QUOTA_EXHAUSTED"),
    (("429", "rate limit", "限速", "太频繁"), "MODEL_RATE_LIMIT"),
    (("timeout", "timed out", "超时"), "MODEL_TIMEOUT"),
    (("404", "找不到这个模型", "模型名"), "MODEL_BAD_RESPONSE"),
    (("network", "connect", "网络错误", "连不上"), "MODEL_UNAVAILABLE"),
)


def _latency_label(latency_ms) -> str | None:
    if (isinstance(latency_ms, bool)
            or not isinstance(latency_ms, (int, float))
            or latency_ms != latency_ms
            or latency_ms in (float("inf"), float("-inf"))):
        return None
    ms = max(0, int(latency_ms))
    if ms < 1000:
        return f"用了 {ms} 毫秒"
    return f"用了 {ms / 1000:.1f} 秒"


def humanize_connection_result(result) -> dict:
    """test_connection()/probe_chat() 结果 → 人话。result 为 None 表示还没测。"""
    if result is None:
        return {"ok": None, "state": "not_tested", "title": "还没测试",
                "message": "还没测过能不能连上模型。点「试一下能不能连上模型」测一次。",
                "hint": "填好 Key 后测一次，确认能连上再开始用。",
                "latency_ms": None, "latency_label": None, "error_code": None}
    if isinstance(result, bool):
        result = {"ok": result}
    if not isinstance(result, dict):
        result = {"ok": False, "error": str(result)}
    latency = result.get("latency_ms")
    latency_ms = (max(0, int(latency)) if isinstance(latency, (int, float))
                  and not isinstance(latency, bool)
                  and latency == latency
                  and latency not in (float("inf"), float("-inf"))
                  else None)
    label = _latency_label(latency_ms)
    if result.get("ok"):
        detail = str(result.get("detail") or "")
        # 只透传已知的成功人话(如渠道不开放模型列表的说明), 其余不回显
        message = detail if detail.startswith("能连上") else "能连上模型，可以开始用了。"
        if label:
            message += f"（{label}）"
        return {"ok": True, "state": "ok", "title": "能连上模型",
                "message": message, "hint": "可以开始让它干活了。",
                "latency_ms": latency_ms, "latency_label": label,
                "error_code": None}
    code = str(result.get("error_code") or "").strip().upper() or None
    if code not in _FAILURES:
        text = f"{result.get('error') or ''} {result.get('detail') or ''}".lower()
        code = next((c for words, c in _KEYWORD_CODES
                     if any(w in text for w in words)), None)
    title, hint = _FAILURES.get(code or "", _GENERIC_FAILURE)
    message = hint + (f"（{label}）" if label else "")
    return {"ok": False, "state": "failed", "title": title,
            "message": message, "hint": hint,
            "latency_ms": latency_ms, "latency_label": label,
            "error_code": code}


def connection_result_label(result) -> str:
    """一句话版: 直接塞进状态栏文本。"""
    human = humanize_connection_result(result)
    return human["message"] if human["ok"] else f"{human['title']}。{human['hint']}"
