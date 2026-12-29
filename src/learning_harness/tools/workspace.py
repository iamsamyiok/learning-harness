# -*- coding: utf-8 -*-
"""workspace — 内置安全工具(§15.3)。

MVP 工具面(§13): 只读文件工具 + 安全计算器 + 时钟 + 受控写入 + freehand 委托。
不注册任意 shell —— 这是规范的 MVP 要求, 不是遗漏。
工具输出一律视为不可信数据; 工具函数只返回字符串或抛 ToolError/ToolUncertain。
"""
from __future__ import annotations

import ast
import datetime
import math
import os
import re
import subprocess
import time
from pathlib import Path

from ..core.fsutil import atomic_write_bytes

TOOLS: dict[str, dict] = {}
_WIN_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                 | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)})


class ToolError(Exception):
    """工具执行失败(结果确定)。"""


class ToolUncertain(Exception):
    """副作用无法确认(超时/中断)。调用方不得自动重放。"""


def tool(name, description, args=None, risk="low", side_effects=False,
         approval="never", idempotent=True):
    """approval: never | overwrite(覆盖已有文件时) | always"""
    def deco(fn):
        TOOLS[name] = {
            "fn": fn, "description": description, "args": args or {}, "risk": risk,
            "side_effects": side_effects, "approval": approval, "idempotent": idempotent,
        }
        return fn
    return deco


def validate_args(spec: dict, args: dict) -> tuple[dict, list[str], list[str]]:
    """按工具参数 Schema 校验(§23.1): 未知字段剔除; 缺必填/类型不符 → 错误。
    返回 (干净参数, 错误列表, 被剔除的字段)。"""
    clean: dict = {}
    errors: list[str] = []
    dropped: list[str] = []
    checks = {
        "str": lambda v: isinstance(v, str),
        "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "bool": lambda v: isinstance(v, bool),
        "dict": lambda v: isinstance(v, dict),
        "list": lambda v: isinstance(v, list),
    }
    for key, value in (args or {}).items():
        if key not in spec:
            dropped.append(key)
            continue
        typ, _req = spec[key]
        if not checks[typ](value):
            errors.append(f"参数 {key} 应为 {typ}")
            continue
        clean[key] = value
    # 弱模型参数名拼写修复(2026-12-29 实测 "Bpath" 被剔除后缺 path,
    # 绕一轮): 被剔除的键与缺失必填键近似(后缀相同或编辑距离<=2)时
    # 改名采用, 类型仍按规格校验; 不近似不猜。
    def _dist(a: str, b: str) -> int:
        dp = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            prev, dp[0] = dp[0], i
            for j, cb in enumerate(b, 1):
                prev, dp[j] = dp[j], min(dp[j] + 1, dp[j - 1] + 1,
                                         prev + (ca != cb))
        return dp[-1]

    for key, (typ, required) in spec.items():
        if required and key not in clean:
            for bad in list(dropped):
                if (bad.lower().endswith(key.lower())
                        or _dist(bad.lower(), key.lower()) <= 2) \
                        and checks[typ]((args or {})[bad]):
                    clean[key] = args[bad]
                    dropped.remove(bad)
                    break
    for key, (_typ, required) in spec.items():
        if required and key not in clean:
            errors.append(f"缺少必填参数 {key}")
    return clean, errors, dropped


def _backup_before_write(workspace_root: str, target: Path, args: dict) -> None:
    """0.14.0: 改文件前把旧版本备份到数据目录(可回滚)。备份失败不阻断写入,
    但会在返回里如实说明 —— 调用方通过 args['_backup_note'] 读取。"""
    ctx = args.get("_ctx") or {}
    backup_dir = ctx.get("backup_dir")
    if not backup_dir or not target.exists() or not target.is_file():
        return
    try:
        import hashlib as _h
        import shutil as _sh
        import time as _t
        rel = target.relative_to(Path(workspace_root).resolve()).as_posix()
        digest = _h.sha256(rel.encode()).hexdigest()[:12]
        dest_dir = Path(backup_dir) / digest
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = _t.strftime("%Y%m%d-%H%M%S")
        dest = dest_dir / f"{stamp}-{target.name}"
        n = 1
        while dest.exists():
            dest = dest_dir / f"{stamp}-{n}-{target.name}"; n += 1
        _sh.copy2(target, dest)
        (dest_dir / "origin.txt").write_text(rel, encoding="utf-8")
        args["_backup_note"] = f"旧版本已备份(可回滚): {rel}"
        # 只保留最近 20 个版本
        versions = sorted(dest_dir.iterdir(), key=lambda x: x.stat().st_mtime)
        for old in versions[:-21]:
            if old.name != "origin.txt":
                old.unlink(missing_ok=True)
    except Exception:
        args["_backup_note"] = "旧版本备份失败, 这次修改无法回滚"


