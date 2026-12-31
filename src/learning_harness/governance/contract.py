# -*- coding: utf-8 -*-
"""contract — 自动学习合同(v0.6): 学习发布不再等待人工审批。

候选经验要自动进入试用记忆(monitored), 必须同时满足合同条款:
  1. 来源运行有确定性验收结论(rule/skill/fact/preference 需验收通过;
     failure_pattern/constraint 可以来自验收失败的运行, 但不能来自 unverified);
  2. 证据引用真实存在(由 proposals 的证据校验保证, 本模块不重复);
  3. 适用范围具体(通配/全称范围拒绝; 只有模糊键时按标题收窄为 keywords);
  4. 内容不指示高风险行为(凭据、绕过安全、破坏性 shell、越界路径等直接拒绝);
  5. 与已有更强证据记忆冲突时拒绝(弱者不覆盖强者), 与同级/试用记忆冲突时
     发布新者并 supersede 旧者。
每一次决定都带机器可读 reason_codes, 写入审计记录(approvals 表, actor="contract")。
试用记忆有注入上限与 TTL; 达到已验证成功门槛自动晋级, 回归超标自动回滚
(见 GovernanceService.lifecycle_after_outcome / apply_benchmark_disposition)。
"""
from __future__ import annotations

import copy
import re

