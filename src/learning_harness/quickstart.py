# -*- coding: utf-8 -*-
"""quickstart — 小白 5 分钟跑通第一个 verified 任务的示例任务包与路径说明。

`learning-harness quickstart` 只打印路径(不调用模型、不写文件);
`--write DIR` 把示例任务包写到 DIR(已存在的文件不覆盖, 除非 --force),
其中 first-task.acceptance.json 可直接喂给 `run --acceptance-file`。
示例任务都带确定性验收: 跑通的标志是输出 verified_success,
不是模型自述「完成了」。
"""
from __future__ import annotations

import json
import os

# 示例任务包: goal 是给模型的原话, acceptance 是确定性验收(与 CLI --acceptance 同格式)
QUICKSTART_TASKS: list[dict] = [
    {
        "id": "first-verified-file",
        "title": "第一个 verified 任务: 创建并确认一个文件",
        "goal": "在工作区创建 hello.md，内容为一行文字 hello learning harness，"
                "然后读出来确认内容无误",
        "task_type": "file_task",
        "acceptance": {
            "file_exists": {"path": "hello.md"},
            "file_contains": {"path": "hello.md",
                              "text": "hello learning harness"},
        },
    },
    {
        "id": "todo-checklist",
        "title": "第二个任务: 写一份带勾选框的清单",
        "goal": "在工作区创建 todo.md，写一个三项的待办清单，每项一行、"
                "以「- [ ] 」开头，内容分别是：配置模型、跑通第一个任务、查看记忆",
        "task_type": "file_task",
        "acceptance": {
            "file_contains": {"path": "todo.md", "text": "- [ ] 配置模型"},
            "file_contains_2": {"path": "todo.md", "text": "- [ ] 查看记忆"},
        },
    },
    {
        "id": "count-and-report",
        "title": "第三个任务: 数清文件并汇报(回复也要过验收)",
        "goal": "数一下工作区里现在有几个文件，把数字写进 count.txt（一行，"
                "只写数字），并在回复里写明 count.txt 已创建",
        "task_type": "file_task",
        "acceptance": {
            "file_exists": {"path": "count.txt"},
            "output_contains": {"text": "count.txt"},
        },
    },
]

# 预设渠道的 thinking 说明: setup 向导与 quickstart 共用, 避免两处口径漂移。
# auto = 不发送 thinking 参数、用渠道默认(兼容性最好); disabled 适合思考型
# 模型生成大文件时超时/吃满 token 的情况(2026-12-19 真实运行记录)。
THINKING_NOTES = {
    "auto": "thinking=auto(默认): 不发送思考参数, 用渠道默认; 一般不用改",
    "disabled": "thinking=disabled: 关闭思考。思考型模型生成大文件超时或"
                "吃满 token 时用 setup --thinking disabled 重跑配置",
    "enabled": "thinking=enabled: 显式开启思考(渠道支持时); 更慢、更耗 token",
}


def quickstart_plan(write_dir: str = "./lh-quickstart") -> dict:
    """5 分钟路径的结构化版本(--json 与文档共用同一份事实)。"""
    first = QUICKSTART_TASKS[0]
    return {
        "goal": "5 分钟跑通第一个 verified_success 任务",
        "steps": [
            {"step": 1, "title": "安装(已有 Windows exe 可跳过)",
             "command": "python -m pip install learning-harness"},
            {"step": 2, "title": "配置渠道与免费 Key(只需一次, 结束自动自检)",
             "command": "learning-harness setup",
             "note": "选渠道 → 粘贴 Key(不回显) → 指定工作区。"
                     + THINKING_NOTES["auto"] + "；" + THINKING_NOTES["disabled"]},
            {"step": 3, "title": "写出示例任务包(验收文件已备好, 不用手写 JSON)",
             "command": f"learning-harness quickstart --write {write_dir}"},
            {"step": 4, "title": "跑第一个带验收的任务",
             "command": f'learning-harness run "{first["goal"]}" '
                        f"--acceptance-file {write_dir}/first-task.acceptance.json "
                        f"--workspace {write_dir} --task-type {first['task_type']}",
             "note": "看到 verified_success 才算真的跑通; unverified 说明"
                     "验收没过, 看输出里的 ✓/✗ 明细"},
            {"step": 5, "title": "看它学到了什么(全自动, 无需审批)",
             "command": "learning-harness proposals",
             "note": "再跑 learning-harness memory 看试用/正式记忆; "
                     "合同拒绝的候选会给出原因码"},
        ],
        "tasks": QUICKSTART_TASKS,
    }


def write_quickstart_pack(directory: str, force: bool = False) -> dict:
    """把示例任务包写入 directory。默认不覆盖已有文件(fail-closed 防误删)。"""
    if os.path.lexists(directory) and not os.path.isdir(directory):
        raise ValueError(f"示例包目录不是文件夹: {directory}，换一个文件夹路径")
    os.makedirs(directory, exist_ok=True)
    files = {
        "first-task.acceptance.json": json.dumps(
            QUICKSTART_TASKS[0]["acceptance"], ensure_ascii=False, indent=2) + "\n",
        "quickstart-tasks.json": json.dumps(
            QUICKSTART_TASKS, ensure_ascii=False, indent=2) + "\n",
        "QUICKSTART.md": _pack_readme(),
    }
    # 预检全部目标再写: 软链(哪怕悬空)绝不跟随写到目录外, 目录同名
    # 也不半路崩留半套包; 这类目标一律跳过并报 skipped。
    written, skipped, todo = [], [], []
    for name, text in files.items():
        path = os.path.join(directory, name)
        if os.path.islink(path) or os.path.isdir(path):
            skipped.append(path)
        elif os.path.exists(path) and not force:
            skipped.append(path)
        else:
            todo.append((path, text))
    for path, text in todo:
        flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o644)
        except FileExistsError:
            skipped.append(path)  # 预检后被并发创建: 不覆盖
            continue
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        written.append(path)
    return {"directory": directory, "written": written, "skipped": skipped}


def _pack_readme() -> str:
    lines = [
        "# learning-harness 示例任务包",
        "",
        "照顺序跑, 每条都带确定性验收; 看到 `verified_success` 才算跑通。",
        "验收文件在 `quickstart-tasks.json` 的 acceptance 字段里, "
        "第一条已单独存为 `first-task.acceptance.json`。",
        "",
    ]
    for i, t in enumerate(QUICKSTART_TASKS, 1):
        lines += [f"## {i}. {t['title']}", "", f"目标: {t['goal']}", "",
                  "验收: `" + json.dumps(t["acceptance"], ensure_ascii=False) + "`",
                  ""]
    lines += ["跑完后: `learning-harness proposals` 看合同决定, "
              "`learning-harness memory` 看学到的记忆。", ""]
    return "\n".join(lines)
