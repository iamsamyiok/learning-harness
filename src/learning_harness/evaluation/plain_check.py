# -*- coding: utf-8 -*-
"""plain_check — 把用户用自己的话写的检查标准转成确定性验收(0.13.0)。

用户只需直接输入内容, 例如:
  文件 notes/todo.md 存在, 里面包含「买牛奶」; 回复里包含「完成」
能确定性判定的转成验收项; 判不了的原样记录并说明, 绝不伪造通过——
没有可判定项时验收为空, 结果记为未核实(unverified), 不学习。
旧版 JSON 写法仍兼容(高级用户/脚本)。

0.15.2(真实交互复盘): 用户填了「实际例子编程计算」却被告知"没填检查
标准"。现在区分三种状态: 没填(empty)/ 能判定(decidable)/
填了但没法自动判定(undecidable, 给改写提示)。编程/计算/例子类意图
自动生成可判定检查: 写出代码文件且真实运行成功(code_example_ran),
而不是把用户的话丢掉。
"""
from __future__ import annotations

import json
import re

_PATH_RE = re.compile(
    r"([\w.\-\u4e00-\u9fff]+(?:[/\\][\w.\-\u4e00-\u9fff]+)*\."
    r"(?:md|txt|json|csv|html|py|js|ts|css|xml|ya?ml|toml|ini|log|png|jpg|pdf|docx?|xlsx?))",
    re.IGNORECASE)
_QUOTED_RE = re.compile(r"[「『“\"']([^「『“\"'」』”]{1,200})[」』”\"']")
_NEG_WORDS = ("不包含", "不要包含", "不能包含", "别包含", "不要出现", "不能有", "不得出现", "禁止出现", "没有", "不出现", "别出现")
_FILE_WORDS = ("文件", "里面", "内容", "写了", "写入")

# 编程实作意图: 明确要"写代码/编程/脚本", 或"例子/示例/演示 + 计算/运行"。
# 只说"例子"不算(写作举例不该被逼着写代码); 只问"什么是编程"也不算
# (概念问答), 必须带实作动词或计算要求。
_CODE_WORDS = ("编程", "代码", "脚本", "写程序", "程序实现", "code", "script")
_EXAMPLE_WORDS = ("例子", "示例", "演示", "实际例子", "example", "demo")
_CALC_WORDS = ("计算", "算出", "求解", "运行", "跑一下", "执行", "compute", "calculate", "run")
_CONCEPT_ONLY = ("什么是", "是什么", "介绍一下", "有哪些", "区别", "原理")

UNDECIDABLE_HINT = ("你填的检查标准没法自动判定, 这次先按未自动验证处理, "
                   "不影响使用。下次可以这样写, 它就能自己核对: "
                   "「文件 demo.py 存在」或「回复里包含「完成」」或"
                   "「用编程例子实际计算」。")


def wants_code_example(*texts: str | None) -> bool:
    """任务/检查标准是否要求编程实作例子(写代码文件并真实运行)。"""
    text = " ".join(t or "" for t in texts).lower()
    if not text.strip():
        return False
    has_code = any(w in text for w in _CODE_WORDS)
    has_example = any(w in text for w in _EXAMPLE_WORDS)
    has_calc = any(w in text for w in _CALC_WORDS)
    if has_code and (has_example or has_calc):
        return True
    if has_example and has_calc:
        return True
    # 明确实作动词 + 代码词: "帮我写个脚本处理…" "用代码实现…"
    if has_code and any(w in text for w in ("写", "用", "实现", "做", "生成", "实际")):
        # 纯概念问答不逼写代码: "什么是编程" / "代码有哪些风格"
        if any(w in text for w in _CONCEPT_ONLY) and not (has_example or has_calc):
            return False
        return True
    return False


def _clauses(text: str) -> list[str]:
    parts = re.split(r"[;；\n。]+", text)
    return [p.strip(" ,，、") for p in parts if p.strip(" ,，、")]