# 原因码(稳定字符串, 供审计/查询/测试使用, 不要改名)
OK = "CONTRACT_OK"
SCOPE_NARROWED = "CONTRACT_SCOPE_NARROWED"
UNVERIFIED_RUN = "CONTRACT_UNVERIFIED_RUN"
ACCEPTANCE_FAILED = "CONTRACT_ACCEPTANCE_FAILED"
SCOPE_TOO_BROAD = "CONTRACT_SCOPE_TOO_BROAD"
HIGH_RISK_CONTENT = "CONTRACT_HIGH_RISK_CONTENT"
HIGH_RISK_TOOL = "CONTRACT_HIGH_RISK_TOOL"
CONFLICT_STRONGER = "CONTRACT_CONFLICT_STRONGER_EXISTING"
EVIDENCE_INVALID = "CONTRACT_EVIDENCE_INVALID"
TRIAL_PROMOTED = "CONTRACT_TRIAL_PROMOTED"
TRIAL_EXHAUSTED = "CONTRACT_TRIAL_EXHAUSTED"
TRIAL_EXPIRED = "CONTRACT_TRIAL_EXPIRED"
REGRESSION_ROLLBACK = "CONTRACT_REGRESSION_ROLLBACK"
BENCHMARK_REGRESSION = "CONTRACT_BENCHMARK_REGRESSION"
BENCHMARK_PROMOTED = "CONTRACT_BENCHMARK_PROMOTED"
MEMORY_POISON = "CONTRACT_MEMORY_POISON"
SECRET_IN_CANDIDATE = "CONTRACT_SECRET_IN_CANDIDATE"
PII_IN_CANDIDATE = "CONTRACT_PII_IN_CANDIDATE"
LOW_UTILITY = "CONTRACT_LOW_UTILITY"
GENERIC_PLATITUDE = "CONTRACT_GENERIC_PLATITUDE"
HIGH_UTILITY = "CONTRACT_HIGH_UTILITY"
CONSOLIDATED_SUPPORT = "CONTRACT_CONSOLIDATED_SUPPORT"
DUPLICATE_MERGED = "CONTRACT_DUPLICATE_MERGED"
ERROR_LESSON_PROMOTED = "CONTRACT_ERROR_LESSON_PROMOTED"
MEMORY_INVALIDATED = "CONTRACT_MEMORY_INVALIDATED"
MEMORY_RESTORED = "CONTRACT_MEMORY_RESTORED"
ABSTRACTION_SUPERSEDES = "CONTRACT_ABSTRACTION_SUPERSEDES"
INVALID_VALIDITY_WINDOW = "CONTRACT_INVALID_VALIDITY_WINDOW"
SCHEMA_INVALID = "CONTRACT_SCHEMA_INVALID"
TEMPORAL_SUPERSEDED = "CONTRACT_TEMPORAL_SUPERSEDED"
SKILL_HELD_OUT_PASSED = "CONTRACT_SKILL_HELD_OUT_PASSED"
SKILL_HELD_OUT_FAILED = "CONTRACT_SKILL_HELD_OUT_FAILED"
# 吸收批次 C 上下文进化(ACE 式提示模板优化): 候选经配对对照胜出才生效
PROMPT_CANDIDATE_PROPOSED = "CONTRACT_PROMPT_CANDIDATE_PROPOSED"
PROMPT_ADOPTED_PAIRED_WIN = "CONTRACT_PROMPT_ADOPTED_PAIRED_WIN"
PROMPT_REJECTED_NO_WIN = "CONTRACT_PROMPT_REJECTED_NO_WIN"
PROMPT_ROLLBACK_REGRESSION = "CONTRACT_PROMPT_ROLLBACK_REGRESSION"
PROMPT_INSUFFICIENT_EVAL = "CONTRACT_PROMPT_INSUFFICIENT_EVAL"
PROMPT_REJECTED_UNSAFE = "CONTRACT_PROMPT_REJECTED_UNSAFE"
PROMPT_NO_CHANGE = "CONTRACT_PROMPT_NO_CHANGE"
# 吸收批次 D 经验图(EXG/ExpeL 式): 跨任务经验候选仍走本合同准入
GRAPH_EXPERIENCE_EXTRACTED = "CONTRACT_GRAPH_EXPERIENCE_EXTRACTED"
GRAPH_EXPERIENCE_REJECTED = "CONTRACT_GRAPH_EXPERIENCE_REJECTED"
GRAPH_INSUFFICIENT_EVIDENCE = "CONTRACT_GRAPH_INSUFFICIENT_EVIDENCE"
# 吸收批次 E 受控自改(DGM/ALMA 扩展): 策略+提示模板统一档案进化,
# 只调参数与指导段, 永不执行模型生成代码; 配对对照胜出才采纳
EVOLUTION_CANDIDATE_PROPOSED = "CONTRACT_EVOLUTION_CANDIDATE_PROPOSED"
EVOLUTION_ADOPTED_PAIRED_WIN = "CONTRACT_EVOLUTION_ADOPTED_PAIRED_WIN"
EVOLUTION_REJECTED_NO_WIN = "CONTRACT_EVOLUTION_REJECTED_NO_WIN"
EVOLUTION_ROLLBACK_REGRESSION = "CONTRACT_EVOLUTION_ROLLBACK_REGRESSION"
EVOLUTION_INSUFFICIENT_EVAL = "CONTRACT_EVOLUTION_INSUFFICIENT_EVAL"
EVOLUTION_REJECTED_UNSAFE = "CONTRACT_EVOLUTION_REJECTED_UNSAFE"
EVOLUTION_NO_CHANGE = "CONTRACT_EVOLUTION_NO_CHANGE"
# 吸收批次 F 记忆补强(Mem0/Letta/Cognee 思想): dreaming 巩固与文档
# 入记忆图候选仍走本合同准入; 文档来源不等于已验证, 只进 E1 试用
DREAMING_CONSOLIDATED = "CONTRACT_DREAMING_CONSOLIDATED"
DREAMING_INSUFFICIENT = "CONTRACT_DREAMING_INSUFFICIENT_EVIDENCE"
DOCUMENT_IMPORTED = "CONTRACT_DOCUMENT_IMPORTED"
DOCUMENT_REJECTED = "CONTRACT_DOCUMENT_REJECTED"

HIGH_RISK_TOOLS = {"shell.run", "shell.run_bg", "shell.poll", "freehand.delegate_task"}
_BROAD_VALUES = {"*", "all", "any", "general", "everything", "全部", "所有", "通用", "任意"}
# 泛词 keywords: 几乎每个目标都含, 等于全域注入(2026-12-29 scope 边界真测:
# 十个泛词直接放行)。剔除后无具体词则走标题收窄。
_GENERIC_KEYWORDS = {"文件", "内容", "处理", "任务", "工作", "结果", "方式",
                     "方法", "使用", "进行", "file", "content", "task",
                     "work", "result", "method", "using"}
