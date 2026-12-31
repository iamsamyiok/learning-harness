# -*- coding: utf-8 -*-
"""progress — 把内部事件翻成用户能看懂的实时阶段(借 Codex/Claude Code 步骤流、
OpenHands 事件流思想, 不借代码)。

纯函数、无 IO: 输入 (event_type, payload), 输出阶段字典或 None(不展示)。
界面/SSE 只负责加已用时间与心跳, 人话文案集中在这里, 便于测试与改词。
不展示密钥/全文: 目标与结果摘要一律截断, 只取第一行。
"""
from __future__ import annotations

import re

# 工具 → 人话(现在进行时)。未知工具走通用说法, 不把内部名直接砸给用户。
TOOL_LABELS = {
    "workspace.read_file": "正在看文件",
    "workspace.write_file": "正在写文件",
    "workspace.edit": "正在改文件",
    "workspace.list_files": "正在看文件夹",
    "workspace.grep": "正在搜索内容",
    "workspace.find_files": "正在找文件",
    "workspace.delete_file": "正在删文件",
    "shell.run": "正在运行命令",
    "shell.run_bg": "正在后台运行命令",
    "shell.poll": "正在看命令跑得怎样",
    "shell.result": "正在看命令结果",
    "calculator": "正在计算",
    "current_time": "正在看时间",
    "plan": "正在列计划",
    "web.search": "正在上网搜索",
    "web.fetch": "正在打开网页",
    "web.open_page": "正在打开网页",
    "freehand.delegate_task": "正在委托编码任务",
}
TOOL_DONE_LABELS = {
    "workspace.read_file": "看完文件",
    "workspace.write_file": "写好文件",
    "workspace.edit": "改好文件",
    "workspace.list_files": "看完文件夹",
    "workspace.grep": "搜索完成",
    "workspace.find_files": "找完文件",
    "workspace.delete_file": "删好文件",
    "shell.run": "命令跑完",
    "calculator": "算好了",
    "web.search": "搜索完成",
    "web.fetch": "网页打开了",
    "web.open_page": "网页打开了",
}


def _clip(text, cap: int = 80) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= cap else s[:cap] + "…"


def tool_target(args: dict | None) -> str:
    """工具目标人话: 文件路径/命令/搜索词/网址, 只取一个最能说明在干啥的。"""
    args = args or {}
    for key in ("path", "command", "query", "url", "pattern", "subdir", "expression"):
        if args.get(key):
            return _clip(args[key], 80)
    return ""


def result_summary(payload: dict | None) -> str:
    """结果摘要: 第一行、截断。全文不进界面步骤流(防刷屏/泄漏)。"""
    raw = str((payload or {}).get("result_summary") or (payload or {}).get("result") or "")
    for line in raw.splitlines():
        if line.strip():
            return _clip(line, 100)
    return ""


def _stage(phase: str, text: str, *, waiting_for: str = "", done: bool = False,
           detail: str = "") -> dict:
    return {"phase": phase, "text": text, "waiting_for": waiting_for,
            "done": done, "detail": detail}