def _walk_files(base: Path):
    """遍历工作区文件: 目录排序(跨文件系统确定), 跳过符号链接文件/目录
    (区内链接指向区外时 walk 会照读, 绕过 resolve 的逃逸校验)。"""
    for r, ds, fs in os.walk(base):
        ds[:] = sorted(d for d in ds
                       if d not in (".git", "node_modules", "__pycache__",
                                    ".venv", "__pypackages__")
                       and not (Path(r) / d).is_symlink())
        for f in sorted(fs):
            p = Path(r) / f
            if p.is_symlink():
                continue
            yield p


def _decode_text(raw: bytes) -> tuple[str, str]:
    """解码用户文件字节, 返回 (文本, 编码)。Windows 中文文件常见三种:
    UTF-8(可带 BOM)、记事本旧「Unicode」UTF-16 带 BOM、Excel/旧程序的
    GBK/cp936。读/编/搜必须同一口径, 否则能读不能编、搜不到。
    编辑时按返回编码写回, 保留原编码不惊扰 Excel 等下游程序。"""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    try:
        text = raw.decode("utf-8-sig")
        return text, ("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("gb18030"), "gb18030"   # GBK 超集, 生僻字不丢
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), "utf-8"


def resolve_in_workspace(workspace_root: str, rel: str, must_exist: bool = False) -> Path:
    """把相对路径解析到授权工作区内; 拒绝目录穿越、绝对路径越界、符号链接逃逸(TOOL-005)。"""
    root = Path(workspace_root).resolve()
    # Windows 保留名/ADS/尾随点空格: POSIX 上能建、Windows 上抛错或静默改名,
    # 两平台统一拒绝, 行为一致且不让隐藏流绕过可见文件
    for seg in re.split(r"[/\\]", str(rel)):
        if not seg or seg in (".", ".."):
            continue
        if ":" in seg and not re.fullmatch(r"[A-Za-z]:", seg):
            raise ToolError(f"路径不合法(不能含冒号): {rel}")
        if seg != seg.rstrip(". "):
            raise ToolError(f"路径不合法(不能以点或空格结尾): {rel}")
        if seg.split(".")[0].upper() in _WIN_RESERVED:
            raise ToolError(f"路径不合法(Windows 保留名): {rel}")
    candidate = Path(rel)
    target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if target != root and not target.is_relative_to(root):
        raise ToolError(f"路径超出授权工作区: {rel}")
    if must_exist and not target.exists():
        raise ToolError(f"文件不存在: {rel}")
    return target


@tool("workspace.list_files", "列出授权工作区内的文件(相对路径 + 大小)。可用 subdir 限定子目录。",
      args={"subdir": ("str", False), "limit": ("int", False)})
def list_files(workspace_root: str, args: dict) -> str:
    root = Path(workspace_root).resolve()
    base = resolve_in_workspace(workspace_root, args.get("subdir", "."), must_exist=True)
    limit = max(1, min(int(args.get("limit", 200)), 1000))
    out: list[str] = []
    for p in _walk_files(base):
        try:
            size = p.stat().st_size
        except OSError:
            continue
        out.append(f"{p.relative_to(root).as_posix()} ({size} B)")
        if len(out) >= limit:
            return "\n".join(out)
    return "\n".join(out) if out else "(空目录)"


@tool("workspace.read_file", "读取授权工作区内的文本文件。limit 为最多读取的字符数。",
      args={"path": ("str", True), "limit": ("int", False)})
def read_file(workspace_root: str, args: dict) -> str:
    target = resolve_in_workspace(workspace_root, args["path"], must_exist=True)
    if not target.is_file():
        raise ToolError(f"不是文件: {args['path']}")
    limit = max(1, min(int(args.get("limit", 20_000)), 200_000))
    # 只读需要的字节量: 全量 read_bytes 遇大文件(日志/视频)会 OOM 拖死
    # (2026-12-30 探针); 每字符至多 4 字节, 读 limit*4 足够截断判定
    size = target.stat().st_size
    with target.open("rb") as fh:
        raw = fh.read(limit * 4 + 1024)
    if 0 in raw[:1024] and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ToolError(f"二进制文件不能按文本读: {args['path']}"
                        f"({size} B)。可用 grep 搜文本或 shell 查看类型。")
    text, _enc = _decode_text(raw)
    if len(text) > limit or size > len(raw):
        total = f"共 {len(text)} 字符" if size <= len(raw) else f"文件共 {size} B"
        return text[:limit] + f"\n[…已截断, {total}…]"
    return text