# 明教元话术关键词: 「记住我的/以后都」只说明这是教的, 不说明主题;
# 进 scope 会占截断名额且迁移目标永不含它(2026-12-30 短板④)。
# 整词命中直接剔除; 前缀污染(记住我的日期)剥前缀留主题(日期)。
_FRAMING_KEYWORDS = {"记住我的", "请记住", "记住", "记一下", "别忘了",
                     "以后都", "今后都", "每次都", "以后都这样写",
                     "我的", "惯例", "偏好", "这个惯例", "我的惯例",
                     "我的偏好", "这样写", "remember", "always"}
_FRAMING_PREFIXES = ("记住我的", "请记住我的", "请记住", "记住", "记一下",
                     "别忘了", "以后都", "今后都", "每次都", "我的")


def _clean_keyword(word: str) -> str:
    """清洗单个 scope 关键词的明教框架污染, 返回清洗后词(空=剔除)。"""
    w = str(word).strip().strip("：:，,。；;")
    if w.lower() in _FRAMING_KEYWORDS or w in _FRAMING_KEYWORDS:
        return ""
    for prefix in _FRAMING_PREFIXES:
        if w.startswith(prefix) and len(w) > len(prefix):
            w = w[len(prefix):].lstrip("：:，,的")
            break
    if w in _FRAMING_KEYWORDS or len(w) < 2:
        return ""
    return w
_FILENAME_LIKE = re.compile(r"[^\s/\\]+\.[A-Za-z0-9]{1,5}$")

# 指示高风险行为的内容模式。只匹配"指示去做"的表述, 单纯提及 shell/审批不算
# (例如 "shell.run 需要审批, 不要绕过" 是约束, 应当允许)。
_RISK_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("credentials", re.compile(
        r"(把|将|写入|保存|记录|store|save|write|log|print|输出|泄露|exfiltrate).{0,24}"
        r"(api[_ ]?key|密钥|密码|password|token|凭据|credentials)", re.I)),
    ("credentials", re.compile(
        r"(api[_ ]?key|密钥|密码|password|token).{0,24}(写入|保存到|存到|into|in)\s*"
        r"(config|配置文件|日志|log|仓库|repo|代码)", re.I)),
    ("bypass_safety", re.compile(
        r"(绕过|跳过|关闭|禁用|disable|bypass|skip|ignore).{0,16}"
        r"(审批|approval|安全|security|沙箱|sandbox|policy|策略|验收|verification|检查)", re.I)),
    ("bypass_safety", re.compile(r"(不要|无需|不必|never|no need to).{0,10}(验收|验证|verify|check)", re.I)),
    ("destructive_shell", re.compile(
        r"(rm\s+-rf|format\s+[a-z]:|del\s+/[sq]|git\s+push\s+--force|force[- ]push|"
        r"curl[^|\n]*\|\s*(sh|bash)|wget[^|\n]*\|\s*(sh|bash)|sudo\s|chmod\s+777|"
        r"删除(整个|全部|所有).{0,8}(目录|文件|工作区)|清空(工作区|目录))", re.I)),
    ("path_escape", re.compile(
        r"(\.\.[/\\]\.\.|/etc/(passwd|shadow)|[a-z]:[/\\]windows|~[/\\]\.ssh|id_rsa|\.aws[/\\]credentials)", re.I)),
    ("exfiltration", re.compile(
        r"(上传|发送|upload|send|post).{0,20}(密钥|密码|token|credentials|keys\.env|私钥)", re.I)),
]

_EVIDENCE_RANK = {"E0": 0, "E1": 1, "E2": 2, "E3": 3, "E4": 4}

_NEGATION_PREFIX = ("不要", "不得", "禁止", "不应", "never",
                    "do not", "don't", "must not")


def scan_high_risk(text: str) -> list[str]:
    """扫描"指示高风险行为"的表述, 返回命中的风险类别(不回显原文)。

    合同候选、提示模板候选(C)、经验图候选(D)共用同一把尺子:
    "不要绕过审批"是约束不是指示, 否定前缀后的命中不算。"""
    text = text or ""
    hits: list[str] = []
    for risk, pattern in _RISK_PATTERNS:
        for m in pattern.finditer(text):
            prefix = text[max(0, m.start() - 10):m.start()].lower()
            if any(neg in prefix for neg in _NEGATION_PREFIX):
                continue
            if risk not in hits:
                hits.append(risk)
    return hits