def humanize_event(event_type: str, payload: dict | None) -> dict | None:
    """内部事件 → 实时阶段。None=不值得打扰用户(如 run.owner)。"""
    p = payload or {}
    tool = str(p.get("tool") or "")
    label = TOOL_LABELS.get(tool, "正在做一步")
    target = tool_target(p.get("args"))
    where = f": {target}" if target else ""

    if event_type in ("startup.begin", "phase.startup"):
        return _stage("startup", "正在启动, 检查配置和工作文件夹", waiting_for="启动")
    if event_type == "startup.ready":
        return _stage("startup", "准备好了, 可以开始", done=True)
    if event_type == "config.checked":
        ok = p.get("ok", True)
        return _stage("config", "配置检查通过" if ok else "配置还没填好, 去设置里补一下",
                      done=True, detail=_clip(p.get("detail"), 100))
    if event_type == "proposal.created":
        title = _clip(p.get("title") or "一条经验", 60)
        status = str(p.get("status") or "")
        if status in ("monitored", "active", "merged_support"):
            return _stage("learning", f"学到了「{title}」, 已留下来试用", done=True)
        if status == "pending_review":
            return _stage("learning", f"学到了「{title}」, 先放着等验证", done=True)
        if status in ("rejected", "validation_failed"):
            reason = _clip((p.get("decision") or {}).get("reason_label")
                           or p.get("reason_label"), 80)
            return _stage("learning",
                          f"「{title}」没留下来" + (f": {reason}" if reason else ""),
                          done=True)
        return _stage("learning", f"「{title}」已记录", done=True)
    if event_type == "learning.decision":
        return _stage("learning", _clip(p.get("text") or "学习判定完成", 120),
                      done=True)
    if event_type in ("update.checking", "update.checked", "update.applying",
                      "update.applied", "update.failed"):
        texts = {"update.checking": "正在检查有没有新版本",
                 "update.checked": "版本检查完了",
                 "update.applying": "正在更新, 别关页面",
                 "update.applied": "更新好了, 重启后生效",
                 "update.failed": "更新没成功, 不影响使用"}
        return _stage("update", texts[event_type],
                      waiting_for="检查更新" if event_type.endswith("ing") else "",
                      done=not event_type.endswith("ing"),
                      detail=_clip(p.get("detail"), 100))
    if event_type in ("scheduler.checked", "scheduler.running", "scheduler.done",
                      "scheduler.failed"):
        name = _clip(p.get("name") or "定时任务", 60)
        texts = {"scheduler.checked": "定时任务检查完了, 暂时没到点的",
                 "scheduler.running": f"定时任务「{name}」正在做",
                 "scheduler.done": f"定时任务「{name}」做完了",
                 "scheduler.failed": f"定时任务「{name}」没做成, 已记日志"}
        return _stage("scheduler", texts[event_type],
                      waiting_for="定时任务" if event_type.endswith("running") else "",
                      done=event_type not in ("scheduler.running",))
    if event_type in ("dreaming.checking", "dreaming.running", "dreaming.done",
                      "dreaming.skipped", "dreaming.failed"):
        texts = {"dreaming.checking": "正在看要不要空闲整理记忆",
                 "dreaming.running": "空闲整理记忆中",
                 "dreaming.done": "记忆整理完了",
                 "dreaming.skipped": "暂时不用整理记忆",
                 "dreaming.failed": "记忆整理没成功, 不影响使用"}
        return _stage("dreaming", texts[event_type],
                      waiting_for="整理记忆" if event_type.endswith(("checking", "running")) else "",
                      done=event_type not in ("dreaming.checking", "dreaming.running"))
    if event_type == "phase.retrieving":
        return _stage("retrieving", "正在找以前的经验", waiting_for="找经验")
    if event_type == "memory.retrieved":
        n = len(p.get("injected") or [])
        if n:
            return _stage("retrieving", f"用上了以前的 {n} 条经验", done=True)
        return _stage("retrieving", "没找到用得上的旧经验, 直接开始", done=True)
    if event_type == "graph.retrieved":
        n = len(p.get("expanded") or [])
        return _stage("retrieving", f"又关联到 {n} 条相关经验", done=True) if n else None
    if event_type == "sensitive.warning":
        return _stage("thinking",
                      _clip(p.get("warning") or "这条任务含敏感内容, 注意渠道",
                            160), done=True)
    if event_type == "memory.counterexample_blocked":
        return _stage("retrieving", "有一条旧经验被反例黑名单拦下了, 不会照它做",
                      done=True)
    if event_type == "channel.health":
        return _stage("thinking",
                      _clip(p.get("summary") or "渠道健康检查完成", 160),
                      done=True)
    if event_type == "action.salvaged":
        return _stage("thinking", "模型回复格式有点乱, 已抢救出可执行的一步",
                      waiting_for="模型回复")
    if event_type == "run.started":
        est = p.get("budget_estimate") or {}
        mult = est.get("multiplier") if isinstance(est, dict) else None
        detail = (f"预算按任务大小放大 {mult} 倍" if mult and mult > 1
                  else "")
        return _stage("thinking", "开始了, 正在想第一步怎么做",
                      waiting_for="模型回复", detail=detail)
    if event_type == "model.requested":
        turn = p.get("turn")
        attempt = p.get("attempt") or 1
        if attempt and int(attempt) > 1:
            return _stage("thinking", f"模型没回上, 正在重试(第 {attempt} 次)",
                          waiting_for="模型回复")
        text = f"正在思考(第 {turn} 轮)" if turn else "正在思考"
        return _stage("thinking", text, waiting_for="模型回复")
    if event_type == "model.waiting":
        secs = int((p.get("elapsed_ms") or 0) / 1000)
        return _stage("thinking", f"还在等模型回复, 已等 {secs} 秒(可以点停止)",
                      waiting_for="模型回复")
    if event_type == "model.failover":
        why = {"MODEL_RATE_LIMIT": "被限速", "MODEL_QUOTA_EXHAUSTED": "额度用完",
               "MODEL_TIMEOUT": "等太久没回", "MODEL_EMPTY_RESPONSE": "没给出回答",
               "MODEL_AUTH_ERROR": "Key 被拒绝"}.get(p.get("code"), "暂时不可用")
        return _stage("thinking",
                      f"渠道 {p.get('from', '')} {why}, 已自动换到 "
                      f"{p.get('to', '')} 继续(不用你操作)",
                      waiting_for="模型回复")
    if event_type == "model.retry_wait":
        wait = int(p.get("wait_s") or 0)
        why = "被渠道限速了" if p.get("code") == "MODEL_RATE_LIMIT" else "渠道临时抖动"
        return _stage("thinking", f"{why}, 等 {wait} 秒自动重试(可以点停止)",
                      waiting_for="模型回复")
    if event_type == "model.failed":
        return _stage("thinking", "模型这次没回上, 正在处理", waiting_for="模型回复",
                      detail=_clip(p.get("message_safe"), 100))
    if event_type == "model.delta":
        return None  # 协议 JSON 碎片不展示; 首字到达由心跳/阶段覆盖
    if event_type == "action.rejected":
        return _stage("thinking", "模型回复格式不对, 让它重说一次", waiting_for="模型回复")
    if event_type == "tool.proposed":
        return _stage("tool", label + where, waiting_for=label.replace("正在", ""))
    if event_type == "tool.execution_started":
        return None  # proposed 已展示, 避免同一步刷两行
    if event_type in ("tool.execution_succeeded", "tool.execution_failed",
                      "tool.execution_uncertain", "tool.blocked_by_hook",
                      "tool.replay_blocked"):
        done_label = TOOL_DONE_LABELS.get(tool, "这一步做完")
        summary = result_summary(p)
        elapsed = p.get("elapsed_ms")
        took = f"({elapsed / 1000:.1f} 秒)" if isinstance(elapsed, (int, float)) and elapsed >= 100 else ""
        if event_type == "tool.execution_succeeded":
            text = f"✓ {done_label}{took}" + (f": {summary}" if summary else "")
            return _stage("tool", text, done=True)
        if event_type == "tool.execution_uncertain":
            return _stage("tool", f"⚠ {label.replace('正在', '')}结果不确定, 先核对再继续",
                          done=True, detail=summary)
        if event_type == "tool.replay_blocked":
            return _stage("tool", "上一步结果不确定, 不重复执行, 先核对", done=True)
        return _stage("tool", f"✗ {done_label}没成功{took}" + (f": {summary}" if summary else ""),
                      done=True)
    if event_type == "permission.checked" and p.get("decision") == "deny":
        return _stage("tool", "这一步被拦下了, 它会换个办法", done=True,
                      detail=_clip(p.get("reason"), 100))
    if event_type == "approval.requested":
        return _stage("waiting_user", f"等你确认: {label}{where}", waiting_for="你点确认")
    if event_type == "approval.decided":
        ok = p.get("decision") == "approved"
        return _stage("tool", "你已同意, 继续做" if ok else "你已拒绝, 它会换个办法或停下",
                      done=True)
    if event_type == "run.waiting_user":
        return _stage("waiting_user", "等你回答上面的问题", waiting_for="你回答")
    if event_type == "evaluation.completed":
        outcome = str(p.get("outcome") or "")
        text = {"verified_success": "✓ 检查通过, 真的做对了",
                "failed": "✗ 检查没通过"}.get(outcome, "检查完了")
        return _stage("checking", text, done=True)
    if event_type == "phase.checking":
        return _stage("checking", "正在检查做得对不对", waiting_for="检查结果")
    if event_type in ("reflection.queued", "phase.reflecting"):
        return _stage("reflecting", "正在总结这次的经验(回复已经先给你看了)",
                      waiting_for="总结经验")
    if event_type == "reflection.completed":
        return _stage("reflecting", "经验总结完了", done=True)
    if event_type == "reflection.skipped":
        return None  # 没总结不用刷屏; 原因在日志/学习页
    if event_type == "run.zero_tool_guard" or event_type == "run.repair_retry":
        return _stage("thinking", "检查发现还没真做完, 正在补做", waiting_for="模型回复")
    if event_type == "context.trimmed":
        return _stage("thinking", "对话太长, 已压缩旧的工具结果继续", done=True)
    if event_type == "run.completed":
        return _stage("done", "做完了", done=True)
    if event_type == "run.cancelled":
        return _stage("done", "已停止", done=True)
    if event_type == "run.stalled":
        return _stage("done", "它卡住了(重复同样的动作), 已停下", done=True)
    if event_type == "run.failed":
        return _stage("done", "这次没做成", done=True,
                      detail=_clip(p.get("message_safe") or p.get("reason"), 100))
    return None


