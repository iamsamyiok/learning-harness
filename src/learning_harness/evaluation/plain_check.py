# -*- coding: utf-8 -*-
"""plain_check — 把用户用自己的话写的检查标准转成确定性验收(0.13.0)。

用户只需直接输入内容, 例如:
  文件 notes/todo.md 存在, 里面包含「买牛奶」; 回复里包含「完成」
能确定性判定的转成验收项; 判不了的原样记录并说明, 绝不伪造通过——
没有可判定项时验收为空, 结果记为未核实(unverified), 不学习。
旧版 JSON 写法仍兼容(高级用户/脚本)。
"""
from __future__ import annotations

import json
import re

_PATH_RE = re.compile(
    r"([\w.\-\u4e00-\u9fff]+(?:/[\w.\-\u4e00-\u9fff]+)*\."
    r"(?:md|txt|json|csv|html|py|js|ts|css|xml|ya?ml|toml|ini|log|png|jpg|pdf|docx?|xlsx?))",
    re.IGNORECASE)
_QUOTED_RE = re.compile(r"[「『“\"']([^「『“\"'」』”]{1,200})[」』”\"']")
_NEG_WORDS = ("不包含", "不要出现", "不能有", "不得出现", "没有", "不出现", "别出现")
_FILE_WORDS = ("文件", "里面", "内容", "写了", "写入")


def _clauses(text: str) -> list[str]:
    parts = re.split(r"[;；\n。]+", text)
    return [p.strip(" ,，、") for p in parts if p.strip(" ,，、")]


def parse_check_text(text: str | None) -> dict:
    """返回 {acceptance, understood:[人话说明], undecidable:[判不了的原话]}。"""
    raw = (text or "").strip()
    if not raw:
        return {"acceptance": {}, "understood": [], "undecidable": []}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return {"acceptance": data, "understood": ["按你填的检查办法核对"],
                        "undecidable": []}
        except ValueError:
            pass  # 不是合法 JSON 就按人话解析, 不报错吓用户
    acceptance: dict = {}
    understood: list[str] = []
    undecidable: list[str] = []
    counters: dict[str, int] = {}

    def add(kind: str, spec: dict, note: str) -> None:
        counters[kind] = counters.get(kind, 0) + 1
        key = kind if counters[kind] == 1 else f"{kind}_{counters[kind]}"
        acceptance[key] = spec
        understood.append(note)

    last_path = ""
    for clause in _clauses(raw):
        paths = _PATH_RE.findall(clause)
        path = paths[0] if paths else ""
        if path:
            last_path = path
        quoted = _QUOTED_RE.findall(clause)
        neg = any(w in clause for w in _NEG_WORDS)
        # 文件不存在
        if path and ("不存在" in clause or "删掉" in clause or "删除" in clause):
            add("file_not_exists", {"path": path}, f"文件 {path} 不存在")
            continue
        # 包含某段文字
        if quoted and ("包含" in clause or "有" in clause or "写" in clause or neg):
            for q in quoted:
                target_path = path or (last_path if any(w in clause for w in _FILE_WORDS) else "")
                if target_path:
                    kind = "file_not_contains" if neg else "file_contains"
                    add(kind, {"path": target_path, "text": q},
                        f"文件 {target_path} {'不' if neg else ''}包含「{q}」")
                else:
                    kind = "output_not_contains" if neg else "output_contains"
                    add(kind, {"text": q}, f"回复里{'不' if neg else ''}包含「{q}」")
            if path and "存在" in clause:
                add("file_exists", {"path": path}, f"文件 {path} 存在")
            continue
        # 文件存在/生成
        if path and any(w in clause for w in ("存在", "生成", "创建", "建好", "写好", "有这个文件")):
            add("file_exists", {"path": path}, f"文件 {path} 存在")
            continue
        if path and not quoted:
            # 只提到文件名, 默认检查它真的生成了
            add("file_exists", {"path": path}, f"文件 {path} 存在")
            continue
        undecidable.append(clause)
    return {"acceptance": acceptance, "understood": understood,
            "undecidable": undecidable}


def infer_task_type(goal: str) -> str:
    """用户不用再选类型: 按任务内容自动归类, 只用于帮它想起以前的经验。"""
    g = (goal or "").lower()
    rules = [
        ("code_task", ("代码", "函数", "脚本", "bug", "程序", "python", "javascript")),
        ("report_task", ("报表", "报告", "汇总", "统计", "excel", "csv")),
        ("writing_task", ("写一", "文章", "文案", "邮件", "通知", "总结")),
        ("file_task", ("文件", "创建", "保存", "整理", "文件夹", ".md", ".txt")),
        ("troubleshoot_task", ("排查", "故障", "报错", "为什么", "修复")),
    ]
    for kind, words in rules:
        if any(w in g for w in words):
            return kind
    return "general_task"