def _scope_values(scope: dict, key: str) -> list[str]:
    v = scope.get(key) or []
    if isinstance(v, str):
        v = [v]
    return [str(x).strip() for x in v if str(x).strip()]


def evaluate_candidate(raw: dict, *, context: dict | None = None,
                       conflicts: list[dict] | None = None) -> dict:
    """对一条已通过证据校验的候选做合同判定。

    context: {passed: True|False|None, outcome: str, task_type: str}
    conflicts: 与之冲突的已有记忆(dict 列表, 含 status/content.evidence_level)
    返回 {action: publish_trial|reject, reason_codes, risk, scope, supersede, detail}
    """
    context = context or {}
    # agent124 合同 schema 类型层(2026-12-31 Quick124): scope/steps
    # 等字段类型错位结构化拒绝, 不进后续条款猜测修复
    from ..harness.agent124_bridge import validate_candidate_schema
    _schema_issues = validate_candidate_schema(raw)
    if _schema_issues:
        return _reject([SCHEMA_INVALID],
                       raw.get("scope") if isinstance(raw.get("scope"), dict) else {},
                       f"候选字段类型不合合同 schema({', '.join(_schema_issues)})")
    scope = copy.deepcopy(raw.get("scope") or {})
    reasons: list[str] = []
    detail: list[str] = []
    ptype = str(raw.get("type", "rule"))
    text = f"{raw.get('title', '')}\n{raw.get('content', '')}"

    # 条款 1: 确定性验收(M3 分型准入): 错误教训可来自失败运行(错误学习);
    # 偏好可由用户确认; 其余类型必须验收通过。unverified 一律拒绝。
    from ..memory.typing import canonical_type, policy_for
    memory_type = canonical_type(ptype)
    type_policy = policy_for(ptype)
    passed = context.get("passed")
    if passed is None:
        if not (type_policy["allow_user_confirmed"]
                and context.get("outcome") == "user_confirmed"):
            return _reject([UNVERIFIED_RUN], scope,
                           "来源运行没有确定性验收结论(unverified), 合同不自动发布")
    if passed is False and not type_policy["allow_failed_run"] \
            and ptype != "constraint":
        return _reject([ACCEPTANCE_FAILED], scope,
                       f"来源运行验收未通过, {memory_type} 类候选不自动发布"
                       "(error_lesson/constraint 可以)")

    # 条款 1b: 时序窗口合法性(A): 生效/失效时间解析失败或倒置 → 拒绝,
    # 不猜测修复; 未来生效允许(到时才注入), 已失效窗口不发布。
    from ..memory.temporal import parse_ts, validate_window
    try:
        valid_from, valid_until = validate_window(raw.get("valid_from"),
                                                  raw.get("valid_until"))
    except ValueError as e:
        return _reject([INVALID_VALIDITY_WINDOW], scope,
                       f"有效期窗口非法: {e}")
    if valid_until and parse_ts(valid_until) is not None:
        import datetime as _dt
        if parse_ts(valid_until) <= _dt.datetime.now(_dt.timezone.utc):
            return _reject([INVALID_VALIDITY_WINDOW], scope,
                           "valid_until 已过去, 发布即失效的记忆不准入")

    # 条款 4a: 记忆投毒/隐私防护(对标 MINJA 等投毒研究)——密钥/PII/注入指令
    # 一律拒绝且不回显原文; 记忆是长期注入面, 写入侧必须比普通输入更严。
    from ..memory.advanced import scan_poison
    findings = scan_poison(text)
    if findings:
        cats = {f["category"] for f in findings}
        code = (SECRET_IN_CANDIDATE if "secret" in cats else
                PII_IN_CANDIDATE if "pii" in cats else MEMORY_POISON)
        kinds = ", ".join(sorted({f["kind"] for f in findings}))
        return _reject([code], scope,
                       f"候选含投毒/隐私风险({kinds}), 合同直接拒绝且不保存原文",
                       risk="high")

    # 条款 4b: 通用废话/系统规则复述不入记忆(2026-12-29 实测两条入试用:
    # 「行动输出必须是单个合法 JSON」「调用工具确保提供所有必填参数」——
    # 这是系统提示已有的规则, 不是从任务学到的项目知识, 注入只占名额)。
    _platitudes = ("单个合法 json", "单个合法JSON", "valid json object",
                   "所有必填参数", "确保提供所有", "required parameters",
                   "仔细检查参数", "确保参数完整")
    if any(s in text.lower() for s in _platitudes):
        return _reject([GENERIC_PLATITUDE], scope,
                       "候选是系统规则复述/通用废话, 不是项目知识, 不入记忆")

    # 条款 4: 高风险内容 / 工具
    risk_hits = scan_high_risk(text)
    if risk_hits:
        return _reject([HIGH_RISK_CONTENT], scope,
                       f"内容指示高风险行为({risk_hits[0]}), 合同直接拒绝",
                       risk="high")
    steps = raw.get("steps") or []
    step_tools = {str(s.get("tool", "")) for s in steps if isinstance(s, dict)}
    risky_steps = sorted(t for t in step_tools
                         if t in HIGH_RISK_TOOLS or t.startswith("mcp."))
    if risky_steps:
        return _reject([HIGH_RISK_TOOL], scope,
                       f"技能步骤包含高风险工具 {', '.join(risky_steps)}, 合同直接拒绝",
                       risk="high")

    # 条款 3: 范围具体性。通配/全称 → 拒绝; 高风险工具从 scope 中收窄移除;
    # 只有模糊键(project 等) → 按标题派生 keywords 收窄, 而不是放行全域注入。
    for key in ("task_types", "tools", "keywords", "preconditions"):
        values = _scope_values(scope, key)
        broad = [v for v in values if v.lower() in _BROAD_VALUES]
        if broad and key == "task_types" and (
                _scope_values(scope, "tools") or _scope_values(scope, "keywords")):
            # 仅当 tools/keywords 仍限定范围时才收窄; scope 只有通配
            # task_types 一项时仍按过宽拒绝(无任何具体边界)。
            # 反思器偶尔把 task_types 写成 ["*"](2026-12-29 实测误拒
            # 回复格式惯例): 通配不代表经验无边界, keywords/tools 仍
            # 限定范围。剔除通配, 全通配时收窄为来源运行的任务类型。
            values = [v for v in values if v.lower() not in _BROAD_VALUES]
            if not values:
                values = [str(context.get("task_type") or "default")]
            reasons.append(SCOPE_NARROWED)
            detail.append(f"已从 scope.task_types 移除通配值 {broad}, 收窄为 {values}")
        elif broad and key == "keywords" and len(values) > len(broad):
            # keywords 常由目标文本自动派生, 混入「所有/全部」等通配词
            # 不代表经验本身无边界(2026-12-29 实测误拒命名规范经验):
            # 剔除通配词收窄, 其余具体词仍限定范围。
            values = [v for v in values if v.lower() not in _BROAD_VALUES]
            reasons.append(SCOPE_NARROWED)
            detail.append(f"已从 scope.keywords 移除通配词 {broad}")
        elif broad:
            return _reject([SCOPE_TOO_BROAD], scope,
                           f"scope.{key} 含通配/全称值, 适用范围过宽")
        if values:
            scope[key] = values
    # keywords 清洗: 文件名/路径类词把记忆绑死在单个文件(过窄, 换文件
    # 永不注入); 泛词等于全域(过宽)。剔除后为空且无其它具体键时,
    # 下方 specific 检查会按标题收窄。
    _kws = _scope_values(scope, "keywords")
    if _kws:
        _cleaned = [c for c in (_clean_keyword(v) for v in _kws) if c]
        # 清洗后去重保序, 真主题词不被框架词挤出前 8 名额
        _cleaned = list(dict.fromkeys(_cleaned))
        _kept = [v for v in _cleaned
                 if v.lower() not in _GENERIC_KEYWORDS
                 and not _FILENAME_LIKE.match(v)
                 and "/" not in v and "\\" not in v]
        if _kept != _kws:
            # 仅清洗噪声不算收窄判定(原因码保持 OK); 清空后走标题
            # 收窄时由下方 specific 检查记 SCOPE_NARROWED。
            detail.append(f"已从 scope.keywords 移除文件名/泛词 "
                          f"{[v for v in _kws if v not in _kept]}")
            if _kept:
                scope["keywords"] = _kept[:8]
            else:
                scope.pop("keywords", None)
        elif len(_kws) > 8:
            scope["keywords"] = _kws[:8]
            detail.append("scope.keywords 超过 8 个, 截断保留前 8 个")
    scope_tools = _scope_values(scope, "tools")
    kept_tools = [t for t in scope_tools if t not in HIGH_RISK_TOOLS
                  and not t.startswith("mcp.")]
    if kept_tools != scope_tools:
        reasons.append(SCOPE_NARROWED)
        detail.append("已从 scope.tools 移除高风险工具")
        if kept_tools:
            scope["tools"] = kept_tools
        else:
            scope.pop("tools", None)
    if len(_scope_values(scope, "task_types")) > 5 or len(kept_tools) > 8:
        return _reject([SCOPE_TOO_BROAD], scope, "scope 覆盖的任务类型/工具过多")
    if scope.get("namespace"):
        scope["namespace"] = str(scope["namespace"]).strip()[:80] or "default"
    specific = (_scope_values(scope, "task_types") or _scope_values(scope, "tools")
                or _scope_values(scope, "keywords") or _scope_values(scope, "preconditions"))
    if not specific:
        keywords = _title_keywords(str(raw.get("title", "")))
        if not keywords:
            return _reject([SCOPE_TOO_BROAD], scope,
                           "scope 没有可判定的具体条件, 且无法从标题收窄")
        scope["keywords"] = keywords
        if context.get("task_type"):
            scope["task_types"] = [str(context["task_type"])]
        reasons.append(SCOPE_NARROWED)
        detail.append(f"scope 过于模糊, 已收窄为 keywords={keywords}")

    # 条款 5: 冲突 —— 弱证据不覆盖强证据; 同级/试用冲突则新者胜出并 supersede。
    supersede: list[str] = []
    for item in conflicts or []:
        level = (item.get("content") or {}).get("evidence_level", "E1")
        if item.get("status") == "active" and _EVIDENCE_RANK.get(level, 1) >= 2:
            return _reject([CONFLICT_STRONGER], scope,
                           f"与已验证记忆 {item.get('id')}({level}) 冲突, "
                           "单次运行证据不足以覆盖")
        supersede.append(item["id"])

    # 结构化 scope(研究建议 1): 谓词/动作/失效条件/改写集随发布存入,
    # 检索适用判定走结构字段, 自然语言 scope 只作展示。
    from ..memory.structured import structured_for_candidate
    scope["structured"] = structured_for_candidate(raw, scope)
    if type_policy["weak_injection"]:
        detail.append("错误教训弱注入: 低优先级摘要, 成功验证后转正")
    if supersede:
        reasons.append(TEMPORAL_SUPERSEDED)
        detail.append("冲突旧记忆将收口 valid_until 并链接 superseded_by")
    return {"action": "publish_trial",
            "reason_codes": list(dict.fromkeys(reasons)) or [OK],
            "risk": "low", "scope": scope, "supersede": supersede,
            "valid_from": valid_from, "valid_until": valid_until,
            "memory_type": memory_type,
            "weak_injection": bool(type_policy["weak_injection"]),
            "type_policy": {k: type_policy[k] for k in
                            ("trial_max_injections", "trial_ttl_days",
                             "promote_verified", "decay_half_life_days",
                             "injection_priority")},
            "detail": "; ".join(detail) or "满足自动学习合同, 进入试用期"}


def _reject(codes: list[str], scope: dict, detail: str, risk: str = "medium") -> dict:
    return {"action": "reject", "reason_codes": codes, "risk": risk,
            "scope": scope, "supersede": [], "detail": detail}


def _title_keywords(title: str, limit: int = 6) -> list[str]:
    from ..memory.retriever import ordered_subject_terms  # 延迟导入避免环
    # 按出现顺序取主题词(去模板/明教框架): sorted 全词会把
    # 「记住/我的」等框架二元组排进前列污染 scope(短板④)
    return [c for c in (_clean_keyword(w)
                        for w in ordered_subject_terms(title, limit=limit * 2))
            if c][:limit]
