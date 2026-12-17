# -*- coding: utf-8 -*-
"""文档一致性检查: 文档里以命令形式出现的子命令和 --参数, 必须真实存在于 CLI 解析器中;
文档之间的本地链接必须指向存在的文件; 版本号三处一致(pyproject/__init__/CHANGELOG);
不写死测试数量; README 无重复标题; 不残留旧版"人工审批才学习"的定位表述。
用法: python scripts/check_docs.py"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
for _stream in (sys.stdout, sys.stderr):      # Windows 管道默认 cp1252, 打印中文会崩
    _stream.reconfigure(encoding="utf-8", errors="replace")
from learning_harness.main import build_parser  # noqa: E402

DOCS = ["README.md", "README.zh-CN.md", "llms.txt", "AGENTS.md", "CHANGELOG.md",
        "docs/tutorial.md", "docs/tutorial.zh-CN.md", "docs/architecture.md",
        "docs/implementation-status.md", "docs/benchmark-results.md"]

parser = build_parser()
known = {"--version"}
for action in parser._actions:
    known.update(action.option_strings)
subparsers = parser._subparsers._group_actions[0]
subcmds = set(subparsers.choices)
for sp in subparsers.choices.values():
    for action in sp._actions:
        known.update(action.option_strings)

# 只认"命令形态": 行首(可带 $ 或 > 提示符)或反引号内的 learning-harness …
CMD_LINE = re.compile(r"^(?:[$>]\s*)?learning-harness\s+([a-z][a-z-]*)((?:\s+--[a-z][a-z0-9-]*)*)", re.M)
CMD_INLINE = re.compile(r"`(?:[$]\s*)?learning-harness\s+([a-z][a-z-]*)((?:\s+(?:--?[a-zA-Z][\w-]*|\"[^\"]*\"|'[^']*'|[^`\s]+))*)`")
problems = []
for name in DOCS:
    text = (ROOT / name).read_text(encoding="utf-8")
    seen = [(m.group(1), m.group(2)) for m in CMD_LINE.finditer(text)]
    seen += [(m.group(1), m.group(2)) for m in CMD_INLINE.finditer(text)]
    for cmd, flag_text in seen:
        if cmd not in subcmds:
            problems.append(f"{name}: 不存在的子命令 {cmd}")
        for flag in re.findall(r"(?<!\w)--?[a-z][a-z0-9-]*", flag_text):
            if flag not in known and not re.fullmatch(r"-\d", flag):
                problems.append(f"{name}: 子命令 {cmd} 没有参数 {flag}")
    for target in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"[a-z]+://", target) or target.startswith("#") or target.startswith("mailto:"):
            continue
        path = (ROOT / name).parent / target.split("#")[0]
        if not path.exists():
            problems.append(f"{name}: 失效的本地链接 {target}")

# 程序里给用户看的"下一步"提示, 也不允许出现不存在的命令形式
for path in sorted((ROOT / "src").rglob("*.py")):
    for m in re.finditer(r"learning-harness\s+(--[a-z][a-z-]*)", path.read_text(encoding="utf-8")):
        problems.append(f"{path.relative_to(ROOT)}: 提示用户运行不存在的 {m.group(0)}")


# ── 版本一致性: pyproject == __init__.__version__ == CHANGELOG 最新版本 ──
import tomllib
from learning_harness import __version__ as pkg_version
pyproject_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
m = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
changelog_version = m.group(1) if m else "(missing)"
if not (pyproject_version == pkg_version == changelog_version):
    problems.append(
        f"版本号不一致: pyproject={pyproject_version} __init__={pkg_version} "
        f"CHANGELOG={changelog_version}")

# ── 不写死测试数量 / 无重复标题 / 无过时定位 ──
STALE_PHRASES = [
    "Nothing enters memory until you approve",
    "only after human approval",
    "Nothing is learned without your approval",
    "没有你的批准就不算学习",
    "你批准后才成为记忆",
    "a shell / command-execution tool;",   # shell 已实现, 不能再列入未实现
]
for name in DOCS:
    text = (ROOT / name).read_text(encoding="utf-8")
    if name != "CHANGELOG.md" and re.search(r"\b\d+ tests\b|测试集（\d+|suite \(\d+|\(\d+ tests\)", text):
        problems.append(f"{name}: 写死了测试数量(会漂移, 请改为不写数字)")
    if name in ("README.md", "README.zh-CN.md"):
        headings = [h.strip() for h in re.findall(r"^#{2,3} (.+)$", text, re.M)]
        for h in sorted({h for h in headings if headings.count(h) > 1}):
            problems.append(f"{name}: 重复标题 {h!r}")
    if name not in ("CHANGELOG.md", "docs/benchmark-results.md"):
        for phrase in STALE_PHRASES:
            if phrase in text:
                problems.append(f"{name}: 残留过时表述 {phrase!r}")

print(f"检查 {len(DOCS)} 份文档 · CLI 子命令 {len(subcmds)} 个 · 参数 {len(known)} 个")
print("问题:", len(problems))
for p in problems:
    print("  ", p)
sys.exit(1 if problems else 0)