# ── 预计步骤 / 简单快路径 ──
_GREETING = re.compile(
    r"^\s*(你好|您好|hi|hello|hey|谢谢|感谢|再见|拜拜|好的|好|嗯|ok|在吗|早上好|晚上好)"
    r"[\s!！。,.，~]*$", re.I)
_TOOL_HINTS = re.compile(
    r"文件|写|改|删|创建|生成|做一个|做个|网页|页面|代码|程序|脚本|运行|执行|命令|"
    r"搜索|查一下|上网|最新|今天|现在几点|计算|算一下|报表|表格|excel|word|pdf|"
    r"\.(md|txt|html?|py|js|json|csv|xlsx?|docx?)\b|file|write|run|search|code", re.I)
_CODE_RUN = re.compile(r"代码|程序|脚本|示例|demo|运行|执行|code|script|run", re.I)
_SEARCH = re.compile(r"搜索|查一下|上网|最新|search|web", re.I)


def is_greeting(text: str) -> bool:
    """纯寒暄: 不找经验、不关联图谱, 直接答(首步最快)。"""
    return bool(_GREETING.match(text or ""))


def is_simple_fast_path(text: str, has_acceptance: bool = False) -> bool:
    """简单问答快路径: 短、无工具意图、无检查标准 → 跳过经验图扩展。
    拿不准就 False(宁可多找经验, 不漏学到的惯例)。"""
    t = (text or "").strip()
    return bool(t) and not has_acceptance and len(t) <= 60 and not _TOOL_HINTS.search(t)