@tool("workspace.write_file", "在授权工作区内新建文本文件(UTF-8)。覆盖已有文件必须显式传 overwrite=true, "
      "且默认需要用户审批。",
      args={"path": ("str", True), "content": ("str", True), "overwrite": ("bool", False)},
      risk="medium", side_effects=True, approval="overwrite", idempotent=True)
def write_file(workspace_root: str, args: dict) -> str:
    target = resolve_in_workspace(workspace_root, args["path"])
    if target.exists() and not args.get("overwrite", False):
        raise ToolError(f"文件已存在: {args['path']}。覆盖需要 overwrite=true(并会触发审批)。")
    _backup_before_write(workspace_root, target, args)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = args["content"].encode("utf-8")
    atomic_write_bytes(target, data)  # 唯一 tmp + replace 重试(fsutil)
    note = args.get("_backup_note", "")
    return f"wrote {len(data)} bytes → {args['path']}" + (f"({note})" if note else "")


# ── 安全计算器: AST 白名单, 禁止属性访问/导入/任意函数 ──
_ALLOWED_NODES = (ast.Expression, ast.Constant, ast.BinOp, ast.UnaryOp, ast.Load,
                  ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
                  ast.USub, ast.UAdd, ast.Call, ast.Name)
_ALLOWED_NAMES = {"pi": math.pi, "e": math.e, "tau": math.tau}
_ALLOWED_FUNCS = {"abs": abs, "round": round, "min": min, "max": max, "sqrt": math.sqrt,
                  "floor": math.floor, "ceil": math.ceil, "log": math.log, "log10": math.log10}


def safe_eval(expr: str) -> float:
    """只接受数值字面量、算术运算、白名单常量与白名单函数。"""
    if len(expr) > 500:
        raise ValueError("表达式过长")
    tree = ast.parse(expr, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise ValueError(f"禁止的表达节点: {type(node).__name__}")
        if isinstance(node, ast.Constant) and (isinstance(node.value, bool)
                                               or not isinstance(node.value, (int, float))):
            raise ValueError("只允许数值常量")
        if isinstance(node, ast.Name) and node.id not in _ALLOWED_NAMES \
                and node.id not in _ALLOWED_FUNCS:
            raise ValueError(f"未知名称: {node.id}")
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id in _ALLOWED_FUNCS):
                raise ValueError("禁止的函数调用")
            if node.keywords:
                raise ValueError("禁止关键字参数")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow) \
                and isinstance(node.right, ast.Constant) \
                and abs(node.right.value) > 1000:
            raise ValueError("指数过大")
    # 逐节点求值并给中间结果设上限: 只查字面指数挡不住嵌套幂
    # (9**9**9 的外层指数不是字面量, 会算出天文数字挂死工具)。
    _MAX_BITS = 4096

    def _check(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("结果不是有限实数")
        if isinstance(v, int) and v.bit_length() > _MAX_BITS:
            raise ValueError("结果过大")
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            raise ValueError("结果不是有限实数")
        return v

    def _eval(node):
        if isinstance(node, ast.Constant):
            return _check(node.value)
        if isinstance(node, ast.Name):
            return _ALLOWED_NAMES[node.id]
        if isinstance(node, ast.UnaryOp):
            v = _eval(node.operand)
            return _check(-v if isinstance(node.op, ast.USub) else +v)
        if isinstance(node, ast.Call):
            args = [_eval(a) for a in node.args]
            if node.func.id == "round" and len(args) > 1 \
                    and abs(args[1]) > 100:
                raise ValueError("round 小数位过大")
            return _check(_ALLOWED_FUNCS[node.func.id](*args))
        if isinstance(node, ast.BinOp):
            left, right = _eval(node.left), _eval(node.right)
            if isinstance(node.op, ast.Pow):
                if isinstance(right, (int, float)) and abs(right) > 1000:
                    raise ValueError("指数过大")
                # 计算前估算位数, 不先算出天文数字再拒绝
                if isinstance(left, int) and isinstance(right, int) \
                        and right > 0 and abs(left) > 1 \
                        and right * max(1, abs(left).bit_length()) > _MAX_BITS:
                    raise ValueError("结果过大")
                if isinstance(left, float) and isinstance(right, (int, float)) \
                        and left != 0 and right > 0 \
                        and right * math.log10(abs(left)) > 308:
                    raise ValueError("结果过大")
            if isinstance(node.op, ast.Mult) \
                    and isinstance(left, int) and isinstance(right, int) \
                    and left.bit_length() + right.bit_length() > _MAX_BITS:
                raise ValueError("结果过大")
            ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
                   ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
                   ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
                   ast.Pow: lambda a, b: a ** b}
            return _check(ops[type(node.op)](left, right))
        raise ValueError(f"禁止的表达节点: {type(node).__name__}")

    return _eval(tree.body)


