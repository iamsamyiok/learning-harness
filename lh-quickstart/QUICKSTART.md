# learning-harness 示例任务包

照顺序跑, 每条都带确定性验收; 看到 `verified_success` 才算跑通。
验收文件在 `quickstart-tasks.json` 的 acceptance 字段里, 第一条已单独存为 `first-task.acceptance.json`。

## 1. 第一个 verified 任务: 创建并确认一个文件

目标: 在工作区创建 hello.md，内容为一行文字 hello learning harness，然后读出来确认内容无误

验收: `{"file_exists": {"path": "hello.md"}, "file_contains": {"path": "hello.md", "text": "hello learning harness"}}`

## 2. 第二个任务: 写一份带勾选框的清单

目标: 在工作区创建 todo.md，写一个三项的待办清单，每项一行、以「- [ ] 」开头，内容分别是：配置模型、跑通第一个任务、查看记忆

验收: `{"file_contains": {"path": "todo.md", "text": "- [ ] 配置模型"}, "file_contains_2": {"path": "todo.md", "text": "- [ ] 查看记忆"}}`

## 3. 第三个任务: 数清文件并汇报(回复也要过验收)

目标: 数一下工作区里现在有几个文件，把数字写进 count.txt（一行，只写数字），并在回复里写明 count.txt 已创建

验收: `{"file_exists": {"path": "count.txt"}, "output_contains": {"text": "count.txt"}}`

跑完后: `learning-harness proposals` 看合同决定, `learning-harness memory` 看学到的记忆。
