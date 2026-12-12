# -*- coding: utf-8 -*-
"""文档一致性检查: 文档里以命令形式出现的子命令和 --参数, 必须真实存在于 CLI 解析器中;
文档之间的本地链接必须指向存在的文件。用法: python scripts/check_docs.py"""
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

print(f"检查 {len(DOCS)} 份文档 · CLI 子命令 {len(subcmds)} 个 · 参数 {len(known)} 个")
print("问题:", len(problems))
for p in problems:
    print("  ", p)
sys.exit(1 if problems else 0)
