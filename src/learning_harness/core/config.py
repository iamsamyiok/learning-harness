# -*- coding: utf-8 -*-
"""config — 配置加载、密钥文件、Provider 预设。

密钥纪律(MOD-001): 密钥只存在于环境变量或 ~/.learning-harness/keys.env,
配置文件里只记"密钥所在变量名"(api_key_env), 永不保存密钥本体。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from pydantic import BaseModel, Field, field_validator

from .fsutil import atomic_write_text, replace_with_retry
from .schema import ProviderCapabilities

APP_DIR_NAME = ".learning-harness"
CONFIG_VERSION = 1

# 免费档预设: 小白只需选一个渠道并粘贴 key
PRESETS: dict[str, dict] = {
    "modelscope": {
        "label": "ModelScope 魔搭(有免费额度)",
        "base_url": "https://api-inference.modelscope.cn/v1",
        "proxy": "direct",
        "model_name": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        "key_env": "MODELSCOPE_API_TOKEN",
        "key_hint": "modelscope.cn → 登录 → 头像/账号菜单 → 访问令牌(Access Token)",
        "thinking": "disabled",
        "thinking_note": "thinking=disabled 默认不用想直接答(更快, 不会想太久没回答); 想让它先想清楚可在设置里改",
    },
    "openrouter": {
        "label": "OpenRouter(免费模型池)",
        "base_url": "https://openrouter.ai/api/v1",
        "model_name": "nvidia/nemotron-3-ultra-550b-a55b:free",
        "key_env": "OPENROUTER_API_KEY",
        "key_hint": "openrouter.ai → 注册 → 右上角头像 → Keys → Create Key",
        "thinking": "disabled",
        "thinking_note": "thinking=disabled 默认不用想直接答(免费思考模型容易想太久没回答); 可在设置里改",
    },
    "groq": {
        "label": "Groq(免费, 速度快)",
        "base_url": "https://api.groq.com/openai/v1",
        "model_name": "qwen/qwen3.8-27b",
        "key_env": "GROQ_API_KEY",
        "key_hint": "console.groq.com → 登录 → API Keys → Create API Key",
        # Groq 拒绝 thinking 参数(400), 必须 auto 不发送; 实测 disabled 会白费一次调用
        "thinking": "auto",
        "thinking_note": "thinking=auto 不发送该参数(Groq 不接受 thinking 参数, 发了会报错重试)",
        "max_tokens": 8192,
    },
    "zai": {
        "label": "Z.AI GLM(免费 Flash)",
        "base_url": "https://api.z.ai/api/paas/v4",
        "model_name": "glm-4.7-flash",
        "key_env": "ZAI_API_KEY",
        "key_hint": "z.ai → 登录 → API Keys → 创建(免费 Flash; 高峰过载可改 glm-4.5-flash)",
        "thinking": "auto",
        "thinking_note": "thinking=auto 不发送该参数(渠道默认; 想太久没回答会自动改直接答)",
        "max_tokens": 8192,
    },
    "ark": {
        "label": "火山引擎 Agent Plan(付费, 深思考质量档)",
        "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
        "proxy": "direct",
        "model_name": "doubao-seed-2.1-turbo",
        "key_env": "ARK_API_KEY",
        "key_hint": "console.volcengine.com → Agent Plan → API Key(国内直连无需代理)",
        "thinking": "disabled",
        "thinking_note": "thinking=disabled 默认不用想直接答(实测深思考会想太久返回空回答); 想要深思考可在设置里改回",
    },
}


def app_dir() -> Path:
    env = os.environ.get("LEARNING_HARNESS_HOME")
    return Path(env).expanduser() if env else Path.home() / APP_DIR_NAME


def config_path() -> Path:
    return app_dir() / "config.json"


def keys_path() -> Path:
    override = os.environ.get("LEARNING_HARNESS_KEYS")
    return Path(override).expanduser() if override else app_dir() / "keys.env"


def default_data_dir() -> Path:
    return app_dir() / "data"


_DOMESTIC_NO_PROXY = ("modelscope.cn,api-inference.modelscope.cn,"
                      "siliconflow.cn,api.siliconflow.cn,"
                      "volces.com,ark.cn-beijing.volces.com,"
                      "bigmodel.cn,open.bigmodel.cn,"
                      "127.0.0.1,localhost")


def _ensure_no_proxy():
    """国内 API 直连不走代理(2026-12-13): 系统 proxy 会劫持所有出站连接,
    国内域名应直连。只在 NO_PROXY 未设置时 setdefault, 不覆盖用户已有配置。"""
    if not os.environ.get("NO_PROXY") and not os.environ.get("no_proxy"):
        os.environ["NO_PROXY"] = _DOMESTIC_NO_PROXY
        os.environ["no_proxy"] = _DOMESTIC_NO_PROXY


# Windows 粘贴/管道常给密钥带上不可见字符: UTF-8 BOM 被 cp1252/cp936 控制台
# 解码成 ï»¿、零宽字符、全角引号、Bearer 前缀、首尾引号。它们一旦进
# Authorization 头, httpx 只允许 ASCII, 直接 UnicodeEncodeError 崩溃
# (2026-12-19 Windows setup 实测)。清洗只去掉这些包装字符, 不改密钥本体。
_INVISIBLE = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060\u00ad\x00"), None)


def sanitize_api_key(value: str) -> str:
    """清洗粘贴带入的包装字符; 仍含非 ASCII 时原样返回, 由调用方报错提示。"""
    v = (value or "").translate(_INVISIBLE)
    # BOM 被单字节控制台解码后的形态 ï»¿ (U+00EF U+00BB U+00BF)
    v = v.replace("\u00ef\u00bb\u00bf", "")
    v = "".join(v.split())                       # 去掉所有空白(含全角空格/换行)
    v = v.strip("\"'“”‘’")
    if v.lower().startswith("bearer"):
        v = v[6:].lstrip(":").strip("\"'")
    return v


def api_key_header_safe(value: str) -> bool:
    """清洗后能否安全放进 Authorization 头(纯 ASCII 可见字符)。"""
    v = sanitize_api_key(value)
    return bool(v) and all(33 <= ord(c) <= 126 for c in v)


def write_key_env(name: str, value: str) -> Path:
    """把密钥写入本机 keys.env(权限 600)并装入当前进程环境。
    网页设置与 CLI setup 共用; 密钥永不进 config.json/响应/日志。"""
    path = keys_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        lines = [ln for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                 if not ln.strip().startswith(f"{name}=")]
    else:
        lines = ["# learning-harness 密钥文件 —— 含密钥, 不要分享、不要提交到任何仓库"]
    clean = sanitize_api_key(value)
    lines.append(f"{name}={clean}")
    # 原子写: 中途断电/被杀不留半截 keys.env(丢全部已存 Key)
    atomic_write_text(str(path), "\n".join(lines) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    os.environ[name] = clean
    return path


def load_keys_env() -> list[str]:
    """把 keys.env 里的 KEY=VALUE 装入环境变量(不覆盖已存在的真实环境变量)。
    返回 keys.env 提供的变量名列表——只返回名字, 永不返回值。"""
    _ensure_no_proxy()
    path = keys_path()
    if not path.is_file():
        return []
    loaded: list[str] = []
    # utf-8-sig: 记事本保存的 keys.env 常带 BOM, 否则首个变量名变成 \ufeffNAME
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip().translate(_INVISIBLE)
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        name, _, value = line.partition("=")
        name, value = name.strip().translate(_INVISIBLE), sanitize_api_key(value)
        if name and value:
            if name not in os.environ:
                os.environ[name] = value
            loaded.append(name)
    return loaded


def normalize_base_url(base_url: str) -> str:
    """Base URL 规范化(§10): 裸域名补 /v1; /v1、/v1/chat/completions、尾斜杠、
    自定义代理路径均归一为可直接拼接 /chat/completions 的形式。"""
    u = base_url.strip().rstrip("/")
    u = re.sub(r"/chat/completions/?$", "", u).rstrip("/")
    if not re.search(r"/v\d+$", u):
        parts = [p for p in u.replace("://", "/").split("/") if p]
        if len(parts) > 2:
            return u  # 自定义代理路径: 保留原样
        u = u + "/v1"
    return u.rstrip("/")


class ProviderConfig(BaseModel):
    id: str = "default"
    role: str = "executor"  # executor | reflector | evaluator
    base_url: str
    model_name: str
    api_key: str = ""       # 仅供测试直接注入; 日常使用请留空并配置 api_key_env
    api_key_env: str = ""   # 密钥所在环境变量名(推荐)
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout_s: int = 90  # 单次模型调用总预算(含空回答降级重试), 硬上限与提示一致
    param_whitelist: list[str] = Field(
        default_factory=lambda: ["temperature", "max_tokens", "stream", "top_p"])
    capabilities: ProviderCapabilities = Field(default_factory=ProviderCapabilities)
    proxy: str = "auto"                  # auto(遵守系统代理) | direct(不走代理) | http://…
    protocol: str = "native"             # native(原生 tool_calls, 默认) | auto | json(纯 JSON 协议)
    # 思考模式(2026-12-19 青蛙网页实测): auto=不发送该参数(渠道默认, 兼容旧配置);
    # disabled=发送 thinking:{type:disabled} —— 思考型模型生成大文件时思考会吃满
    # max_tokens 甚至超时断连, 关思考后同任务 33 秒一次成功; enabled=显式开启。
    # 只在用户显式选择时才发送, 不支持该参数的渠道保持 auto 即可。
    thinking: str = "auto"               # auto | disabled | enabled
    daily_budget: int = 0                # 本渠道每日尝试上限(0=不限); 路由重排据此跳过, 次日恢复
    strength: int = 50                   # 模型强度 0~100(强力免费轮换): 复杂任务强者优先,
                                         # 简单任务稀缺强档(>=85)靠后省额度; 未标=50 中档

    @field_validator("thinking")
    @classmethod
    def _thinking(cls, v: str) -> str:
        v = (v or "auto").strip().lower()
        if v not in ("auto", "disabled", "enabled"):
            raise ValueError("thinking 必须是 auto | disabled | enabled")
        return v

    def thinking_param(self) -> dict | None:
        """显式选择时返回请求体片段; auto 返回 None(不发送, 渠道默认)。"""
        if self.thinking in ("disabled", "enabled"):
            return {"type": self.thinking}
        return None

    @field_validator("base_url")
    @classmethod
    def _norm(cls, v: str) -> str:
        return normalize_base_url(v)

    @property
    def resolved_api_key(self) -> str:
        """运行时解析密钥: 优先直填(测试), 否则读 api_key_env 指向的环境变量。"""
        raw = self.api_key or (os.environ.get(self.api_key_env, "")
                               if self.api_key_env else "")
        return sanitize_api_key(raw)

    @property
    def endpoint(self) -> str:
        return self.base_url + "/chat/completions"


class HarnessConfig(BaseModel):
    model_config = {"extra": "ignore"}

    version: int = CONFIG_VERSION
    workspace_root: str = ""   # 授权工作区(空=当前目录)
    data_dir: str = ""         # 空=~/.learning-harness/data
    max_turns: int = 50
    max_tool_calls: int = 100
    request_timeout_s: int = 90
    tool_timeout_s: int = 120
    run_timeout_s: int = 900  # 总任务时限熔断(15 分钟), 不再拖半小时
    model_turn_timeout_s: int = 120  # 单轮模型等待总上限(含外层重试), 禁止重试拖数分钟
    # 联网熔断(0.18.5): 单任务搜索/打开次数与联网总时长封顶, 够用就答不反复搜
    web_search_max_per_run: int = 4
    web_open_max_per_run: int = 5
    web_time_budget_s: int = 75
    retry_max: int = 2
    retry_backoff_s: float = 2.0
    context_limit_tokens: int = 32_000
    reserved_output_tokens: int = 2048
    # 上下文保鲜双阈值(freehand 清单④): 达软阈值先摘要旧工具结果,
    # 达硬阈值强压缩但错误行永不丢; 比例按可用上限(总量-预留输出)算
    context_soft_ratio: float = 0.70
    context_hard_ratio: float = 0.85
    memory_budget_chars: int = 3000
    memory_top_k: int = 5                 # 选择性检索: 单次最多注入条数
    memory_namespace: str = "default"     # 记忆命名空间隔离: 只注入同命名空间记忆
    # 选择性检索阈值: 0.34 时通用 file_task 记忆相关分地板约 0.413, 全部过阈值
    # 把 top_k 填满无关记忆(2026-12-17 AMD Hy4-flash 实测), 故默认 0.45。
    memory_min_relevance: float = 0.45
    # 元学习策略(0.16.0 ALMA 融合): 经配对对照验证采纳的检索/注入参数
    # {min_relevance, top_k, budget_chars, type_priority_scale,
    #  relevance_weight, utility_weight}; 空=用上面的默认字段。
    # 只由 meta 闭环写入(learning/meta_strategy), 手改也会被边界钳制。
    memory_strategy: dict = Field(default_factory=dict)
    language: str = "zh"                  # 界面语言 zh | en(核心文案; --lang/环境变量优先)
    auto_check_update: bool = True        # 启动时检查 PyPI 新版(0.15.1, 可关; 无网络静默)
    preview_full_width: bool = False      # 文件预览全宽(0.18.2, 参考 OpenCode; 跨重启保留)
    # hash=本地哈希(默认) | semantic=本地语义模型(fastembed 可选依赖)
    # | siliconflow=硅基流动远程语义(BAAI/bge-m3, key 只读环境变量
    #   SILICONFLOW_API_KEY, 不可用时回退哈希) | off
    memory_embedding: str = "hash"
    memory_embedding_model: str = "BAAI/bge-m3"   # siliconflow 模型名(可改)
    # siliconflow base_url(可改): 写到 /v1 即可, 也可写全 /v1/embeddings
    memory_embedding_base_url: str = "https://api.siliconflow.cn/v1"
    memory_embedding_timeout_s: float = 10.0      # siliconflow 请求超时(秒), 超时回退哈希
    core_memory_budget_chars: int = 1000  # core 常驻记忆块预算(仅 active 且 scope.core)
    # 空闲 dreaming 巩固(F, Mem0/Letta 思想): serve 后台按间隔检查,
    # 空闲够久才整理; 产物仍经学习合同, 可关。手动触发不受此开关限制。
    dreaming_enabled: bool = True
    dreaming_interval_hours: float = 24.0   # 两次自动整理最小间隔(小时)
    dreaming_idle_minutes: float = 30.0     # 距最近一次运行至少空闲分钟
    reflection_enabled: bool = True
    reflection_max_calls: int = 3
    # 学习发布方式(v0.6): contract=自动学习合同(默认, 无需人工审批);
    # review=旧版人工审批队列(仅为兼容保留, 需显式开启)。
    learning_mode: str = "contract"
    contract_trial_max_injections: int = 5   # 试用记忆最多注入次数, 未达晋级条件则自动退役
    contract_trial_ttl_days: int = 30        # 试用记忆有效期(天)
    contract_promote_verified: int = 3       # 自动晋级所需的已验证成功/独立支持次数
    contract_rollback_regressions: int = 2   # 回归达到此数且多于已验证成功时自动回滚
    # autonomy 只管"工具执行"审批(与学习发布解耦): review=危险工具需确认; auto=自动批准。
    autonomy: str = "review"
    approval_policy: str = "dangerous"  # dangerous | all | yolo
    failover: bool = True                 # 多渠道时自动故障转移(A1)
    route_learning: bool = True           # 渠道成功率自学习重排+熔断+日预算(借 freehand-rs 路由池)
    tool_allow: list[str] = Field(default_factory=list)   # D1: 工具白名单(空=全允许)
    tool_deny: list[str] = Field(default_factory=list)    # D1: 工具黑名单
    stream_terminal: bool = False        # A2: 终端流式回显(main 在交互 tty 时置 True)
    progress_terminal: bool = False      # CLI 阶段行(stderr; main 非 --json 时置 True, 与流式解耦)
    hooks_pre_tool: str = ""             # D2: 每次工具执行前调用的命令(JSON 走 stdin, 非零退出=拒绝)
    hooks_post_tool: str = ""            # D2: 每次工具执行后调用的命令
    providers: list[ProviderConfig] = Field(default_factory=list)
    freehand_exe: str = ""  # 可选: 委托编码任务给 freehand-rs
    disabled_tools: list[str] = Field(default_factory=list)  # 用户禁用的工具
    zero_tool_retry: bool = True  # R6(2026-12-14): 有文件级验收却零工具调用宣称完成 → 注入纠正重试一次
    adaptive_budget_enabled: bool = True  # 预算自适应(2026-12-31): 按任务复杂度放大预算(配置值是地板, 硬上限防挂死); 关=固定预算
    max_run_tokens: int = 80_000  # 单次运行 token 总上限(prompt+completion 累计, 0=不限);
    # 2026-12-20 库存任务退化刷屏单轮烧 35k/47k token, 无上限会一直烧到轮数耗尽
    repair_retry: bool = True  # 验收未过但模型宣称完成(解析退化/文件没写出) → 带失败教训修复重试一次
    # C2(2026-12-16): MCP 服务器接入 — {名字: {command, args?, env?, cwd?, timeout_s?}}
    # 工具以 mcp.<server>.<tool> 注册, approval=always(外部工具最高风险对待)
    mcp_servers: dict = Field(default_factory=dict)

    @field_validator("autonomy")
    @classmethod
    def validate_autonomy(cls, value: str) -> str:
        if value not in ("review", "auto"):
            raise ValueError("autonomy 必须是 review | auto")
        return value

    @field_validator("learning_mode")
    @classmethod
    def validate_learning_mode(cls, value: str) -> str:
        if value not in ("contract", "review"):
            raise ValueError("learning_mode 必须是 contract | review")
        return value

    @field_validator("memory_min_relevance")
    @classmethod
    def validate_min_relevance(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("memory_min_relevance 必须在 0~1 之间")
        return value

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        v = (value or "zh").strip().lower()
        if v.startswith("en"):
            return "en"
        if v.startswith("zh"):
            return "zh"
        raise ValueError("language 必须是 zh | en")

    @field_validator("memory_embedding")
    @classmethod
    def validate_memory_embedding(cls, value: str) -> str:
        if value not in ("hash", "semantic", "siliconflow", "cloudflare",
                         "remote", "off"):
            raise ValueError(
                "memory_embedding 必须是 hash | semantic | siliconflow | "
                "cloudflare | remote | off")
        return value

    @field_validator("memory_embedding_model", "memory_embedding_base_url")
    @classmethod
    def validate_memory_embedding_target(cls, value: str) -> str:
        v = (value or "").strip()
        if not v:
            raise ValueError("memory_embedding_model/base_url 不能为空")
        return v.rstrip("/") if v.startswith(("http://", "https://")) else v

    @field_validator("memory_embedding_timeout_s")
    @classmethod
    def validate_memory_embedding_timeout(cls, value: float) -> float:
        if not 0.1 <= float(value) <= 120.0:
            raise ValueError("memory_embedding_timeout_s 必须在 0.1~120 之间")
        return float(value)

    @field_validator("dreaming_interval_hours")
    @classmethod
    def validate_dreaming_interval(cls, value: float) -> float:
        if not 0.25 <= float(value) <= 24 * 30:
            raise ValueError("dreaming_interval_hours 必须在 0.25~720 之间")
        return float(value)

    @field_validator("dreaming_idle_minutes")
    @classmethod
    def validate_dreaming_idle(cls, value: float) -> float:
        if not 0.0 <= float(value) <= 24 * 60:
            raise ValueError("dreaming_idle_minutes 必须在 0~1440 之间")
        return float(value)

    @field_validator("approval_policy")
    @classmethod
    def _policy(cls, v: str) -> str:
        if v not in ("dangerous", "all", "yolo"):
            raise ValueError("approval_policy 必须是 dangerous | all | yolo")
        return v

    # ── 读写 ──
    @classmethod
    def load(cls, path: str | None = None) -> "HarnessConfig":
        """配置损坏不崩溃(0.13.0): 坏文件备份为 .bak, 回退默认配置并记录警告,
        用户在网页设置里重新填即可, 不用去黑窗口修 JSON。"""
        candidates = [path] if path else [
            os.environ.get("LEARNING_HARNESS_CONFIG"), str(config_path())]
        for c in candidates:
            if c and os.path.isfile(c):
                try:
                    with open(c, encoding="utf-8-sig") as fh:
                        raw = json.load(fh)
                    if not isinstance(raw, dict):
                        raise ValueError("配置不是对象")
                    cfg = cls(**raw)
                    cfg._source_path = c
                    cfg._load_warning = ""
                    return cfg
                except Exception as e:
                    backup = ""
                    try:
                        from datetime import datetime
                        import uuid as _uuid
                        backup = (f"{c}.bak-{datetime.now():%Y%m%d%H%M%S}"
                                  f"-{_uuid.uuid4().hex[:6]}")
                        replace_with_retry(c, backup)
                    except OSError:
                        backup = ""
                    cfg = cls()
                    cfg._source_path = c
                    cfg._load_warning = (
                        f"原来的配置坏了({type(e).__name__}), 已备份"
                        f"{'到 ' + backup if backup else ''}, 先用默认设置, "
                        "请在网页「设置」里重新填模型和 Key")
                    try:
                        from .logsys import log_event
                        log_event("config", "ERROR", cfg._load_warning,
                                  code="CONFIG_BROKEN")
                    except Exception:
                        pass
                    return cfg
        cfg = cls()
        cfg._source_path = None
        cfg._load_warning = ""
        return cfg

    def save(self, path: str | None = None) -> str:
        """写配置文件。直填的 api_key 一律清空——密钥不落配置文件。"""
        target = path or str(config_path())
        data = self.model_dump()
        for p in data.get("providers", []):
            p["api_key"] = ""
        # 原子写: 唯一 tmp + replace 重试(fsutil), 中途断电不留半截坏配置,
        # Windows 上杀毒占用 config.json 时也不直接崩
        atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2))
        self._source_path = target
        return target

    # ── 派生 ──
    def resolved_workspace(self) -> str:
        return str(Path(self.workspace_root or os.getcwd()).resolve())

    def resolved_data_dir(self) -> str:
        return self.data_dir or str(default_data_dir())

    def executor(self) -> ProviderConfig | None:
        for p in self.providers:
            if p.role == "executor":
                return p
        return self.providers[0] if self.providers else None

    def reflector(self) -> ProviderConfig | None:
        """独立反思模型(MOD-006): 未配置则回退执行模型。"""
        for p in self.providers:
            if p.role == "reflector":
                return p
        return self.executor()

    def redacted(self) -> dict:
        d = self.model_dump()
        for p in d.get("providers", []):
            if p.get("api_key"):
                p["api_key"] = "***REDACTED***"
        return d

    @property
    def source_path(self):
        return getattr(self, "_source_path", None)

    @property
    def load_warning(self) -> str:
        return getattr(self, "_load_warning", "")
