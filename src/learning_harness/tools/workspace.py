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
import uuid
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
    raw = target.read_bytes()
    # Windows 常见 GBK/cp936 文件: UTF-8 严格解码失败时回退 GBK, 避免乱码
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gbk")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
    if len(text) > limit:
        return text[:limit] + f"\n[…已截断, 共 {len(text)} 字符…]"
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
    env = {**_ALLOWED_NAMES, **_ALLOWED_FUNCS}
    result = eval(compile(tree, "<calculator>", "eval"), {"__builtins__": {}}, env)
    if isinstance(result, complex) or (isinstance(result, float) and
                                       (math.isnan(result) or math.isinf(result))):
        raise ValueError("结果不是有限实数")
    return result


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
    env = {**os.environ, "FREEHAND_NTFY": "0", "FREEHAND_DEPTH": "1"}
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
    data = target.read_text(encoding="utf-8")
    old, new = args["old_string"], args["new_string"]
    if not old:
        raise ToolError("old_string 不能为空")
    n = data.count(old)
    if n == 0:
        raise ToolError(f"old_string 未找到(精确匹配)。文件共 {len(data)} 字符 — "
                        "先用 workspace.read_file 确认内容, 加长上下文再试")
    if n > 1:
        raise ToolError(f"old_string 出现 {n} 次, 不是唯一匹配 — 加长上下文使其唯一")
    new_data = data.replace(old, new, 1)
    _backup_before_write(workspace_root, target, args)
    atomic_write_bytes(target, new_data.encode("utf-8"))
    note = args.get("_backup_note", "")
    return (f"edited {args['path']}: 1 处替换 · 文件 {len(data)} → {len(new_data)} 字符"
            + (f"({note})" if note else ""))


@tool("workspace.grep",
      "在工作区内用正则搜索文本文件, 返回 文件:行号:内容 列表。跳过 .git/node_modules/.venv/"
      "__pycache__ 与二进制文件。glob 可限定文件名模式(如 '*.md')。",
      args={"pattern": ("str", True), "subdir": ("str", False),
            "glob": ("str", False), "max_results": ("int", False)},
      risk="low", side_effects=False, approval="never", idempotent=True)
def grep_files(workspace_root: str, args: dict) -> str:
    import fnmatch
    import re as _re3
    try:
        pat = _re3.compile(args["pattern"])
    except _re3.error as e:
        raise ToolError(f"正则不合法: {e}")
    base = resolve_in_workspace(workspace_root, args.get("subdir", "."), must_exist=True)
    glob = args.get("glob") or ""
    cap = max(1, min(int(args.get("max_results", 50)), 200))
    out: list[str] = []
    for p in _walk_files(base):
        if glob and not fnmatch.fnmatch(p.name, glob):
            continue
        try:
            with open(p, "rb") as fh:
                if 0 in fh.read(1024):
                    continue                       # 二进制跳过(字节值 0 = NUL)
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = p.relative_to(Path(workspace_root).resolve()).as_posix()
        for ln, line in enumerate(text.splitlines(), 1):
            if pat.search(line):
                out.append(f"{rel}:{ln}: {line.strip()[:200]}")
                if len(out) >= cap:
                    out.append(f"[…已达上限 {cap} 条, 截断]")
                    return chr(10).join(out)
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
