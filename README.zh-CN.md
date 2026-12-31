# learning-harness

[English](README.md) · **简体中文**

[![CI](https://github.com/iamsamyiok/learning-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/iamsamyiok/learning-harness/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/learning-harness)](https://pypi.org/project/learning-harness/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/learning-harness)](https://pypi.org/project/learning-harness/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Status: alpha](https://img.shields.io/badge/status-alpha-orange)](CHANGELOG.md)

> **一个真干活、并从工作中学习的本地 Agent**——记忆准入、晋级与回滚受合同约束，学习效果实测、不靠宣称。

## 安装与启动

```bash
python -m pip install learning-harness
learning-harness setup
learning-harness serve
```

`setup` 只需一次（免费的 OpenAI 兼容模型可用）；`serve` 自动打开本地网页 `http://127.0.0.1:8765`。Windows 无 Python：从[最新 Release](https://github.com/iamsamyiok/learning-harness/releases/latest)下载免安装 zip。

**有实测、有限定：**预注册的惯例迁移测试中，教 Agent 一条任意项目惯例后，deepseek-v4-flash 从**无记忆 0/60 升到有记忆 53/60**；第二个模型方向复现（Hy4-flash 0/60 → 24/60）。这是「学会项目惯例」的初步证据，不证明通用推理提升。见[学习报告卡](docs/learning-report-card.md)。

## 学习如何受合同约束

`learning-harness` 用大模型执行任务，但**不采信模型自己说的「完成了」**，而是用确定性规则去验收；任务结束后它会反思并提出**学习候选**，每条候选都经过**自动学习合同**判定：来源运行通过确定性验收、证据引用真实、适用范围具体且内容低风险的，自动发布为**试用记忆**（有注入上限与有效期）；其余自动拒绝并给出机器可读的原因码。试用记忆持续带来已验证成功就自动晋级，出现回归就自动回滚——**没有人工审批队列**。当你问「它到底有没有学到东西？」，它用测量来回答，或者老实说「测不出来」。

- 本地优先：Python 3.11+，一个 SQLite 文件，不依赖云服务，不需要 Docker。
- 支持任何 OpenAI 兼容的 Chat Completions 接口，**包括免费额度**（内置魔搭 ModelScope 与 OpenRouter 两个预置）。
- 只用普通对话接口——不要求模型支持原生工具调用（function calling）。
- 你的 API Key 绝不出现在配置文件、日志、导出物里（有测试保证）。

## 为什么做这个

大多数「自学习 Agent」演示，就是把笔记存进向量库，然后称之为学习。你看不到它学了什么，否决不了，撤销不了，更不知道有没有用。

learning-harness 建立在一个更严格的主张上：**Agent 学到的每一条，都由明确、可审计的规则准入、晋级与撤销——并且能测量它到底有没有帮助。**你随时可以查看每一次自动决定并手动干预（`rollback` / `revoke` / `retire`），但流程不等待任何人。

## 特色：和常见「Agent 记忆」工具的区别

| 问题 | 常见做法 | learning-harness |
|---|---|---|
| 什么算「做完了」？ | 模型说完成就算 | 确定性验收（文件是否存在 / 是否包含某文本、输出正则……）。不给验收标准，结果只能标为 `unverified`（未核实） |
| 经验怎么保存？ | 无条件自动写入 | 经过**自动学习合同**：验收通过 + 证据真实 + 范围具体 + 低风险 → **试用记忆**（`monitored`，注入上限 + 有效期）；否则自动拒绝并给出原因码 |
| 「准入」等于「证明有效」吗？ | 通常混为一谈 | 不等于。合同准入只是 **E1** 级试用；晋级正式记忆/E2 需要重复已验证成功，E3/E4 需要对照实验——全部自动 |
| 一条记忆有多可信？ | 一个「相关度」分数 | 分开记录：相关性 · 证据等级 · 观察到的效用 · 支持度 · 风险惩罚 |
| 「它学会了！」 | 直接宣称 | 配对实验（同一批任务，有记忆 vs 无记忆）。样本不足 10 个、或根本没注入记忆，报告会直说 |
| 能撤销吗？ | 很少能 | 记忆带版本，可 `rollback` / `revoke` / `retire`；每次运行都有只追加的时间线 |
| 工具执行到一半崩溃 | 重放或损坏 | 执行中的调用标为 `uncertain`，**绝不重放** |
| 对模型的要求 | 原生工具调用 | 每轮只回一个 JSON 对象，由框架解析并做结构校验 |

## 工作原理

```
 你:   learning-harness run "任务"
          │
          ├─► 选择性检索相关记忆 (相关性阈值 + 条数上限 + 字符预算)
          ├─► 受控循环 ──┐
          │      模型每轮只回一个 JSON 行动: tool_call | final | ask_user
          │      权限门 ──► 这次工具调用允许吗? 需要审批吗?
          │      执行工具 ──► 结果以 <untrusted_data> 包裹后返回
          │      预算: 最大轮数 · 最大工具调用数 · 墙钟时间 · 停滞检测
          │      └──────────────┘ 直到 final / ask_user / 预算耗尽 / 停滞 / 出错
          ├─► 确定性验收 ──► verified_success | unverified
          ├─► 反思 (多一次模型调用, 仅当确有可学内容)
          └─► 学习候选 ──► 证据校验 ──► 合同判定

        合同准入 ──► 试用记忆 (monitored, 注入上限 + 有效期)
        合同拒绝 ──► 带原因码拒绝 (入审计, 无待审队列)
 你:   learning-harness proposals            查看自动决定与原因码
        learning-harness memory               查看试用/正式记忆
        learning-harness rollback <mem_id>   (可选手动干预) 停止注入, 历史保留

 之后: 匹配的任务会检索到这条记忆, 以 <untrusted_memory> 包裹 (惯例在适用范围内必须照做; 事实/弱教训仅供参考)
 你:   learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5
learning-harness transfer --rule "<规则>"  # 中/远迁移工具箱: 概念图/跨字段验证/跨域考题变体/反事实练习/元学习
learning-harness understand --rule "<规则>"  # 理解层: 因果结构(规则/原因/边界)/自考题/概念重构/主动求知探索
- `learning-harness general --rule "<规则>"` — 通用学习: 五类学习域(代码风格/写作/排查/流程/数据格式)覆盖、跨类型迁移任务、长期保留复习计划(JSON)。
learning-harness exam from-run <run_id>  # 失败运行一键转考题; 下一轮改进前 exam gate --results r.json 必须全过
        ──► 配对实验 + 不夸大结论的报告
```

代码强制执行的六条规则：

1. **完成即验收通过。** 没有验收标准的运行只能是 `unverified`，回复写得再自信也一样。
2. **合同之外不学习。** 反思器只负责「提议」，合同负责准入（试用）、收窄或拒绝，并给出原因码；不需要、也不等待人工审批。
3. **证据是查出来的，不是声称的。** 候选引用的证据编号必须在轨迹里真实存在，否则拒绝并打印原因。
4. **单次运行最多值 E1。** 模型自封 E4 也会被压下来。
5. **注入 ≠ 使用 ≠ 有效。** 三者分别记录。
6. **失败即关闭。** 未知工具、输出格式错误、越界路径、审批被拒 → 该操作不执行。

## 快速上手

你需要一把免费的 API Key（[魔搭 ModelScope](https://modelscope.cn) 或 [OpenRouter](https://openrouter.ai)）——或者任何你已有的 OpenAI 兼容接口。

### 1. 安装

**Windows 免安装版（不需要 Python）。** 在 [最新 Release](https://github.com/iamsamyiok/learning-harness/releases/latest) 下载 `learning-harness-…-win-x64.zip`，解压后双击 `1-配置向导.bat` 完成配置。跑任务时在该文件夹打开终端，把下文示例里的 `learning-harness …` 换成 `.\learning-harness.exe …`。这个可执行文件没有数字签名（Windows 会提示「已保护你的电脑」），每次启动需 1–3 秒；详见[教程](docs/tutorial.zh-CN.md#2-下载并安装)。

**从 PyPI 安装（推荐，Windows / macOS / Linux，Python 3.11+）。**

```bash
python -m pip install learning-harness
```

或从源码安装：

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
  ✓ 数据目录: …\data (学习模式 contract · 试用记忆 0 · active 记忆 0 · 待审 0)
═══ 一切正常 ═══
```
</details>

**第一次用？** `learning-harness quickstart` 会打印 5 分钟跑通第一个 `verified_success` 任务的路径，并把示例任务包写到 `./lh-quickstart`（验收文件已备好，不用手写 JSON；已存在文件不覆盖，加 `--force` 才覆盖）；`--write DIR` 可换目录。配置向导也会说明每个渠道预设的 thinking 模式（`--thinking auto|disabled|enabled`）。

脚本 / CI 里免交互配置：`learning-harness setup --preset modelscope --key-stdin --workspace ./ws < key.txt`
其它接口：`--preset custom --base-url https://host/v1 --model 你的模型名 --env-name MY_KEY`。
思考型模型生成大文件时思考超时、吃满 token：setup 时加 `--thinking disabled` 关闭思考（发送 `thinking: {type: disabled}`；默认 `auto` 不发送、保持渠道默认，`enabled` 为显式开启）。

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

### 4. 看它自动学到了什么

多步骤任务会触发反思，候选由合同立即判定，没有需要你审批的东西：

```bash
learning-harness proposals          # 最近候选的合同决定与原因码
learning-harness memory             # 试用（monitored）与正式（active）记忆
learning-harness memory --timeline <mem>  # 有效期/取代演变时间线
learning-harness rollback <mem>     # 可选手动干预：停止注入某条记忆
```

准入必须同时满足：来源运行通过确定性验收（失败模式可以来自验收确定性失败的运行）、证据引用在轨迹中真实存在、适用范围具体（通配范围直接拒绝，模糊范围收窄为关键词）、内容不指示高风险行为（保存凭据、绕过审批/安全、破坏性 shell、越界路径——一律自动拒绝）。弱证据候选不能覆盖强证据记忆。每次决定都写入审计日志，原因码如 `CONTRACT_OK`、`CONTRACT_UNVERIFIED_RUN`、`CONTRACT_HIGH_RISK_CONTENT`、`CONTRACT_SCOPE_TOO_BROAD`。

记忆带有效期（`valid_from`/`valid_until`，与试用 TTL 分开）：未生效/已失效不注入，冲突时旧记忆收口 `valid_until` 并链接 `superseded_by`/`supersedes`，演变时间线可在 `memory --timeline`、`GET /api/memory/{id}/timeline` 与网页界面查看。技能带版本（`version`/`parent`），成功存演示、失败存教训并分层（`general`/`task_specific`，脱敏），弱技能修复版须留出确定性验证通过并经合同准入才保留；艾宾浩斯强度仅测试/验收通过才增强、随时间衰减（`GET /api/skills`，SDK `skill_evolution()`/`repair_skill()`）。

准入的记忆先进入**试用期**（`monitored`）：最多注入 `contract_trial_max_injections` 次（默认 5），有效期 `contract_trial_ttl_days` 天（默认 30）。重复已验证成功自动晋级为 `active` 并升到 E2；回归超标自动回滚；试用耗尽或到期自动退役。在配置里设 `learning_mode: "review"` 可恢复旧版人工审批队列（仅为兼容保留）。

### 5. 看到记忆被用上

用相同的 `--task-type` 再跑一个同类任务，会看到 `注入记忆 1 条`。如果记忆不适用，运行会说明原因，而不是沉默：

```text
… 注入记忆 0 条  [未注入: 适用范围不符 1 条]
  提示: 这些经验限定了适用范围。用 --task-type <类型> 声明任务类型, 或在目标描述里写清相关工具/关键词。
```

### 6. 可选：本地网页界面

```bash
learning-harness serve              # 自动打开浏览器 http://127.0.0.1:8765(只监听本机; --no-open 不自动打开)
learning-harness chat               # 终端多轮聊天(--continue 接着上次; 聊天里 /help)
learning-harness sessions           # 查看对话列表
learning-harness init               # 生成 AGENTS.md 项目约定(自动加载)
learning-harness mcp list           # MCP 扩展: list/add/remove/test
```

新建任务 · 运行记录（完整事件时间线）· 学习候选（合同决定与原因码；撤销为紧急手动干预）· 记忆库（回滚 / 退役）。HTTP 接口的交互式文档在 `/api/docs`，OpenAPI 结构的静态副本见 [`docs/openapi.json`](docs/openapi.json)。

每一步的完整图文教程：[`docs/tutorial.zh-CN.md`](docs/tutorial.zh-CN.md)。

## 学习闭环

| 阶段 | 发生了什么 | 谁说了算 |
|---|---|---|
| 执行 | 模型每轮给出一个 JSON 行动；权限门；工具；观察 | 权限引擎（危险工具的执行审批与学习发布是两回事） |
| 验收 | 按验收标准检查真实的工作区 | 确定性代码 |
| 反思 | 模型阅读轨迹，提出观察、假设、候选 | 价值门槛（一步就成功的简单任务直接跳过） |
| 校验 | 证据引用必须存在于轨迹；技能必须有具体步骤；重复的合并为支持 | 代码——不合格的候选被拒绝并给出原因 |
| 合同判定 | 准入试用 / 收窄范围 / 带原因码拒绝 | 自动合同 |
| 发布 | 试用记忆（`monitored`，E1，注入上限 + 有效期），带版本 | 自动合同 |
| 使用 | 相关时才选择性注入（阈值 + 条数上限 + 预算），按 相关性·证据·效用·支持·风险 排序 | 检索器（有日志，未注入原因也记录） |
| 测量 | `benchmark` 做「有 / 无记忆」配对实验 | 报告拒绝下强结论 |
| 晋级 / 撤销 | 已验证成功自动晋级；回归或 benchmark 退化自动回滚/退役；手动 `rollback` · `revoke` · `retire` 仍可干预 | 自动合同（手动可选） |

记忆分五型（M3）：**事实 / 惯例 / 流程 / 错误教训 / 偏好**，各自有独立的合同准入、衰减半衰期、试用参数与注入优先级。错误教训从失败运行中学习，以弱注入方式出现（低优先级、摘要截断、标注未验证），经已验证成功后转正；旧类型（`rule`、`failure_pattern`、`skill` 等）自动映射，无需迁移。

相关记忆可合并抽象为通用规则（M4）：`learning-harness abstract` 确定性聚类后把归纳规则送入同一合同准入，记录 supports/conflicts/supersedes 关系（`--supersede` 取代成员）。遗忘是显式且可恢复的：`learning-harness forget MEMORY_ID --reason "…"` 使记忆失效（停止注入、留审计），`learning-harness restore-memory MEMORY_ID` 恢复，`learning-harness forget --stale` 清扫衰减且从未验证成功的记忆。内容永不删除。

练习课程按真实失败分布加权（M5：按原因码与记忆类型）；合同可在硬边界内自调试用参数：`learning-harness tune` 查看建议，`learning-harness tune --apply` 应用并留审计，`learning-harness tune --rollback` 恢复原参数。准入安全条款永不参与调参。

记忆设计本身的元学习（0.16.0，借 ALMA 思想、学习合同把关）：`learning-harness meta run` 先做失败归因（未注入/注入未遵循/部分遵循），提出有界的检索/注入策略候选，只有在同一任务集的配对对照中胜过现行策略才生效——没胜出就不改，每次候选、评估与判定都进设计档案（`learning-harness meta status|propose|archive|rollback`；网页学习情况页有「优化学习方式」按钮和策略演进）。结构级建议只记录，永不执行模型生成的代码。

上下文进化（吸收批次 C，借 ACE 思想、学习合同把关）：系统提示的协议/安全核心不可变，只有一小段进化指导可演化。候选（来自失败信号、可选的模型反思，或 `learning-harness prompt run --candidate-file FILE`）先过与记忆候选相同的安全扫描并版本化存档，只有在同一任务集配对对照（确定性验收）中胜过现版才生效（`learning-harness prompt run --tasks tasks.json`，可加 `--model`）；无对照不生效，复测发现回归（`learning-harness prompt recheck --tasks tasks.json`）或 `learning-harness prompt rollback` 退回上一版（`learning-harness prompt status|propose|archive`；网页学习情况页可见提示词演进）。

经验图（吸收批次 D，借 EXG/ExpeL 思想）：任务、经验、技能构成结构化关系图（supports/conflicts/supersedes/caused_by/applies_to 五种边，由运行、注入、提案、技能记录确定性同步）。同主题、跨至少两个任务且有已验证成功的经验簇被提取为可迁移经验，仍走自动学习合同准入（`learning-harness graph extract`，`--preview` 只看不发布，`--model` 让模型归纳但必须引用图内真实成员）；一跳/两跳图扩展把关联经验带进注入（`learning-harness graph show`、`learning-harness graph search --goal "..." --hops 2`）。注入后通过只记录、不宣称因果。

受控自改（吸收批次 E，借 DGM/ALMA 思想、学习合同把关）：策略参数与提示指导作为同一基因组在统一档案里进化——父代按历史配对对照收益采样，变异候选（参数/指导/组合）改了哪一维就必须在哪一维配对对照胜出，家谱、fitness 与回滚全记录（`learning-harness evolve status|propose|run|archive|lineage|rollback`，可加 `--model`/`--tasks`；网页学习情况页有「自我进化」区）。与 DGM 不同，模型生成的代码永不执行、也不保存；只能调有界参数与指导段。

记忆补强（吸收批次 F，借 Mem0/Letta/Cognee 思想）：嵌入状态报告配置通道与实际生效通道及人话回退原因（本地语义走可选 fastembed，任何失败回退哈希）；空闲 dreaming 巩固在你不在时后台整理（可配置、设置页开关）或手动触发（`learning-harness dream run`，`--preview` 只看不发布），跨任务经验与合并抽象候选仍经合同准入并有已验证证据门槛；文档入记忆图（`learning-harness import-doc FILE`，`--preview` 只看）——md/txt 按标题切分、脱敏、投毒块整块跳过、经合同进 E1 试用并建 derived_from 来源边，因为文档写了不等于已验证。

学习仪表盘（M6）汇总一切：`learning-harness dashboard`（JSON）或 `learning-harness dashboard --html dashboard.html`——学到了什么、哪些记忆生效、避免的重复失败与 prompt token 趋势；网页界面有同名页签。

## 安全模型

- **路径沙箱。** 所有路径都会被解析到授权工作区之内；`..`、同前缀的兄弟目录、符号链接逃逸都会被拒绝。
- **覆盖需审批。** 新建文件不需要审批，覆盖已有文件需要。在非交互环境（管道、CI）里问不到你，就等于拒绝——工具不会执行。
- **网页访问与搜索（v0.3 新增）。** `web.fetch` 抓取公网页面并提取正文（HTML→文本，截断），外面套 **SSRF 硬闸**：只允许 http/https 公网地址，重定向逐跳重新校验（回环/内网/链路本地一律拒绝——抓不到内网管理页）。`web.search` 走渠道降级链（设置页填了 Keenable/Tavily/Exa/Brave/Jina key 时优先，Keenable 免费每月约 10 万次；没填走 Keenable 免 key 公共端点 → Bing → Exa 免 key → DuckDuckGo 零 key；单次搜索/打开网页最多 15 秒、失败自动换渠道，单任务联网有熔断防反复搜）；搜索 key 只在工具内部使用，不会出现在模型可见内容或日志里。两者只读、全量入审计时间线、默认免审批。
- **精确编辑与内容搜索（v0.3 新增）。** `workspace.edit` 在已存在文件里做唯一匹配替换（0 个或多个匹配都拒绝——不会误伤），审批语义与覆盖一致。`workspace.grep` 在工作区内正则搜索（跳过 .git/node_modules/二进制），返回 文件:行号:内容——跨平台一致，不依赖 shell。
- **shell 工具，带审批闸（v0.2 新增）。** 工具：`workspace.list_files`、`workspace.read_file`、`workspace.write_file`、`workspace.edit`、`workspace.grep`、`workspace.find_files`、`shell.run` + `shell.run_bg`/`shell.poll`（后台）、`web.fetch`、`web.search`、`plan`、`calculator`、`current_time`，以及可选的 `freehand.delegate_task` 和 **MCP 服务器**（`[mcp_servers]` 配置）。另有：多渠道故障转移、流式输出、hooks、工具 allow/deny。`shell.run` 让它成为通用 Agent——也是风险最高的面，所以整闸：`dangerous`/`all` 策略下每次执行都要你确认；子进程环境**不含任何密钥**；工作目录钉在工作区；超时自动终止；rm -rf、format c:、git push 等危险模式双重拦截。
- **不可信数据有标记，记忆权威分级。** 工具输出用 `<untrusted_data>` 包裹，绝不当指令。记忆用 `<untrusted_memory>` 包裹：合同发布的惯例/偏好/流程在适用范围内必须照做，事实与弱错误教训仅供参考；记忆永不覆盖用户指令、系统规则与工具权限。
- **有界。** 最大轮数、最大工具调用数、墙钟超时、停滞检测、仅一次格式纠正。
- **密钥不落地。** Key 存在 `~/.learning-harness/keys.env`（或环境变量）里；配置、日志、导出物、报错信息中的泄漏检查写进了测试。
- **只在本机。** 网页界面只绑定 `127.0.0.1`，拒绝外来 Host 与跨站写请求。

审批模式（`config.json` 的 `approval_policy`，或单次运行加 `--yolo`）：`dangerous`（默认：只对危险操作询问）· `all`（每次工具调用都问）· `yolo`（从不询问——仅限隔离环境）。

## 证据等级

| 等级 | 含义 | 怎样获得 |
|---|---|---|
| E0 | 直接观察到的事实 | 保留级别，不自动赋予 |
| E1 | 单次运行的推断 | 任何被合同准入的试用记忆（单次运行的上限） |
| E2 | 重复支持 | ≥ 3 次已验证成功/独立支持后自动晋级（手动 `promote` 也可以） |
| E3 | 对照实验验证 | 配对 benchmark 判定初步有效时自动晋级（手动 `promote --experiment <编号>` 也可以） |
| E4 | 持续验证 | `promote <mem> --to E4 --experiment <实验编号>` |

等级只能通过合同生命周期或带证据的手动 `promote` 提升；模型没有任何办法给自己升级。

## 它到底有没有学到东西？——诚实地测量

```bash
learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5 --gap 2
# 更难的任务集（带种子文件的编辑陷阱、精确格式、反例）:
learning-harness benchmark --tasks benchmarks/benchmark_tasks_hard.json --runs 5 --gap 2
```

每个任务在各自独立的工作区里跑两遍——无记忆（基线）和有记忆（候选），并交替先后顺序。`--gap` 让两次运行之间停一会儿（免费档建议加上）。模型服务的瞬时错误会换一个干净的工作区重跑；额度不足则中止实验，并把报告标为无效。结论刻意保守：

| 情形 | 结论 |
|---|---|
| 候选组没有任何一次注入了记忆 | `无法评估`——而不是「没有效果」 |
| 样本少于 10 个 | `探索性`——明确声明这不算结论 |
| 通过率明显上升 | `初步有效` |
| 明显下降 | `退化`——参与的试用记忆自动回滚，正式记忆自动退役/降级，全部入审计 |
| 无记忆组的通过率已经在 95% 以上 | `天花板`——任务对这个模型太简单，两个方向都下不了结论 |
| 变化在噪声范围内 | `效果不确定` |

**本项目现状：机制已建成并通过测试；惯例迁移在两个模型上初步有效——宣称到此为止。** 前三轮实验撞天花板（无记忆组已通过 ≥95%，下不了结论）。第四轮（2026-12-18，AMD `Hy4-flash`，预注册惯例迁移协议：种子任务教 12 条任意项目惯例，迁移任务换新值应用）无记忆 0/60、有记忆 24/60，判定 `初步有效(通过率 +40%)`；第六轮（2026-12-19，火山引擎 Ark `deepseek-v4-flash`，同一协议）复现：0/60 → 53/60，判定 `初步有效(通过率 +88%)`。更难的变体集（24 个迁移任务：惯例组合 + 干扰格式 + 优先规则冲突）已建成并离线校验（金标 24/24、常规默认 0/24），但**尚未对真实模型运行**。以上都不等于「学习让模型更聪明」。原始数字、失败归因（检索未命中已是主要瓶颈）与结论边界见 [`docs/benchmark-results.md`](docs/benchmark-results.md)（英文）；一页纸证据汇总见[学习报告卡](docs/learning-report-card.md)。

## 命令速查

| 命令 | 作用 |
|---|---|
| `setup` | 配置向导：渠道（含 thinking 模式说明）、Key、工作区。结束时自动体检 |
| `quickstart [--write DIR] [--force] [--json]` | 5 分钟跑通第一个 `verified_success` 任务的路径；默认把示例任务包写到 `./lh-quickstart`（`--write DIR` 换目录） |
| `mcp-server [--data-dir DIR] [--namespace NAME]` | MCP stdio 服务器：`memory_search` / `learning_health` / `learning_decisions` / `learn_candidate`（仍受学习合同治理） |
| `conventions export [--out FILE]` · `conventions import --file FILE [--confirm]` | 团队惯例库导出/导入（导入默认 dry-run；`--confirm` 后仍过合同进 E1 试用） |
| `doctor [--offline] [--json]` | 自检：配置、密钥、模型连通、真实对话探测、记忆检索方式、工作区、数据目录；`--offline` 不发模型探测（不耗额度），查数据库完整性、路由健康、上下文阈值与包体积；`--json` 输出单个 JSON（Windows 安装见 [docs/windows.md](docs/windows.md)） |
| `run 任务` · `-p 任务` | 执行任务。参数：`--acceptance` / `--acceptance-file`、`--task-type`、`--[no-]learn`、`--no-memory`、`--skills 目录`、`--yolo`、`--json`、`--workspace` |
| `resume 运行ID --answer "…"` | 回答 Agent 的提问并继续 |
| `ctl submit 任务 [--acceptance JSON] [--timeout 秒]` · `ctl status\|list\|cancel\|wait\|events\|stats` | 任务控制契约(供其他 Agent/脚本驱动): 崩溃安全队列、后台 worker、快速取消(杀进程树)、孤儿任务标记中断绝不静默重跑、stdout 单 JSON、稳定退出码(0完成 1失败 2用法/不存在 3取消/中断 4等待超时)、每任务 lh.event/1 脱敏事件流(`ctl events 任务ID --follow --after-seq N` 阻塞等新事件不轮询;`ctl stats` 另报每环节成功率漏斗与验收推翻率)。渠道路由自学习: 成功率<40%(≥5样本)降级、连败3次熔断、每渠道 daily_budget 日上限。另有 `ctlplane serve\|submit\|status\|cancel\|wait\|events\|heartbeat`: ctlplane v0.2 协议适配(standard 档, loopback daemon+三档权限 token/discovery, 并行派发 `--max-concurrency` 默认3, 幂等/任务组/artifacts/token 预算/SSE; 客户端 `--scope read|submit|admin`; 退出码按 ctlplane spec 0/1/2/3/4) |
| `proposals` · `--all` | 查看学习候选的合同决定与原因码 |
| `approve ID` · `reject ID` · `revoke ID` | 可选手动干预 / 紧急撤销（不在默认流程里） |
| `memory` · `--status monitored\|active` | 查看试用/正式记忆库（证据等级、使用情况） |
| `health` | 学习健康指标 JSON（准入率、拒绝原因、晋级/回滚、效用分布） |
| `curriculum --out FILE --max-tasks N` | 从失败模式自动生成带确定性验收的练习课程 |
| `meta status\|propose [--model]\|run [--model]\|archive\|rollback` | 记忆设计元学习：归因→有界候选→配对对照→胜出才生效，设计档案可查 |
| `prompt status\|propose\|run\|archive\|rollback\|recheck [--candidate-file FILE] [--tasks FILE] [--model]` | 上下文进化：提示指导候选、配对确定性对照、胜出才生效、版本档案与回滚 |
| `graph show\|extract\|search [--goal TEXT] [--hops N] [--preview] [--model]` | 经验图：任务/经验/技能关系、跨任务经验提取过合同、一跳/两跳扩展检索 |
| `dashboard [--html FILE]` · `tune [--apply\|--rollback]` · `abstract [--supersede]` · `forget ID\|--stale` · `restore-memory ID` · `skills DIR` | 学习仪表盘、受限合同自调参、合并抽象、显式遗忘、技能导出 |

所有命令都接受 `--lang zh\|en`（核心界面语言；也可配 `language` 或环境变量 `LEARNING_HARNESS_LANG`）。`proposals`、`memory`、`runs` 接受 `--json`。
| `rollback 记忆ID --reason` · `retire 记忆ID` | 停止注入某条记忆 |
| `promote 记忆ID --to E2\|E3\|E4 [--experiment 编号]` | 提升证据等级 |
| `runs` · `show 运行ID` | 运行记录 · 完整事件时间线 |
| `feedback 运行ID ok\|bad` | 记录你对一次结果的评价 |
| `benchmark --tasks 文件 --runs N` | 有 / 无记忆配对实验 |
| `longitudinal --tasks 文件 --rounds N` | 纵向学习曲线：baseline 轮 → candidate 多轮（学习开启）→ retention 复测轮；sample efficiency / 遗忘率 / 负迁移率（`--seed-tasks`、`--distractor-tasks`、`--input` 分析已有记录） |
| `export` · `backup` · `restore 文件` | 脱敏导出 · 校验过的备份与恢复 |
| `serve --port 8765 [--no-open]` | ChatGPT 风格多轮聊天界面(自动打开浏览器, 端口被占自动换); 对话可连续追问改方向、刷新不丢, 能看/改文件跑命令(危险命令弹确认卡, 改文件自动备份旧版本), 检查标准直接用自己的话写, 模型/Key 在网页「设置」里填, 出错看「日志/排查」页可导出脱敏日志; 会话接口 POST/GET /api/sessions、POST /api/sessions/{id}/messages(SSE) |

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
| `max_run_tokens` | 80000 | 单次运行 token 上限(修复重试累计计算, 0=不限) |
| `repair_retry` | true | 宣称完成但验收未过时, 带失败项教训修复重试一次 |
| `run_timeout_s` / `tool_timeout_s` | 1800 / 120 | 墙钟时限 |
| `reflection_enabled` / `reflection_max_calls` | true / 3 | 运行后的反思 |
| `memory_budget_chars` | 3000 | 单次运行最多注入的记忆字符数 |
| `memory_top_k` / `memory_min_relevance` | 5 / 0.45 | 选择性检索：最多注入条数与相关性阈值 |
| `memory_namespace` | `default` | 命名空间隔离：只注入/合并同命名空间记忆 |
| `learning_mode` | `contract` | `contract`=自动合同准入（默认）；`review`=旧版人工审批队列 |
| `contract_trial_max_injections` / `contract_trial_ttl_days` | 5 / 30 | 试用记忆注入上限与有效期 |
| `contract_promote_verified` / `contract_rollback_regressions` | 3 / 2 | 自动晋级与自动回滚阈值 |
| `context_limit_tokens` | 32000 | 超限时先裁剪旧的工具结果；系统提示和任务目标永不裁剪 |
| `disabled_tools` | `[]` | 彻底移除某些工具 |
| `memory_embedding` | `hash` | 检索嵌入信号：`hash`=本地确定性哈希向量（默认）；`semantic`=可选本地语义模型（`pip install learning-harness[semantic]`）；`siliconflow`=硅基流动远程语义嵌入（默认模型 `BAAI/bge-m3`）；`cloudflare`=免费 Cloudflare Workers AI 嵌入（base_url 填 `https://api.cloudflare.com/client/v4/accounts/<account_id>/ai/v1`、模型 `@cf/baai/bge-m3`、Token 放环境变量 `CLOUDFLARE_API_TOKEN`，每天 1 万 Neurons 免费免绑卡）；远程 key 只从环境变量读取（`EMBEDDING_API_KEY`/`SILICONFLOW_API_KEY`/`CLOUDFLARE_API_TOKEN`），绝不写入 config/日志；`semantic`/远程模式不可用（无 key/超时/API 错误）时自动回退哈希信号，检索不崩；`off` 关闭 |
| `memory_embedding_model` / `memory_embedding_base_url` / `memory_embedding_timeout_s` | `BAAI/bge-m3` / `https://api.siliconflow.cn/v1` / `10` | 硅基流动嵌入的模型、base_url（写到 `/v1` 即可，也可写全 `/v1/embeddings`）与请求超时秒数（超时回退哈希） |

环境变量：`LEARNING_HARNESS_HOME`（数据目录）· `LEARNING_HARNESS_KEYS`（另一个密钥文件）· `LEARNING_HARNESS_DEBUG=1`（未预期错误时显示完整堆栈）· 渠道密钥本身（如 `MODELSCOPE_API_TOKEN`），不想用 `keys.env` 时可直接设置 · `SILICONFLOW_API_KEY`（仅 `memory_embedding: siliconflow` 需要；CLI 也会把 `keys.env` 里的它装入环境变量，绝不写入 `config.json`）。

## 哪些已实现，哪些没有

逐模块明细见 [`docs/implementation-status.md`](docs/implementation-status.md)。概要：

**已实现且被测试覆盖**——受控执行循环；权限引擎与工具审批门；确定性验收；轨迹与反思；证据校验；自动学习合同（试用准入、带原因码拒绝、自动晋级、回归/benchmark 自动回滚、审计日志；手动批准/拒绝/撤销/回滚/退役/晋级作为干预保留）；混合选择性检索（相关性+IDF 主题特异性+双语概念匹配+BM25+嵌入信号（默认本地哈希，可选本地 `semantic` 或硅基流动远程 `siliconflow`/`BAAI/bge-m3`，均回退哈希）+时近+信用效用，阈值/条数/预算与未注入原因；排序以相关性为主导，高资历记忆不能挤出真正相关的记忆）；配对基准实验、保守结论、种子难任务与惯例迁移任务集（12 任务集双模型初步有效；24 任务组合/干扰/冲突变体已离线校验、未实跑）；`quickstart` 示例包；MCP stdio 服务器；团队惯例库导入/导出；不重放的崩溃恢复；脱敏导出；校验过的备份 / 恢复；命令行；本地网页界面与 HTTP 接口；密钥卫生；巩固关系（supports/conflicts/supersedes）；信用分配；成功轨迹技能库；记忆投毒/隐私拒绝；命名空间隔离；Python SDK（`learning_harness.sdk.LearningHarness`）；学习健康指标（`health` 命令）；纵向学习曲线工具（`longitudinal` 命令 + SDK `longitudinal_curve`：sample efficiency、遗忘率、负迁移率）与 benchmark 纵向指标；学习报告卡见 `docs/learning-report-card.md`。

**仓库里有、但尚未接入命令行或界面（实验性）**——向量检索接口（`memory/vector.py` 本身仅库级；已接入检索的嵌入信号为默认哈希、可选本地 `semantic`、可选硅基流动远程 `siliconflow`）、影子策略、工作区快照、回归检测、流式（SSE）客户端、失败模式的批量归纳。

**尚未实现**——把密钥存进系统钥匙串；完整的多页面工作台界面；图形界面桌面程序（Windows 版是控制台可执行文件，界面是本地网页）；长文档全英文化（核心 CLI/UI 已双语 `--lang zh|en`）；惯例迁移之外的通用任务学习效果（目前只有任意项目惯例在双模型上初步有效；24 任务难变体与纵向遗忘曲线尚未实跑）。

## 常见问题

**必须用付费模型吗？** 不必。两个预置都面向免费档。免费额度会耗尽，届时程序会明说，并建议你换渠道。

**哪些模型能用？** 任何实现了 Chat Completions 且返回文本的接口。指令遵循能力越强，工具使用越好；自带的测试不依赖任何模型。

**它能执行 shell 命令吗？** v0.2 起可以——`shell.run`，带审批闸：默认 `dangerous` 策略下每次执行都要你确认，子进程环境不含任何密钥，危险模式直接拦。`--yolo` 模式不询问（仅限隔离环境）。

**不给验收标准会怎样？** 任务照常执行，但结果是 `unverified`：框架不会称之为成功。

**合同准入一条候选，等于证明它有效吗？** 不等于。那只表示它满足准入规则并进入有上限的试用期。证明来自重复已验证成功或基准实验，而报告不会夸大实验结果。

**我的数据在哪？** 在你本机上面那个目录里。除了你配置的模型服务方，数据不发给任何地方。

**为什么显示 `注入记忆 0 条`？** 要么记忆库是空的，要么记忆不适用于这个任务。运行结果会打印原因；`--task-type` 就是任务声明自己类型的方式。

**有 MCP 服务吗？** 有：`learning-harness mcp-server`（stdio）把 `memory_search`、`learning_health`、`learning_decisions` 与受合同治理的 `learn_candidate` 暴露给其它 Agent；本框架也能调用外部 MCP 服务器（`[mcp_servers]` 配置，`approval=always`）。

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

测试集（不联网、不需要 Key；测试中 DNS 被 mock、代理环境变量被清除）包含每一条安全与合同规则的单元测试，以及用真正的 `learning-harness` 可执行程序对着本地模拟模型服务跑的端到端流程：`setup → doctor → run → proposals → memory → 再 run`。文档一致性（命令、链接、版本同步、不写死测试数量、无过时定位）由 CI 中的 `python scripts/check_docs.py` 检查。

## Code signing policy（代码签名政策）

**当前状态：** Windows 可执行文件**尚未代码签名**，首次运行 Windows
SmartScreen 可能警告。向 SignPath Foundation 的免费签名申请已于
2026-12-29 因项目可验证声誉不足被拒；在获批前不宣称任何已签名发布。
以下政策为获批后生效的政策，现已用于约束发布构建与批准流程。

- 获批后：Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org)。
- 只签由 CI（GitHub Actions）从本仓库自身源码可验证构建的二进制；
  第三方/上游二进制永不用本项目证书签名。
- **每次发布都需人工批准签名。** 批准人核对版本号、变更日志与 CI
  构建来源后，在 SignPath 手动批准签名请求；签名永不全自动，签名产物
  验证（发布者名称与 SHA-256 校验和）通过后才发布。
- 团队角色（唯一维护者，GitHub 与 SignPath 均开启 MFA）：
  - Authors / committers（作者）：[iamsamyiok](https://github.com/iamsamyiok)
  - Reviewers（审查者）：[iamsamyiok](https://github.com/iamsamyiok)——外部 PR 合并前均经维护者审查。
  - Approvers（批准者）：[iamsamyiok](https://github.com/iamsamyiok)——批准每次签名请求。
- 隐私：本程序不会向其他网络系统传输任何信息，除非用户或安装/运行者
  明确要求。唯一的网络目的地是用户自行配置的模型与搜索服务方，它们只
  收到用户主动发起的请求，并适用其自身隐私政策。本程序不收集遥测数据。
- 卸载：删除可执行文件及其文件夹；PyPI 安装用
  `pip uninstall learning-harness`。本地数据位于
  `learning-harness doctor` 显示的数据目录，可一并删除。


## 许可证

[MIT](LICENSE) © 2026 iamsamyiok

<!-- 0.15.2: interaction fixes - check-state, code example auto-check, faster simple tasks -->
<!-- 0.15.1: in-UI version update check + one-click update -->
<!-- 0.15.0: scheduled tasks, web.open_page, chat preference learning, progress dashboard, onboarding -->