def estimate_steps(text: str, has_acceptance: bool = False) -> int:
    """预计步数(粗估, 界面写「预计约 N 步」, 不是承诺)。"""
    t = text or ""
    if is_greeting(t) or is_simple_fast_path(t, has_acceptance):
        return 1
    steps = 2  # 思考 + 一次动作/回答
    if _CODE_RUN.search(t):
        steps += 1  # 写文件 + 运行
    if _SEARCH.search(t):
        steps += 1  # 搜索 + 打开/汇总
    if has_acceptance:
        steps += 1  # 检查
    return min(steps, 6)


def estimate_remaining_ms(elapsed_ms: int, steps_done: int,
                          expected_steps: int) -> int | None:
    """还要多久(粗估): 按已完成步的平均耗时推剩余步; 没完成步不瞎估。"""
    if steps_done <= 0 or expected_steps <= steps_done or elapsed_ms <= 0:
        return None
    return int(elapsed_ms / steps_done * (expected_steps - steps_done))


def format_elapsed(elapsed_ms: int) -> str:
    secs = max(0, int(elapsed_ms)) / 1000
    if secs < 60:
        return f"{secs:.0f} 秒" if secs >= 10 else f"{secs:.1f} 秒"
    return f"{int(secs // 60)} 分 {int(secs % 60)} 秒"
