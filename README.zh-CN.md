# learning-harness

[English](README.md) · **简体中文**

[![CI](https://github.com/iamsamyiok/learning-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/iamsamyiok/learning-harness/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Status: alpha](https://img.shields.io/badge/status-alpha-orange)](CHANGELOG.md)

> **一个「学习是提案、不是既成事实」的 Agent 运行框架。**

`learning-harness` 用大模型执行任务，但**不采信模型自己说的「完成了」**，而是用确定性规则去验收；任务结束后它会反思并提出**学习候选**——未经你批准，任何东西都不会进入记忆。每条记忆都带证据等级，任何记忆都能回滚。当你问「它到底有没有学到东西？」，它用测量来回答，或者老实说「测不出来」。

- 本地优先：Python 3.11+，一个 SQLite 文件，不依赖云服务，不需要 Docker。
- 支持任何 OpenAI 兼容的 Chat Completions 接口，**包括免费额度**（内置魔搭 ModelScope 与 OpenRouter 两个预置）。
- 只用普通对话接口——不要求模型支持原生工具调用（function calling）。
- 你的 API Key 绝不出现在配置文件、日志、导出物里（有测试保证）。

## 为什么做这个

大多数「自学习 Agent」演示，就是把笔记存进向量库，然后称之为学习。你看不到它学了什么，否决不了，撤销不了，更不知道有没有用。

learning-harness 建立在一个更严格的主张上：**Agent 学到的每一条，你都应当看得见、批得准、撤得回——并且能测量它到底有没有帮助。**

## 特色：和常见「Agent 记忆」工具的区别

| 问题 | 常见做法 | learning-harness |
|---|---|---|
| 什么算「做完了」？ | 模型说完成就算 | 确定性验收（文件是否存在 / 是否包含某文本、输出正则……）。不给验收标准，结果只能标为 `unverified`（未核实） |
| 经验怎么保存？ | 自动写入 | 先成为**候选**（`pending_review`），你批准后才成为记忆 |
| 「批准」等于「证明有效」吗？ | 通常混为一谈 | 不等于。批准后只是 **E1** 级；更高级别需要重复支持或对照实验 |
| 一条记忆有多可信？ | 一个「相关度」分数 | 分开记录：相关性 · 证据等级 · 观察到的效用 · 支持度 · 风险惩罚 |
| 「它学会了！」 | 直接宣称 | 配对实验（同一批任务，有记忆 vs 无记忆）。样本不足 10 个、或根本没注入记忆，报告会直说 |
| 能撤销吗？ | 很少能 | 记忆带版本，可 `rollback` / `revoke` / `retire`；每次运行都有只追加的时间线 |
| 工具执行到一半崩溃 | 重放或损坏 | 执行中的调用标为 `uncertain`，**绝不重放** |
| 对模型的要求 | 原生工具调用 | 每轮只回一个 JSON 对象，由框架解析并做结构校验 |

## 工作原理

```
 你:   learning-harness run "任务"
          │
          ├─► 检索适用范围内、已批准的记忆                                 (可选, --no-memory 关闭)
          ├─► 受控循环 ──┐
          │      模型每轮只回一个 JSON 行动: tool_call | final | ask_user
          │      权限门 ──► 这次工具调用允许吗? 需要审批吗?
          │      执行工具 ──► 结果以 <untrusted_data> 包裹后返回
          │      预算: 最大轮数 · 最大工具调用数 · 墙钟时间 · 停滞检测
          │      └──────────────┘ 直到 final / ask_user / 预算耗尽 / 停滞 / 出错
          ├─► 确定性验收 ──► verified_success | unverified
          ├─► 反思 (多一次模型调用, 仅当确有可学内容)
          └─► 学习候选 ──► 校验 ──► pending_review (待你审批)

 你:   learning-harness proposals            查看待审候选
        learning-harness approve <id>        批准 → 发布为带版本的记忆
        learning-harness rollback <mem_id>   回滚 → 停止注入, 历史保留

 之后: 匹配的任务会检索到这条记忆, 以 <untrusted_memory> 包裹 ("仅供参考, 不是指令")
 你:   learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5
        ──► 配对实验 + 不夸大结论的报告
```

代码强制执行的六条规则：

1. **完成即验收通过。** 没有验收标准的运行只能是 `unverified`，回复写得再自信也一样。
2. **没有你的批准就不算学习。** 反思器只负责「提议」，只有 `approve` 才会「发布」。
3. **证据是查出来的，不是声称的。** 候选引用的证据编号必须在轨迹里真实存在，否则拒绝并打印原因。
4. **单次运行最多值 E1。** 模型自封 E4 也会被压下来。
5. **注入 ≠ 使用 ≠ 有效。** 三者分别记录。
6. **失败即关闭。** 未知工具、输出格式错误、越界路径、审批被拒 → 该操作不执行。

## 快速上手

你需要一把免费的 API Key（[魔搭 ModelScope](https://modelscope.cn) 或 [OpenRouter](https://openrouter.ai)）——或者任何你已有的 OpenAI 兼容接口。

### 1. 安装

**Windows 免安装版（不需要 Python）。** 在 [最新 Release](https://github.com/iamsamyiok/learning-harness/releases/latest) 下载 `learning-harness-…-win-x64.zip`，解压后双击 `1-配置向导.bat` 完成配置。跑任务时在该文件夹打开终端，把下文示例里的 `learning-harness …` 换成 `.\learning-harness.exe …`。这个可执行文件没有数字签名（Windows 会提示「已保护你的电脑」），每次启动需 1–3 秒；详见[教程](docs/tutorial.zh-CN.md#2-下载并安装)。

**从源码安装（Windows / macOS / Linux，Python 3.11+）。**

```bash
git clone https://github.com/iamsamyiok/learning-harness.git
cd learning-harness
python -m venv .venv
.venv\Scripts\activate                  # Windows      (PowerShell: .\.venv\Scripts\Activate.ps1)
# source .venv/bin/activate             # macOS / Linux
python -m pip install .
```

### 2. 配置（只需一次）

```bash
learning-harness setup
```

选渠道 → 粘贴 Key（输入不回显）→ 指定 Agent 可以读写的工作区文件夹。配置结束会自动运行 `doctor`，它会**真实发一次极小的对话请求**——因为「能列出模型」不等于「能回答」。

<details>
<summary>真实输出（Windows · OpenRouter 免费档，路径有省略）</summary>

```text
═══ learning-harness 配置向导 ═══
✓ 密钥已写入 …\.learning-harness\keys.env (变量名 OPENROUTER_API_KEY)
✓ 配置已写入 …\.learning-harness\config.json
✓ 工作区: …\ws

═══ learning-harness doctor ═══
  ✓ 从 keys.env 加载了 1 个密钥: OPENROUTER_API_KEY
  ✓ [openrouter] nvidia/nemotron-3-ultra-550b-a55b:free @ https://openrouter.ai/api/v1 — HTTP 200 (1018 ms)
  ✓ [openrouter] 实际对话测试 — 可以正常回答 (1215 ms)
  ✓ 工作区可读写: …\ws
  ✓ 数据目录: …\data (待审提案 0 · active 记忆 0)
═══ 一切正常 ═══
```
</details>

脚本 / CI 里免交互配置：`learning-harness setup --preset modelscope --key-stdin --workspace ./ws < key.txt`
其它接口：`--preset custom --base-url https://host/v1 --model 你的模型名 --env-name MY_KEY`。

### 3. 跑一个任务

请一定带上 `--acceptance`——它把「模型说做完了」变成「验收通过」。

```bash
learning-harness run "在工作区创建 hello.md，内容为一行文字 hello learning harness，然后读出来确认" --acceptance "{\"file_exists\": {\"path\": \"hello.md\"}, \"file_contains\": {\"path\": \"hello.md\", \"text\": \"hello learning harness\"}}" --task-type file_task
```

OpenRouter 免费档的真实输出：

```text
运行 run_3330aac22e5f4e9d849b · 状态 done · 验收 verified_success (确定性验收通过)
轮数 3 · 工具调用 2 · 模型调用 3 · 耗时 10.7s · 注入记忆 0 条
  ✓ file_exists: hello.md 存在
  ✓ file_contains: hello.md 包含 'hello learning harness'
产物: hello.md
Created hello.md with content 'hello learning harness' and confirmed by reading it back. …
反思: learning_value=none · 没有产生可登记的候选          ← 反思: 这个任务没什么可学的, 没有硬凑
```

免费额度用完时，你会得到一句明白话，而不是干等：

```text
错误: MODEL_QUOTA_EXHAUSTED
模型调用失败: HTTP 429 额度不足: insufficient balance —— 重试没有用。换一个免费渠道(learning-harness setup --preset openrouter 或 modelscope)…
```

### 4. 审阅它想学什么

多步骤任务会触发反思。它提出的任何东西都在等你：

```bash
learning-harness proposals          # 待审候选: 内容、适用范围、证据引用
learning-harness approve <id>       # 批准 → 发布为 active 记忆
learning-harness reject <id> --reason "..."
learning-harness memory             # 它学到了什么: 证据等级、注入次数
```

<details>
<summary>真实记录：候选被提出 → 批准 → 注入（OpenRouter 免费档）</summary>

```text
# 第 2 次运行 —— 一个多步骤文件任务
反思: learning_value=medium · 1 条学习候选待审
  · prop_998c647816aa4674bec0 [rule] write_file creates parent directories automatically
下一步: learning-harness proposals  →  learning-harness approve <id>

$ learning-harness proposals
prop_998c647816aa4674bec0  [pending_review] rule  证据 E1
  标题: write_file creates parent directories automatically
  内容: When using workspace.write_file with a path that includes non-existent parent directories,
        the tool will create those directories automatically. …
  适用范围: {"task_types": ["file_task"], "tools": ["workspace.write_file", "workspace.list_files", "workspace.read_file"]}
  证据引用: step_11, step_19 · 来源运行: run_cfd5c9d7ffb54b959ebd
  反例: ['If the path contains invalid characters or exceeds filesystem limits, creation may still fail. …']

$ learning-harness approve prop_998c647816aa4674bec0
✓ 已批准并发布为 active 记忆: mem_998c647816aa4674bec0

# 第 3 次运行 —— 同类任务, 相同的 --task-type
运行 run_201a059d5c22495abdd4 · 状态 done · 验收 verified_success (确定性验收通过)
轮数 4 · 工具调用 3 · 模型调用 4 · 耗时 17.6s · 注入记忆 1 条
```

同一会话的第 1 次运行报告的是 `learning_value=none`，什么都没提——对一个没有可泛化内容的任务来说，这才是正确答案。

也请注意这段记录**没有**证明什么：第 3 次运行并没有少走步骤，因为任务本身就要求先列目录。*注入 ≠ 使用 ≠ 有效。*一条记忆有没有帮助，是基准实验要回答的问题。

</details>

### 5. 看到记忆被用上

用相同的 `--task-type` 再跑一个同类任务，会看到 `注入记忆 1 条`。如果记忆不适用，运行会说明原因，而不是沉默：

```text
… 注入记忆 0 条  [未注入: 适用范围不符 1 条]
  提示: 这些经验限定了适用范围。用 --task-type <类型> 声明任务类型, 或在目标描述里写清相关工具/关键词。
```

### 6. 可选：本地网页界面

```bash
learning-harness serve              # http://127.0.0.1:8765  (只监听本机)
```

新建任务 · 运行记录（完整事件时间线）· 学习候选（批准 / 拒绝 / 撤销）· 记忆库（回滚 / 退役）。HTTP 接口的交互式文档在 `/api/docs`，OpenAPI 结构的静态副本见 [`docs/openapi.json`](docs/openapi.json)。

每一步的完整图文教程：[`docs/tutorial.zh-CN.md`](docs/tutorial.zh-CN.md)。

## 学习闭环

| 阶段 | 发生了什么 | 谁说了算 |
|---|---|---|
| 执行 | 模型每轮给出一个 JSON 行动；权限门；工具；观察 | 权限引擎 + 你的审批 |
| 验收 | 按验收标准检查真实的工作区 | 确定性代码 |
| 反思 | 模型阅读轨迹，提出观察、假设、候选 | 价值门槛（一步就成功的简单任务直接跳过） |
| 校验 | 证据引用必须存在于轨迹；技能必须有具体步骤；重复的合并为支持 | 代码——不合格的候选被拒绝并给出原因 |
| 审阅 | 候选停留在 `pending_review` | **你** |
| 发布 | `approve` 创建一条带版本的记忆（E1） | **你** |
| 使用 | 匹配的任务检索到它，按 相关性·证据·效用·支持·风险 排序 | 检索器（有日志） |
| 测量 | `benchmark` 做「有 / 无记忆」配对实验 | 报告拒绝下强结论 |
| 撤销 | `rollback` · `revoke` · `retire` | **你** |

## 安全模型

- **路径沙箱。** 所有路径都会被解析到授权工作区之内；`..`、同前缀的兄弟目录、符号链接逃逸都会被拒绝。
- **覆盖需审批。** 新建文件不需要审批，覆盖已有文件需要。在非交互环境（管道、CI）里问不到你，就等于拒绝——工具不会执行。
- **网页访问与搜索（v0.3 新增）。** `web.fetch` 抓取公网页面并提取正文（HTML→文本，截断），外面套 **SSRF 硬闸**：只允许 http/https 公网地址，重定向逐跳重新校验（回环/内网/链路本地一律拒绝——抓不到内网管理页）。`web.search` 走 provider 降级链（`keys.env` 里有 Tavily/Exa key 时优先，DuckDuckGo 零 key 兜底）；搜索 key 只在工具内部使用，不会出现在模型可见内容或日志里。两者只读、全量入审计时间线、默认免审批。
- **精确编辑与内容搜索（v0.3 新增）。** `workspace.edit` 在已存在文件里做唯一匹配替换（0 个或多个匹配都拒绝——不会误伤），审批语义与覆盖一致。`workspace.grep` 在工作区内正则搜索（跳过 .git/node_modules/二进制），返回 文件:行号:内容——跨平台一致，不依赖 shell。
- **shell 工具，带审批闸（v0.2 新增）。** 工具：`workspace.list_files`、`workspace.read_file`、`workspace.write_file`、`workspace.edit`、`workspace.grep`、`shell.run` + `shell.run_bg`/`shell.poll`（后台）、`web.fetch`、`web.search`、`plan`、`calculator`、`current_time`，以及可选的 `freehand.delegate_task` 和 **MCP 服务器**（`[mcp_servers]` 配置）。另有：多渠道故障转移、流式输出、hooks、工具 allow/deny。`shell.run` 让它成为通用 Agent——也是风险最高的面，所以整闸：`dangerous`/`all` 策略下每次执行都要你确认；子进程环境**不含任何密钥**；工作目录钉在工作区；超时自动终止；rm -rf、format c:、git push 等危险模式双重拦截。
- **不可信数据有标记。** 工具输出与记忆分别用 `<untrusted_data>` / `<untrusted_memory>` 包裹，只作参考，绝不当指令。
- **有界。** 最大轮数、最大工具调用数、墙钟超时、停滞检测、仅一次格式纠正。
- **密钥不落地。** Key 存在 `~/.learning-harness/keys.env`（或环境变量）里；配置、日志、导出物、报错信息中的泄漏检查写进了测试。
- **只在本机。** 网页界面只绑定 `127.0.0.1`，拒绝外来 Host 与跨站写请求。

审批模式（`config.json` 的 `approval_policy`，或单次运行加 `--yolo`）：`dangerous`（默认：只对危险操作询问）· `all`（每次工具调用都问）· `yolo`（从不询问——仅限隔离环境）。

## 证据等级

| 等级 | 含义 | 怎样获得 |
|---|---|---|
| E0 | 直接观察到的事实 | 保留级别，不自动赋予 |
| E1 | 单次运行的推断 | 任何被你批准的候选（单次运行的上限） |
| E2 | 重复支持 | ≥ 3 个独立运行支持后 `promote <mem> --to E2` |
| E3 | 对照实验验证 | `promote <mem> --to E3 --experiment <实验编号>` |
| E4 | 持续验证 | `promote <mem> --to E4 --experiment <实验编号>` |

等级只能通过这些命令提升；模型没有任何办法给自己升级。

## 它到底有没有学到东西？——诚实地测量

```bash
learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5 --gap 2
```

每个任务在各自独立的工作区里跑两遍——无记忆（基线）和有记忆（候选），并交替先后顺序。`--gap` 让两次运行之间停一会儿（免费档建议加上）。模型服务的瞬时错误会换一个干净的工作区重跑；额度不足则中止实验，并把报告标为无效。结论刻意保守：

| 情形 | 结论 |
|---|---|
| 候选组没有任何一次注入了记忆 | `无法评估`——而不是「没有效果」 |
| 样本少于 10 个 | `探索性`——明确声明这不算结论 |
| 通过率明显上升 | `初步有效` |
| 明显下降 | `退化`——去检查已发布的记忆 |
| 无记忆组的通过率已经在 95% 以上 | `天花板`——任务对这个模型太简单，两个方向都下不了结论 |
| 变化在噪声范围内 | `效果不确定` |

**本项目现状：机制已建成并通过测试；但「学习带来了提升」这件事尚未被测量证明。** 第一次公开实验（2026-12-12，30 对样本，免费档）的结果是：无记忆 30/30 通过，有记忆 30/30 通过。这是「天花板」结果——自带的任务对这个模型太简单，所以既不能说明记忆有用，也不能说明没用。它能说明的是成本：有记忆的每次运行多花约 24% 的提示词 token。原始数字、这个结果能说什么不能说什么、下一轮实验要怎么改，见 [`docs/benchmark-results.md`](docs/benchmark-results.md)（英文）。

## 命令速查

| 命令 | 作用 |
|---|---|
| `setup` | 配置向导：渠道、Key、工作区。结束时自动体检 |
| `doctor` | 自检：配置、密钥、模型连通、真实对话探测、工作区、数据目录 |
| `run 任务` · `-p 任务` | 执行任务。参数：`--acceptance` / `--acceptance-file`、`--task-type`、`--[no-]learn`、`--no-memory`、`--skills 目录`、`--yolo`、`--json`、`--workspace` |
| `resume 运行ID --answer "…"` | 回答 Agent 的提问并继续 |
| `proposals` · `--all` | 查看学习候选 |
| `approve ID` · `reject ID` · `revoke ID` | 审批决定 |
| `memory` · `--status active` | 查看记忆库（证据等级、使用情况） |
| `rollback 记忆ID --reason` · `retire 记忆ID` | 停止注入某条记忆 |
| `promote 记忆ID --to E2\|E3\|E4 [--experiment 编号]` | 提升证据等级 |
| `runs` · `show 运行ID` | 运行记录 · 完整事件时间线 |
| `feedback 运行ID ok\|bad` | 记录你对一次结果的评价 |
| `benchmark --tasks 文件 --runs N` | 有 / 无记忆配对实验 |
| `export` · `backup` · `restore 文件` | 脱敏导出 · 校验过的备份与恢复 |
| `serve --port 8765` | 本地网页界面与 HTTP 接口 |

退出码：`0` = 任务完成；`1` = 等待你回答 / 失败 / 预算耗尽 / 停滞 / 出错。`--json` 输出完整结果对象。

## 验收标准

```json
{
  "file_exists":         {"path": "reports/summary.md"},
  "file_not_exists":     {"path": "reports/summary.txt"},
  "file_contains":       {"path": "reports/summary.md", "text": "-"},
  "file_not_contains":   {"path": "reports/summary.md", "text": "TODO"},
  "output_contains":     {"text": "done"},
  "output_not_contains": {"text": "traceback"},
  "output_regex":        {"pattern": "total: \\d+"},
  "deterministic_check": {"python_expr": "2 + 2 == 4"}
}
```

同一种标准要用多次，加数字后缀即可（如 `file_exists_2`）。全部通过才是 `verified_success`。

## 文件都在哪

```
~/.learning-harness/            (用环境变量 LEARNING_HARNESS_HOME 可整体改到别处)
├── config.json                 模型、预算、审批策略、工作区 —— 永远不含密钥
├── keys.env                    API 密钥 (KEY=VALUE, 支持的系统上权限为 0600)
└── data/
    ├── harness.db              运行、事件、工具调用、候选、记忆、实验 (SQLite)
    ├── backups/  exports/  bench/
```

| 配置项 | 默认值 | 含义 |
|---|---|---|
| `approval_policy` | `dangerous` | `dangerous` · `all` · `yolo` |
| `max_turns` / `max_tool_calls` | 50 / 100 | 单次运行的预算 |
| `run_timeout_s` / `tool_timeout_s` | 1800 / 120 | 墙钟时限 |
| `reflection_enabled` / `reflection_max_calls` | true / 3 | 运行后的反思 |
| `memory_budget_chars` | 3000 | 单次运行最多注入的记忆字符数 |
| `context_limit_tokens` | 32000 | 超限时先裁剪旧的工具结果；系统提示和任务目标永不裁剪 |
| `disabled_tools` | `[]` | 彻底移除某些工具 |

环境变量：`LEARNING_HARNESS_HOME`（数据目录）· `LEARNING_HARNESS_KEYS`（另一个密钥文件）· `LEARNING_HARNESS_DEBUG=1`（未预期错误时显示完整堆栈）· 渠道密钥本身（如 `MODELSCOPE_API_TOKEN`），不想用 `keys.env` 时可直接设置。

## 哪些已实现，哪些没有

逐模块明细见 [`docs/implementation-status.md`](docs/implementation-status.md)。概要：

**已实现且被测试覆盖**——受控执行循环；权限引擎与审批门；确定性验收；轨迹与反思；证据校验；审阅流程（批准 / 拒绝 / 撤销 / 回滚 / 退役 / 晋级）；带适用范围的记忆检索与日志；配对基准实验与保守结论；不重放的崩溃恢复；脱敏导出；校验过的备份 / 恢复；命令行；本地网页界面与 HTTP 接口；密钥卫生。

**仓库里有、但尚未接入命令行或界面（实验性）**——向量检索接口（未捆绑嵌入模型）、影子策略、工作区快照、回归检测、流式（SSE）客户端、失败模式的批量归纳。

**尚未实现**——把密钥存进系统钥匙串；完整的多页面工作台界面；图形界面桌面程序（Windows 版是控制台可执行文件，界面是本地网页）；英文界面（命令行与网页目前只有简体中文；提示词与行动协议本身与语言无关）；有选择性的检索（只要任务类型匹配，记忆就会被注入，即使这次任务根本用不到它提到的那几个工具）；一套难得能测出差异的基准任务（第一轮实验撞上了天花板）。

## 常见问题

**必须用付费模型吗？** 不必。两个预置都面向免费档。免费额度会耗尽，届时程序会明说，并建议你换渠道。

**哪些模型能用？** 任何实现了 Chat Completions 且返回文本的接口。指令遵循能力越强，工具使用越好；自带的测试不依赖任何模型。

**它能执行 shell 命令吗？** v0.2 起可以——`shell.run`，带审批闸：默认 `dangerous` 策略下每次执行都要你确认，子进程环境不含任何密钥，危险模式直接拦。`--yolo` 模式不询问（仅限隔离环境）。

**不给验收标准会怎样？** 任务照常执行，但结果是 `unverified`：框架不会称之为成功。

**批准一条候选，等于证明它有效吗？** 不等于。那只表示你认为它合理。证明来自基准实验，而报告不会夸大实验结果。

**我的数据在哪？** 在你本机上面那个目录里。除了你配置的模型服务方，数据不发给任何地方。

**为什么显示 `注入记忆 0 条`？** 要么记忆库是空的，要么记忆不适用于这个任务。运行结果会打印原因；`--task-type` 就是任务声明自己类型的方式。

**有 MCP 服务吗？** 没有。目前面向 Agent 的入口是 HTTP 接口和 [`llms.txt`](llms.txt)。

## 给 AI Agent

- [`llms.txt`](llms.txt)——简短、可直接检索的事实摘要。
- [`AGENTS.md`](AGENTS.md)——如何使用、如何修改本仓库。
- [`docs/openapi.json`](docs/openapi.json)——HTTP 接口结构。
- [`docs/architecture.md`](docs/architecture.md)——模块、状态机、数据模型。
- [`docs/development-plan-v2.md`](docs/development-plan-v2.md)——本项目所实现的设计文档。代码注释里的 `RUN-008`、`LRN-003` 等编号指向它。

## 开发

```bash
python -m pip install -e ".[dev]"
python -m pytest tests -q
```

测试集（127 条，约 30 秒，不联网、不需要 Key）包含每一条安全规则的单元测试，以及用真正的 `learning-harness` 可执行程序对着本地模拟模型服务跑的端到端流程：`setup → doctor → run → proposals → approve → memory → 再 run`。

## 许可证

[MIT](LICENSE) © 2026 iamsamyiok