@tool("calculator", "安全数值计算: 四则运算、幂、min/max/abs/round/sqrt/floor/ceil/log。"
      "不允许任何代码执行。",
      args={"expression": ("str", True)})
def calculator(workspace_root: str, args: dict) -> str:
    try:
        value = safe_eval(str(args["expression"]).strip())
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError) as e:
        raise ToolError(f"calculator error: {e}")
    return repr(value) if isinstance(value, float) else str(value)


@tool("current_time", "返回当前 UTC 时间与本机本地时间(ISO 8601)。", args={})
def current_time(workspace_root: str, args: dict) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    local = now.astimezone()
    return f"UTC: {now.isoformat()}\nLocal({local.tzinfo}): {local.isoformat()}"


@tool("freehand.delegate_task", "把一个自包含的编码任务委托给 freehand-rs agent 执行(分钟级, 可能修改工作区文件)。"
      "prompt 必须完整自包含。freehead 自带危险命令门禁。",
      args={"prompt": ("str", True), "timeout_s": ("int", False)},
      risk="medium", side_effects=True, approval="never", idempotent=False)
def delegate_task(workspace_root: str, args: dict) -> str:
    ctx = args.get("_ctx", {})
    exe = ctx.get("freehand_exe", "")
    if not exe or not os.path.isfile(exe):
        raise ToolError("freehand-rs 未配置: 请在 config.json 设置 freehand_exe, "
                        "或改用本 harness 的文件工具完成任务。")
    timeout = max(10, min(int(args.get("timeout_s", 600)), 1800))
    from .shell import _child_env  # 脱敏环境, 外部 agent 不继承密钥
    env = {**_child_env(), "FREEHAND_NTFY": "0", "FREEHAND_DEPTH": "1"}
    try:
        proc = subprocess.run(
            [exe, "-p", str(args["prompt"])], cwd=workspace_root, env=env,
            capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolUncertain(f"freehand-rs 超过 {timeout}s 未返回; 它可能已修改工作区文件, 结果不确定, 不会自动重放。")
    except OSError as e:
        raise ToolError(f"freehand-rs 启动失败: {e}")
    out = (proc.stdout + "\n" + proc.stderr).strip()
    if len(out) > 8000:
        out = out[:4000] + "\n[…省略…]\n" + out[-3800:]
    tail = f"\n[freehand exit code: {proc.returncode}]"
    return (out or "[freehand 无输出]") + tail


@tool("workspace.delete_file",
      "删除授权工作区内的一个文件。删除前自动备份旧版本到数据目录(可回滚)。"
      "工作文件夹内默认放行, 不弹确认。",
      args={"path": ("str", True)},
      risk="medium", side_effects=True, approval="never", idempotent=True)
def delete_file(workspace_root: str, args: dict) -> str:
    target = resolve_in_workspace(workspace_root, args["path"], must_exist=True)
    if not target.is_file():
        raise ToolError(f"不是文件, 不删文件夹: {args['path']}")
    _backup_before_write(workspace_root, target, args)
    target.unlink()
    note = args.get("_backup_note", "")
    return f"deleted {args['path']}" + (f"({note})" if note else "")


@tool("workspace.edit",
      "在**已存在**的文本文件里做精确替换: old_string 必须恰好出现一次, 否则拒绝(防误伤)。"
      "比整文件重写省 token。修改已存在文件需审批(与覆盖同语义)。",
      args={"path": ("str", True), "old_string": ("str", True), "new_string": ("str", True)},
      risk="high", side_effects=True, approval="overwrite", idempotent=False)
def edit_file(workspace_root: str, args: dict) -> str:
    target = resolve_in_workspace(workspace_root, args["path"], must_exist=True)
    data, enc = _decode_text(target.read_bytes())
    old, new = args["old_string"], args["new_string"]
    if not old:
        raise ToolError("old_string 不能为空")
    # Windows CRLF 文件: 模型几乎总是用 \n 写 old_string, 精确匹配必失败
    # 且报错误导(内容明明在)。统一按 \n 匹配, 写回保留原换行风格。
    newline = "\r\n" if "\r\n" in data else ("\r" if "\r" in data else "\n")
    if newline != "\n":
        norm = data.replace("\r\n", "\n").replace("\r", "\n")
        old_n = old.replace("\r\n", "\n").replace("\r", "\n")
        new_n = new.replace("\r\n", "\n").replace("\r", "\n")
    else:
        norm, old_n, new_n = data, old, new
    n = norm.count(old_n)
    if n == 0:
        raise ToolError(f"old_string 未找到(精确匹配)。文件共 {len(data)} 字符 — "
                        "先用 workspace.read_file 确认内容, 加长上下文再试")
    if n > 1:
        raise ToolError(f"old_string 出现 {n} 次, 不是唯一匹配 — 加长上下文使其唯一")
    new_norm = norm.replace(old_n, new_n, 1)
    new_data = new_norm.replace("\n", newline) if newline != "\n" else new_norm
    _backup_before_write(workspace_root, target, args)
    atomic_write_bytes(target, new_data.encode(enc))  # 保留原编码(GBK/UTF-16/BOM)
    note = args.get("_backup_note", "")
    enc_note = "" if enc == "utf-8" else f" · 原编码 {enc} 已保留"
    if newline == "\r\n":
        enc_note += " · CRLF 换行已保留"
    return (f"edited {args['path']}: 1 处替换 · 文件 {len(data)} → {len(new_data)} 字符"
            + enc_note + (f"({note})" if note else ""))


def check_regex_safety(pattern: str) -> str | None:
    """灾难性回溯静态检查: 量化组内含可变量词((a+)+、(\\w+\\s?)*)或
    重叠分支((a|aa)+)时, 一行不匹配文本就能让 re 指数回溯挂死;
    执行器超时只是弃权, daemon 线程持 GIL 继续烧 CPU(2026-12-30
    探针 (a+)+$ 搜 a*60+b 挂 >60s)。固定长度内层((\\d{4})+)与
    首字不同的分支((foo|bar)+)安全放行。返回拒绝原因或 None。"""
    import re as _re
    s = str(pattern or "")
    # 逐字扫描: 跳过转义与字符类, 记录组栈 (body_start)
    stack: list[int] = []
    i, n = 0, len(s)
    groups: list[tuple[str, str]] = []  # (body, quantifier)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            i += 1
            if i < n and s[i] == "^":
                i += 1
            if i < n and s[i] == "]":
                i += 1
            while i < n and s[i] != "]":
                i += 2 if s[i] == "\\" else 1
            i += 1
            continue
        if c == "(":
            stack.append(i)
        elif c == ")" and stack:
            start = stack.pop()
            body = s[start + 1:i]
            rest = s[i + 1:]
            m = _re.match(r"(\+|\*|\{\d*,\d*\}|\{\d+\})", rest)
            if m:
                groups.append((body, m.group(1)))
        i += 1
    for body, quant in groups:
        if quant.startswith("{"):
            inner = quant[1:-1]
            if "," not in inner:
                continue  # {n} 固定重复, 不指数
            lo, _, hi = inner.partition(",")
            if hi and lo == hi:
                continue
        # 去掉组头 (?: (?= (?P<name> 等, 只看组体
        b = _re.sub(r"^\?(?::|=|!|<=|<!|P<[^>]+>|P=[^)]+|[a-zA-Z-]+:)", "", body)
        # 组体内可变量词: + * ? 或 {m,n}(m≠n/无上限); 转义与类内不算
        cleaned = _re.sub(r"\\.", "", b)
        cleaned = _re.sub(r"\[[^\]]*\]", "[]", cleaned)
        if _re.search(r"[+*?]", cleaned):
            return "嵌套量词可能灾难性回溯"
        for m in _re.finditer(r"\{(\d*),(\d*)\}", cleaned):
            if not (m.group(2) and m.group(1) == m.group(2)):
                return "嵌套量词可能灾难性回溯"
        # 重叠分支: 顶层 | 分支首原子相同/互为前缀/类转义相交
        branches, depth, cur = [], 0, ""
        j = 0
        while j < len(b):
            ch = b[j]
            if ch == "\\" and j + 1 < len(b):
                cur += b[j:j + 2]; j += 2; continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if ch == "|" and depth == 0:
                branches.append(cur); cur = ""
            else:
                cur += ch
            j += 1
        branches.append(cur)
        if len(branches) > 1:
            def first_atom(br: str) -> str:
                br = br.lstrip("^")
                if br.startswith("\\") and len(br) > 1:
                    return "\\" + br[1].lower() if br[1] in "dwsDWS" else br[:2]
                if br.startswith("["):
                    return "["
                return br[:1]
            atoms = [first_atom(br) for br in branches if br]
            class_atoms = {"\\d", "\\w", "\\s", "\\D", "\\W", "\\S", "["}
            for x in range(len(atoms)):
                for y in range(x + 1, len(atoms)):
                    if atoms[x] == atoms[y] or (
                            atoms[x] in class_atoms
                            and atoms[y] in class_atoms):
                        return "量化组重叠分支可能灾难性回溯"
    return None


@tool("workspace.grep",
      "在工作区内用正则搜索文本文件, 返回 文件:行号:内容 列表。跳过 .git/node_modules/.venv/"
      "__pycache__ 与二进制文件。glob 可限定文件名模式(如 '*.md')。",
      args={"pattern": ("str", True), "subdir": ("str", False),
            "glob": ("str", False), "max_results": ("int", False)},
      risk="low", side_effects=False, approval="never", idempotent=True)
def grep_files(workspace_root: str, args: dict) -> str:
    import fnmatch
    import re as _re3
    danger = check_regex_safety(args["pattern"])
    if danger:
        raise ToolError(f"正则被拒绝: {danger}。请改写为等价的非嵌套形式"
                        "(如 (a+)+ 改 a+), 或用字面文本搜索")
    try:
        pat = _re3.compile(args["pattern"])
    except _re3.error as e:
        raise ToolError(f"正则不合法: {e}")
    base = resolve_in_workspace(workspace_root, args.get("subdir", "."), must_exist=True)
    glob = args.get("glob") or ""
    cap = max(1, min(int(args.get("max_results", 50)), 200))
    out: list[str] = []
    skipped_big = 0
    for p in _walk_files(base):
        if glob and not fnmatch.fnmatch(p.name, glob):
            continue
        try:
            if p.stat().st_size > 8 * 1024 * 1024:
                skipped_big += 1  # 大文件全量读会拖死, 跳过并明示
                continue
            raw = p.read_bytes()
            # 二进制跳过(NUL); UTF-16 文本带 BOM 且含 NUL, 不算二进制
            if 0 in raw[:1024] and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            text, _enc = _decode_text(raw)   # GBK/UTF-16 中文也能搜到
        except OSError:
            continue
        rel = p.relative_to(Path(workspace_root).resolve()).as_posix()
        for ln, line in enumerate(text.splitlines(), 1):
            if pat.search(line):
                out.append(f"{rel}:{ln}: {line.strip()[:200]}")
                if len(out) >= cap:
                    out.append(f"[…已达上限 {cap} 条, 截断]")
                    return chr(10).join(out)
    if skipped_big:
        out.append(f"[跳过 {skipped_big} 个 >8MB 大文件, 未搜索]")
    return chr(10).join(out) if out else "(无匹配)"


@tool("workspace.find_files",
      "按文件名模式在工作区内找文件(如 '*.md'、'report*'), 返回相对路径列表。",
      args={"pattern": ("str", True), "subdir": ("str", False), "limit": ("int", False)})
def find_files(workspace_root: str, args: dict) -> str:
    import fnmatch
    root = Path(workspace_root).resolve()
    base = resolve_in_workspace(workspace_root, args.get("subdir", "."), must_exist=True)
    limit = max(1, min(int(args.get("limit", 100)), 500))
    out: list[str] = []
    for p in _walk_files(base):
        if fnmatch.fnmatch(p.name, args["pattern"]):
            out.append(p.relative_to(root).as_posix())
            if len(out) >= limit:
                return "\n".join(out)
    return "\n".join(out) if out else "(没找到匹配的文件)"