def parse_check_text(text: str | None, goal: str | None = None) -> dict:
    """返回 {acceptance, understood, undecidable, state, hint}。

    state: empty(没填) | decidable(能自动判定) | undecidable(填了但判不了)。
    goal 参与意图识别: 检查标准写了编程计算意图, 或没填标准但任务本身
    明确要求编程例子实际计算, 都自动生成 code_example_ran 检查。
    """
    raw = (text or "").strip()
    if not raw:
        if wants_code_example(goal):
            return {"acceptance": {"code_example_ran": {}},
                    "understood": ["按你的要求自动检查: 写了代码文件, 并且真实运行成功"],
                    "undecidable": [], "state": "decidable", "hint": ""}
        return {"acceptance": {}, "understood": [], "undecidable": [],
                "state": "empty", "hint": ""}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data:
                from .acceptance import AcceptanceCriteria
                try:
                    AcceptanceCriteria(data)  # 未知类型/空字段不算能判定
                except ValueError:
                    return {"acceptance": {}, "understood": [],
                            "undecidable": [raw], "state": "undecidable",
                            "hint": UNDECIDABLE_HINT}
                return {"acceptance": data, "understood": ["按你填的检查办法核对"],
                        "undecidable": [], "state": "decidable", "hint": ""}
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
        path = paths[0].replace("\\", "/") if paths else ""  # Windows 反斜杠路径统一
        if path:
            last_path = path
        quoted = _QUOTED_RE.findall(clause)
        neg = any(w in clause for w in _NEG_WORDS)
        # 混合句「包含「完成」，不要包含「失败」」: 否定只管它后面那个引号,
        # 按每个引号前一段文字判定, 不能整句一刀切(第79轮探针实证)
        _segments = _QUOTED_RE.split(clause)  # [引号前, 引号内, 两引号间, ...]
        _quote_negs = [any(w in (_segments[2 * i] if 2 * i < len(_segments) else "")
                           for w in _NEG_WORDS)
                       for i in range(len(quoted))]
        # 编程例子实际计算: 自动转成"代码文件存在 + 真实运行成功"
        if wants_code_example(clause) or (wants_code_example(goal) and
                                          any(w in clause for w in _EXAMPLE_WORDS + _CALC_WORDS)):
            if "code_example_ran" not in acceptance:
                add("code_example_ran", {},
                    "写了代码文件, 并且真实运行成功(不是只列概念)")
            continue
        # 文件不存在
        if path and ("不存在" in clause or "删掉" in clause or "删除" in clause):
            add("file_not_exists", {"path": path}, f"文件 {path} 不存在")
            continue
        # 包含某段文字
        if quoted and ("包含" in clause or "有" in clause or "写" in clause or neg):
            for _qi, q in enumerate(quoted):
                neg = _quote_negs[_qi] if _quote_negs else neg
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
    if acceptance:
        state = "decidable"
        hint = UNDECIDABLE_HINT if undecidable else ""
    else:
        state = "undecidable"
        hint = UNDECIDABLE_HINT
    return {"acceptance": acceptance, "understood": understood,
            "undecidable": undecidable, "state": state, "hint": hint}


def infer_task_type(goal: str) -> str:
    """用户不用再选类型: 按任务内容自动归类, 只用于帮它想起以前的经验。"""
    g = (goal or "").lower()
    rules = [
        ("code_task", ("代码", "编程", "函数", "脚本", "bug", "程序", "python", "javascript")),
        ("report_task", ("报表", "报告", "汇总", "统计", "excel", "csv")),
        ("writing_task", ("写一", "文章", "文案", "邮件", "通知", "总结")),
        ("file_task", ("文件", "创建", "保存", "整理", "文件夹", ".md", ".txt")),
        ("troubleshoot_task", ("排查", "故障", "报错", "为什么", "修复")),
    ]
    for kind, words in rules:
        if any(w in g for w in words):
            return kind
    return "general_task"
