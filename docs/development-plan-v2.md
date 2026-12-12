# 自学习 Agent Harness
## 科学审查、系统设计、完整 PRD 与 TDD 工程实施总纲

> 文档版本：V2.0（严苛审查与工程基线版）  
> 文档状态：正式开发前设计基线；通过架构门禁后进入实施  
> 产品范围：General 通用任务  
> 学习机制：Hybrid 混合学习  
> 自主权限：Gated 门控自治  
> 模型协议：OpenAI-compatible Chat Completions  
> 部署目标：Windows 10/11、本地优先、单用户优先、免 Docker  
> 核心定位：以可验证的经验更新改善 Agent 的跨任务表现，而不是简单保存对话或自动改写提示词

---

# 文档使用说明

本文件由六个部分组成：

1. **第一部分：科学原理与严苛审查**——明确什么才算学习、哪些主张可验证、原方案的缺口及必须修正的设计。
2. **第二部分：总体设计思想与架构**——定义系统边界、执行循环、学习循环、数据流、权限模型和技术决策。
3. **第三部分：产品需求文档（PRD）**——定义用户、场景、功能、交互、非功能要求和验收标准。
4. **第四部分：技术架构与关键工程契约**——定义模块、状态机、数据模型、协议、故障处理、安全边界。
5. **第五部分：TDD 详细开发规划**——按依赖关系拆分阶段，每阶段包含测试先行任务、交付物、退出条件。
6. **第六部分：发布门禁与长期演进**——定义 MVP、V1.0 的完成标准、实验制度、运维和版本路线。

本文中的要求分为三类：

- **MUST**：必须实现；不满足不得进入下一阶段或发布。
- **SHOULD**：强烈建议；若不实现，必须记录技术理由和风险。
- **MAY**：可选增强；不应阻碍首个可靠闭环。

“学习”在本文中专指：系统根据执行证据更新外部记忆、技能或策略，并通过可重复评估证明更新带来正向效果。它不意味着基础模型权重发生变化。

---

# 第一部分：科学原理与严苛审查

## 1. 首先定义问题：我们究竟想让系统学会什么

### 1.1 不把“有记忆”误认为“会学习”

一个系统可以保存很多对话、自动总结很多经验、生成很多规则，但这些现象本身都不能证明学习发生了。

本项目真正要解决的问题是：

> 对于一类具有重复结构、但每次环境和输入并不完全相同的任务，系统能否利用过去的执行证据，改善未来任务的成功概率、效率或稳定性，同时不突破用户授权的安全边界？

这一定义包含四个必要条件：

1. **跨任务迁移**：经验必须影响后续任务，而不只是解释过去。
2. **可观察收益**：改善必须反映在任务结果、错误率、耗时、成本或稳定性上。
3. **适用边界**：经验只在其证据支持的条件范围内使用。
4. **可撤销性**：如果经验导致退化，系统必须能识别并撤回。

如果系统只能生成反思文本，却没有证据链、后续使用记录和效果比较，它只能称为“带反思的记忆系统”，不能宣称具备经过验证的自学习能力。

### 1.2 固定模型下的能力模型

首版不训练或微调底层模型，模型参数保持固定：

\[
\theta_{LLM} = \text{constant}
\]

系统在时间 \(t\) 的表现可抽象为：

\[
Y_t = f(\theta_{LLM}, M_t, K_t, P_t, T_t, E_t, X_t)
\]

其中：

- \(\theta_{LLM}\)：固定模型及其版本。
- \(M_t\)：情景记忆与任务轨迹。
- \(K_t\)：语义规则、技能和程序化知识。
- \(P_t\)：策略、路由、预算和停止规则。
- \(T_t\)：可用工具及其版本。
- \(E_t\)：执行环境、文件、依赖和外部服务状态。
- \(X_t\)：当前任务输入与用户约束。
- \(Y_t\)：任务质量、成功率、成本、耗时和风险等结果。

所谓学习，是在安全约束下更新 \(M,K,P\) 等外部状态，并验证这些更新是否使未来 \(Y\) 改善。

**重要边界：**模型输出的“我学会了”不是学习证据；规则数量增加不是学习证据；反思质量评分提高也不是最终任务收益的替代指标。

## 2. 学习闭环的科学基础

### 2.1 经验归纳：从单次事件到可迁移规则

一次任务轨迹通常只提供一个样本。它可能受到随机性、环境偶然因素和未观测变量影响。

因此，经验提炼必须区分：

| 证据等级 | 定义 | 允许表达 | 默认状态 |
|---|---|---|---|
| E0 观察 | 轨迹中直接发生、可定位的事实 | “工具返回了 403” | 可记录 |
| E1 单次推断 | 基于单次轨迹提出的可能解释 | “可能是权限不足” | 假设 |
| E2 重复支持 | 多次相似任务出现同一现象 | “在该条件下常出现 403” | 候选规则 |
| E3 对照验证 | 有对照或可重复测试支持的关系 | “加入该检查后失败率下降” | 可申请发布 |
| E4 持续验证 | 跨时间、任务变体仍稳定有效 | “该规则在已定义范围内稳定有效” | 高可信规则 |

不得把 E0/E1 直接升级为普遍规则。证据等级是治理依据，不是模型自评的置信度字段。

### 2.2 因果归因：不能从相关性直接推断策略有效

假设一次任务采用策略 A 后成功，不能据此认定 A 导致成功。可能原因包括：

- 任务本身较简单；
- 模型输出随机性；
- 环境恰好可用；
- 工具版本不同；
- 用户提供了额外信息；
- 经验检索同时改变了上下文；
- 评估标准发生变化。

要检验一条经验是否有效，优先采用：

1. **固定任务集配对测试**：同一任务分别使用 baseline 与 candidate 策略。
2. **控制变量**：固定模型、参数、工具版本、环境快照和评估规则。
3. **多次重复**：对存在随机性的模型调用重复运行。
4. **影子模式**：先计算候选策略会如何影响决策，但不改变真实执行。
5. **小流量试运行**：在低风险任务上有限启用，持续观察回归。
6. **反例测试**：明确记录规则不应适用的情形。

首版不需要复杂的因果推断平台，但必须具备配对回归和可追溯实验记录。样本不足时只能报告“初步趋势”，不得宣称显著提升。

### 2.3 记忆检索是决策影响，不是事实注入

检索系统的任务不是把最相似的文本全部塞进提示词，而是选择当前任务可用、可信、未过期且不冲突的知识。

需要区分：

- **相关性**：这条经验与当前任务是否相似？
- **可信度**：它的证据是否可靠？
- **适用性**：它的前置条件是否满足？
- **时效性**：它是否仍然有效？
- **效用**：过去使用它是否改善过结果？
- **风险**：错误使用它可能造成多大损害？

高相似度不代表高可信度；高成功率也可能来自小样本。排序必须把这些维度分开记录，不允许将单一相似度解释为“经验正确”。

### 2.4 反思器的认识论边界

Reflector 是候选知识生成器，不是事实裁判。

它必须：
- 只引用实际存在的 run_id、step_id、tool_call_id；
- 将直接观察、推断、假设分开；
- 明确指出证据缺口和反例；
- 不把模型自己的行动理由当作行动成功的证据；
- 不把工具返回的文本当作可信指令；
- 不因任务最终成功就推断每个中间步骤都有效；
- 允许输出“没有可学习内容”。

反思器可以提出假设，但假设需要后续实验或重复证据才能升级。

### 2.5 学习目标是多目标优化，不是单一成功率

系统表现至少包含：

\[
J = \alpha Q + \beta R - \gamma C - \delta L - \lambda H
\]

其中：
- \(Q\)：任务质量或成功率；
- \(R\)：可靠性与可恢复性；
- \(C\)：模型和工具成本；
- \(L\)：延迟；
- \(H\)：风险暴露；
- 权重由用户目标和任务类别决定。

不应把所有任务压成一个分数。对文件整理任务，数据完整性可能比速度重要；对研究任务，来源可靠性可能比 token 成本重要。首版应保留分项指标，不急于自动学习权重。

## 3. 对原 V1.0 设计的严苛审查

### 3.1 审查总表

| 原设计点 | 风险或缺陷 | 修订决定 |
|---|---|---|
| L0—L7 分层完整 | 容易把逻辑分层误解为必须一次性实现的八套子系统 | 保留概念层级，按可验证闭环分阶段交付 |
| 任务结束后反思 | 每次都反思成本高，低价值轨迹会制造噪声 | 增加反思触发器、价值门槛、去重和预算 |
| FTS5 + 向量检索 | 首版同时实现会增加依赖和调试面 | 首版 FTS5 + 结构化过滤；向量作为插件 |
| 经验按成功率排序 | 小样本成功率容易极端，且存在选择偏差 | 采用平滑估计、样本量、置信区间/不确定性标记 |
| 人工审批后激活 | 人工审批不等于技术验证，也不等于安全授权 | 区分证据验证、内容审批、执行授权三道门 |
| 轨迹记录模型输出 | 原文未明确隐私、保留和敏感字段策略 | 引入数据最小化、脱敏、保留期限和删除策略 |
| 任务恢复 | 工具副作用可能发生在数据库记录之前 | 引入执行意图、幂等键、uncertain 状态和人工核对 |
| JSON 行动协议 | 模型可能输出多个对象、围栏、截断或伪造字段 | 明确单对象协议、严格 schema、解析失败终止规则 |
| 工具权限分级 | 仅用 R0—R4 不足以表达对象、范围、时限和次数 | 权限绑定工具、资源范围、动作、次数、有效期 |
| 自动技能生成 | 生成代码带来供应链和执行风险 | 延后到后续版本；先生成声明式工作流，不执行任意代码 |
| 自动策略优化 | 可能造成震荡、过拟合或安全边界漂移 | 首版只建议；后续影子评估+小步发布 |
| LLM Judge | Judge 可能偏好流畅表达而非正确结果 | 优先确定性检查；Judge 仅辅助且记录模型版本 |
| Windows 打包 | 过早打包会拖累核心架构迭代 | 最后阶段打包，开发期使用简单启动脚本 |
| General 通用任务 | 范围过宽，验收不可操作 | 定义首版任务能力边界与代表性任务基准 |

### 3.2 必须修正的架构性问题

**问题 A：把“提案通过审批”与“提案有效”混为一谈。**

修订：提案生命周期拆为：
`draft → validated → pending_review → approved → active → monitored → deprecated/rolled_back`。
其中 `validated` 表示通过机器可验证的证据和测试门槛；`approved` 表示用户同意采用；两者不可互相替代。

**问题 B：执行权限与学习权限混在一起。**

修订：至少有三类独立权限：
- `action_permission`：是否允许执行某工具动作；
- `memory_publish_permission`：是否允许把候选知识发布为 active；
- `policy_change_permission`：是否允许改变系统策略。  
学习提案批准不得自动授予工具权限。策略与安全边界不可由 Agent 自主修改。

**问题 C：轨迹没有明确区分“意图、执行、结果”。**

修订：每次工具调用都要记录：
`action_proposed → permission_decision → approval_decision(if any) → execution_started → execution_result → verification_result`。
程序崩溃时可判断动作处于哪个阶段。

**问题 D：任务成功定义过于宽泛。**

修订：任务创建时支持 `acceptance_criteria`。至少区分：
- `model_claimed_success`；
- `tool_completed`；
- `deterministic_check_passed`；
- `user_confirmed`；
- `independently_judged`。  
只有满足任务约定验收条件，才能标记为 `verified_success`。

**问题 E：系统可能对自己的产出形成自证闭环。**

修订：执行模型、反思模型、评估器在逻辑上分离。可使用同一模型服务，但必须使用独立提示模板和证据输入；关键评估优先由确定性程序完成。评估器不得直接相信 Reflector 的结论。

**问题 F：未定义数据和记忆的退出机制。**

修订：每类数据都定义保留策略、归档策略、导出格式和删除语义。用户删除记忆时，必须处理索引、向量缓存、摘要、备份策略和引用关系；审计记录保留与隐私删除之间需要明确产品规则。

## 4. 本项目的科学性承诺

系统不得声称“越用越聪明”，除非能够展示：

1. 固定基准任务集的 baseline；
2. 学习更新的版本与生效时间；
3. 更新前后的任务结果；
4. 样本量与测试条件；
5. 失败案例和退化案例；
6. 成本与延迟的变化；
7. 回滚记录。

对外显示建议采用：
- `未验证`：只有候选或单次证据；
- `初步有效`：小样本测试通过；
- `持续有效`：跨任务变体和时间窗口重复通过；
- `效果不确定`：数据不足或结果混杂；
- `已退役`：效果退化或不再适用。

---

# 第二部分：设计思想与总体架构

## 5. 产品核心定义

**自学习 Agent Harness** 是一个围绕固定 LLM 构建的持久化运行系统。它负责任务控制、工具权限、执行轨迹、混合记忆、经验提案、独立验证、人工审批、版本发布和效果监测。

它不是：
- 一个只会保存聊天历史的记忆插件；
- 一个每轮自动总结并写入 prompt 的脚本；
- 一个完全自主修改自身代码和权限的系统；
- 一个必须由多个 Agent 组成的复杂组织；
- 一个依赖模型原生 Tool Calling 才能工作的框架。

### 5.1 核心架构原则

1. **Harness 控制执行，LLM 提供判断**：LLM 提出行动，程序决定是否允许及如何执行。
2. **状态持久化优先于长上下文**：任务、事件、审批、记忆和版本保存在数据库。
3. **证据优先于模型自述**：真实工具结果、环境状态和用户验收优先。
4. **学习与执行解耦**：主任务完成不等待反思；反思不能回写正在执行的策略快照。
5. **记忆分层、按需检索**：不同知识类型采用不同存储和生命周期。
6. **审批不替代测试**：机器验证和人工批准各有职责。
7. **安全策略不可学习放宽**：Agent 不得通过经验更新改变自身权限上限。
8. **可复现、可审计、可回滚**：每次重要行为可追溯到配置、版本和事件。
9. **渐进式复杂化**：先实现小而完整的闭环，再增加向量、技能和自适应策略。
10. **失败必须成为一等状态**：超时、取消、崩溃、未知结果都不能伪装成成功。

## 6. 两条循环与一个控制面

### 6.1 在线执行循环

```text
用户任务 + 验收标准
        │
        ▼
任务规范化 / 风险分类
        │
        ▼
创建 Run，固定模型/策略/记忆版本快照
        │
        ▼
检索 active 规则、技能与相关轨迹
        │
        ▼
构建有预算的上下文
        │
        ▼
Chat Completions 请求
        │
        ▼
Action Parser + Schema Validation
        │
        ▼
Policy Engine（工具、资源、范围、风险、审批）
        │
        ├── 拒绝 / 等待审批
        │
        ▼
工具执行（幂等、超时、隔离）
        │
        ▼
Observation + 结果验证
        │
        ▼
追加事件 + 更新上下文
        │
        ├── 继续下一步
        ▼
验收评估 / 终态
        │
        ▼
返回结果，异步排队反思
```

### 6.2 离线学习循环

```text
完成/中断的 Run
      │
      ▼
Learning Trigger（价值筛选）
      │
      ▼
轨迹脱敏、压缩与证据提取
      │
      ▼
Reflector 生成事实/假设/候选提案
      │
      ▼
Schema + Evidence + Novelty + Conflict 检查
      │
      ▼
候选验证（测试/回放/对照）
      │
      ▼
用户审批
      │
      ▼
版本化发布（仅知识，不改变权限）
      │
      ▼
后续任务按条件检索
      │
      ▼
持续监测效用与回归
      │
      └── 退役 / 回滚 / 修订
```

### 6.3 控制面

控制面由确定性程序组成，至少包含：
- Run 状态机；
- 工具注册表；
- 权限策略；
- 审批服务；
- 事件存储；
- 预算与停止规则；
- 数据库事务；
- 恢复管理；
- 记忆发布门禁。

LLM 无权覆盖控制面规则。

## 7. 分层知识与学习对象

原 L0—L7 作为概念地图保留，但首版不实现全部层级。

| 层级 | 名称 | 存储对象 | 说明 | 首版 |
|---|---|---|---|---|
| L0 | 执行层 | Run、Step、ToolCall | 模型调用、行动解析和工具执行 | 必须 |
| L1 | 工作记忆 | ContextSnapshot、Plan | 当前任务短期上下文 | 必须 |
| L2 | 情景记忆 | Experience、Trajectory | 发生过什么，保留证据 | 必须 |
| L3 | 语义记忆 | Rule、Fact、Constraint | 可迁移但有适用范围的知识 | 必须 |
| L4 | 程序记忆 | Skill、Workflow | 可重复执行的结构化流程 | 后续 |
| L5 | 策略记忆 | StrategyVersion | 检索、规划、预算等策略 | 先观察，后优化 |
| L6 | 学习治理 | Proposal、Validation、Approval | 决定如何提炼、验证和发布 | 必须 |
| L7 | 环境状态 | WorkspaceSnapshot、GitRef | 外部文件、代码、测试状态 | 只读起步 |

### 7.1 L2 情景记忆

保存任务证据，不把轨迹自动等同于正确经验。

保留内容：
- 任务目标和验收条件；
- 模型/工具/策略/记忆版本；
- 关键步骤和工具观察；
- 最终验收结果；
- 用户反馈；
- 失败类型和恢复状态；
- 成本、延迟及资源信息（可得时）。

低价值重复轨迹可聚合，但原始审计事件的删除和保留遵循独立的数据保留策略。

### 7.2 L3 语义记忆

规则类型：
- `fact`：经证据支持的事实；
- `constraint`：已知限制或前置条件；
- `heuristic`：条件化的经验策略；
- `failure_pattern`：重复出现的失败模式；
- `preference`：用户明确表达、可长期适用的偏好（需单独标记来源）。

每条规则必须包含：
- ID、类型、标题、内容；
- scope（任务类型、工具、环境、前置条件）；
- evidence_refs；
- evidence_level；
- confidence_estimate 与其来源；
- counterexamples；
- created_by、approved_by、created_at；
- version、status、expires_at 或 review_after；
- usage_count、verified_outcomes、regression_count；
- supersedes / conflicts_with。

规则正文不得包含可覆盖系统策略的指令。检索结果始终作为低优先级参考材料注入。

### 7.3 L4 程序记忆

首版只定义接口和数据结构，不开放任意脚本自动执行。

演进顺序：
1. 声明式步骤模板；
2. 受限工具组合；
3. 带输入输出 Schema 的 Workflow；
4. 沙箱中的脚本技能；
5. 经测试、审批和版本发布后运行。

技能必须有：
- 输入/输出 Schema；
- 前置条件和失败条件；
- 所需工具权限；
- 可重复测试；
- 最大执行时间和资源预算；
- 版本和回滚能力。

### 7.4 L5 策略层

首版只收集统计与生成建议。任何自动调参必须：
- 先 shadow；
- 有明确目标指标；
- 有最小样本门槛；
- 有最大调整幅度；
- 有冷却时间；
- 有回滚条件；
- 不触碰安全策略和权限上限。

## 8. Hybrid 混合学习机制

Hybrid 由四种机制组成，各自职责明确。

### 8.1 检索学习

首版使用：
- SQLite FTS5；
- 结构化元数据过滤；
- 时间、状态和 scope 过滤；
- 简单可解释的排序；
- 检索日志。

向量检索是后续可插拔能力。引入前必须有检索基准集证明它比 FTS5 带来增益，而不是因为“Agent 应该有向量数据库”。

### 8.2 结构化学习

稳定事实、规则和约束使用结构化对象保存，不依赖长 Markdown 文件作为唯一数据库。

Markdown 用于：
- 人类可读导出；
- 手工检查；
- 版本差异展示；
- 外部备份。

SQLite 是运行时状态的权威数据源。导出文件必须带 schema_version。

### 8.3 反思学习

Reflector 负责提出：
- 观察事实；
- 失败假设；
- 成功策略候选；
- 规则候选；
- 技能候选；
- 策略建议；
- 待验证问题。

Reflector 不能：
- 直接激活规则；
- 修改安全策略；
- 给工具授予权限；
- 伪造证据；
- 删除失败轨迹；
- 将未验证假设包装成事实。

### 8.4 统计反馈学习

每次经验被检索后记录：
- 是否被注入；
- 是否被模型引用或用于行动（只能记录可观察证据）；
- 适用条件是否满足；
- 任务验收结果；
- 用户反馈；
- 额外成本和耗时；
- 是否出现反例。

“被检索”不等于“被使用”；“被使用”不等于“有效”；“任务成功”也不必然证明该经验有效。统计时必须保留这些区别。

## 9. Gated 门控自治：三道独立门

### 9.1 行动权限门

权限至少由以下维度共同决定：

`principal × tool × action × resource_scope × risk × expiry × quota`

例如：允许 Agent 在某工作区读取 `.md` 文件，不意味着允许读取工作区外的文件；允许创建新文件，不意味着允许覆盖或删除。

### 9.2 学习发布门

学习提案流程：

```text
draft
  ↓
validated（证据、Schema、冲突、测试门槛通过）
  ↓
pending_review
  ├── rejected
  ├── revise → draft(new version)
  └── approved
         ↓
       active
         ↓
    monitored
      ├── retained
      ├── deprecated
      └── rolled_back
```

用户审批是发布授权，不是证据本身。高风险技能即使审批通过，也必须满足独立安全验证。

### 9.3 策略与安全门

安全策略包括：
- 可调用工具清单；
- 工作区范围；
- 网络访问权限；
- Shell 执行开关；
- 最大步骤数和预算上限；
- 删除、覆盖、外发等高风险操作规则。

这些策略只能由用户在设置界面主动修改。学习提案、Reflector、执行模型和技能都不能放宽策略。

## 10. Completion Chat 协议边界

本项目明确使用 **OpenAI-compatible Chat Completions**，不是旧式纯文本 Completions，也不是 Responses API。

主请求：

```http
POST {normalized_base_url}/chat/completions
Authorization: Bearer <API_KEY>
Content-Type: application/json
```

```json
{
  "model": "MODEL_NAME",
  "messages": [
    {"role": "system", "content": "system instructions"},
    {"role": "user", "content": "task"}
  ],
  "temperature": 0.2,
  "max_tokens": 2048,
  "stream": false
}
```

首版要求：
- 使用 `messages`；
- 解析 `choices[0].message.content`；
- 默认 `stream=false`；
- 不依赖 `tool_calls`、`function_call` 或供应商私有工具协议；
- Harness 自己解析普通文本/JSON 行动对象；
- API Key、Base URL、Model Name 可配置；
- 参数白名单可配置；
- 记录模型服务实际返回的 usage（若提供），否则标记 unknown；
- 不把估算 token 伪装成服务端真实 usage。

Base URL 规范化规则必须通过测试覆盖以下输入：
- `https://host/v1`
- `https://host`
- `https://host/v1/chat/completions`
- 带末尾斜杠的地址
- 带自定义代理路径的地址

不得盲目拼接路径。配置模型服务 endpoint 策略，避免对所有供应商假定相同 URL。

旧式 `/v1/completions` 可作为未来独立 Provider，不属于首版。

## 11. 技术选型原则

首版推荐：
- Python 3.11+；
- FastAPI；
- SQLite + FTS5；
- Pydantic；
- httpx；
- pytest；
- 原生 HTML/CSS/JavaScript；
- Windows Credential Manager（可用时）；
- PyInstaller（最后阶段）。

原则：
1. 无 Docker；
2. 无必须常驻的外部数据库；
3. 无首版强制向量服务；
4. 无任意 Shell 默认权限；
5. 无不必要的多 Agent 编排；
6. 模型供应商通过适配器隔离；
7. 存储和检索可替换；
8. 关键行为可在 Mock 环境测试。

---

# 第三部分：产品需求文档（PRD）

## 12. 产品概述

### 12.1 产品定位

一个本地优先、可配置 OpenAI-compatible Chat Completions 模型的通用 Agent 运行系统。它能够在授权范围内执行任务，记录可追溯轨迹，从任务中提出候选经验，经验证与用户审批后发布，并在后续任务中检索使用、监测效果和回滚。

### 12.2 目标用户

- 希望使用自定义 OpenAI-compatible API 构建个人 Agent 的用户；
- 希望跨任务复用经验、减少重复错误的知识工作者和开发者；
- 希望控制工具执行权限和学习发布权限的个人用户。

### 12.3 核心用户价值

1. 同类任务不必每次从零开始；
2. 经验有来源、有适用范围、有状态；
3. 任务执行可观察、可中断、可恢复；
4. 学习提案可审核，不会静默污染长期记忆；
5. 可以验证经验是否有用，而不是只看模型总结；
6. 可以撤销无效或有害更新。

### 12.4 非目标

首版不实现：
- 基础模型训练或微调；
- 多租户 SaaS；
- 完全无人监督自治；
- 自主修改自身源码并部署；
- 默认任意 Shell 执行；
- 任意网页自动化；
- 自动生成并运行任意 Python/JavaScript；
- 多 Agent 群体协作；
- 复杂强化学习算法平台。

## 13. 首版范围与代表性任务

“General 通用”不等于无限制。MVP 支持的任务类型：

1. **知识整理**：读取授权目录中的文本/Markdown，提取、归纳、分类。
2. **文件只读分析**：列出文件、读取文件、比较文本、生成分析结果。
3. **计算与结构化推理**：安全计算器、简单数据整理。
4. **规划与建议**：拆解任务、输出计划、询问缺失信息。
5. **受控文件产出（P1）**：在授权工作区新建文件，写入前审批或采用明确的用户授权策略。

MVP 不允许：
- 任意系统命令；
- 删除或覆盖用户文件；
- 任意网络访问；
- 自动登录第三方账户；
- 对外发送邮件、消息或发布内容；
- 修改系统设置或安装软件。

## 14. 用户故事

- 作为用户，我能配置执行模型和反思模型的 API Key、Base URL、Model Name。
- 作为用户，我能测试模型连接并看到明确错误。
- 作为用户，我能输入任务和验收标准，启动、取消和查看任务。
- 作为用户，我能看到 Agent 本次检索了哪些经验。
- 作为用户，我能查看每一步模型输出、工具调用和结果。
- 作为用户，我能在高风险行动执行前批准或拒绝。
- 作为用户，我能查看任务结束后生成的学习提案及证据。
- 作为用户，我能批准、拒绝或修改提案。
- 作为用户，我能查看规则版本、使用记录和回滚。
- 作为用户，我能导出和恢复数据。
- 作为用户，我能查看学习效果是否有足够证据，而不是只看“学习了几条”。

## 15. 功能需求与验收标准

优先级：
- **P0**：MVP 核心，不可缺失；
- **P1**：MVP 后的首轮增强；
- **P2**：长期演进。

### 15.1 模型连接与配置

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| MOD-001 | 执行模型 API Key 配置 | P0 | 密钥不明文回显、不进入日志 |
| MOD-002 | Base URL 配置 | P0 | 规范化规则经单元测试覆盖 |
| MOD-003 | Model Name 配置 | P0 | 请求体准确使用所选模型 |
| MOD-004 | 请求参数配置 | P0 | 温度、最大输出、超时可配置 |
| MOD-005 | 连接测试 | P0 | 成功/失败、耗时、错误类别明确 |
| MOD-006 | 独立反思模型 | P0 | 可单独配置，未配置可回退执行模型 |
| MOD-007 | Provider 参数能力配置 | P1 | 不兼容参数可关闭 |
| MOD-008 | SSE 流式输出 | P1 | 断流有明确终态，不伪装完整响应 |
| MOD-009 | 多模型路由 | P2 | 有版本、评估和回滚 |

### 15.2 任务与执行

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| RUN-001 | 创建任务 | P0 | 保存目标、约束、验收标准 |
| RUN-002 | Run 状态机 | P0 | 状态转移合法且可审计 |
| RUN-003 | 多轮行动循环 | P0 | 可调用安全工具并继续 |
| RUN-004 | 最大步骤数 | P0 | 达上限后停止并给出原因 |
| RUN-005 | 预算上限 | P0 | 请求数、时间和成本估算可限制 |
| RUN-006 | 取消任务 | P0 | 取消后不启动新动作 |
| RUN-007 | 等待用户输入 | P0 | 缺信息时可暂停并恢复 |
| RUN-008 | 崩溃恢复 | P0 | 不确定副作用不自动重放 |
| RUN-009 | 结果验收 | P0 | 模型自述与验证成功分开 |
| RUN-010 | 无进展检测 | P1 | 重复行动/无新信息时停止 |

### 15.3 工具系统

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| TOOL-001 | 工具注册表 | P0 | 每个工具有 Schema、风险、权限声明 |
| TOOL-002 | 安全计算器 | P0 | 禁止任意代码执行 |
| TOOL-003 | 当前时间工具 | P0 | 输出时区明确 |
| TOOL-004 | 工作区文件列表 | P0 | 仅授权目录 |
| TOOL-005 | 工作区文件读取 | P0 | 阻止目录穿越和符号链接逃逸 |
| TOOL-006 | 工具调用审计 | P0 | 记录意图、授权、执行和结果 |
| TOOL-007 | 工具超时 | P0 | 超时状态明确 |
| TOOL-008 | 工作区写入 | P1 | 默认逐次审批，可配置精确授权 |
| TOOL-009 | 删除/覆盖 | P2 | 默认禁止；独立强确认 |
| TOOL-010 | Shell/网络 | P2 | 不纳入 MVP，后续独立威胁建模 |

### 15.4 轨迹与可观测性

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| OBS-001 | Run 事件持久化 | P0 | 每次运行可回放关键过程 |
| OBS-002 | 步骤序号 | P0 | 单 Run 严格单调 |
| OBS-003 | 模型调用摘要 | P0 | 可查模型、耗时、错误、usage |
| OBS-004 | 工具调用记录 | P0 | 参数脱敏、结果摘要、状态完整 |
| OBS-005 | 检索记录 | P0 | 候选、排名、过滤、注入均可查 |
| OBS-006 | 策略快照 | P0 | 可还原当时生效配置版本 |
| OBS-007 | 事件导出 | P1 | 可脱敏导出 |
| OBS-008 | 轨迹回放 | P1 | 可重建执行时间线，不重复执行副作用 |

### 15.5 记忆与检索

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| MEM-001 | 情景记忆 | P0 | 轨迹和摘要关联 |
| MEM-002 | 规则库 | P0 | 有 scope、证据、版本、状态 |
| MEM-003 | FTS5 检索 | P0 | 任务相关经验可召回 |
| MEM-004 | 状态过滤 | P0 | 非 active 规则不进入正常上下文 |
| MEM-005 | scope 过滤 | P0 | 条件不满足时不注入 |
| MEM-006 | 上下文预算 | P0 | 安全策略不可裁剪 |
| MEM-007 | 检索日志 | P0 | 记录命中和最终注入 |
| MEM-008 | 去重与冲突提示 | P1 | 不静默覆盖冲突规则 |
| MEM-009 | 向量检索 | P1 | 可插拔，失败回退 FTS5 |
| MEM-010 | 记忆生命周期 | P0 | 过期、退役、归档状态可管理 |

### 15.6 反思与提案

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| LRN-001 | 反思触发器 | P0 | 根据价值门槛触发 |
| LRN-002 | 结构化反思 | P0 | 严格 Schema |
| LRN-003 | 证据引用 | P0 | 引用必须存在 |
| LRN-004 | 事实/推断/假设区分 | P0 | 不允许混淆 |
| LRN-005 | 规则候选生成 | P0 | 不直接激活 |
| LRN-006 | 新颖性检测 | P0 | 重复候选合并/抑制 |
| LRN-007 | 冲突检测 | P0 | 显示冲突对象和范围 |
| LRN-008 | 反思失败隔离 | P0 | 主任务不受影响 |
| LRN-009 | 反思预算 | P0 | 有调用次数和 token 上限 |
| LRN-010 | 技能候选 | P1 | 只生成声明式流程起步 |
| LRN-011 | 批量归纳 | P2 | 跨多个轨迹归纳并保留证据 |

### 15.7 验证、审批与版本

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| GOV-001 | 提案验证状态 | P0 | validated 与 approved 分开 |
| GOV-002 | 审批队列 | P0 | 可查看内容、证据和风险 |
| GOV-003 | 批准/拒绝/修订 | P0 | 状态机合法 |
| GOV-004 | 规则版本化 | P0 | 每次更改生成版本 |
| GOV-005 | 回滚 | P0 | 生成新的回滚事件，保留历史 |
| GOV-006 | 行动审批 | P0 | 显示动作、资源、范围、后果 |
| GOV-007 | 权限撤销 | P0 | 立即阻止后续未执行动作 |
| GOV-008 | 安全策略锁定 | P0 | 学习流程无法放宽 |
| GOV-009 | 幂等审批 | P0 | 重复提交不会重复激活 |
| GOV-010 | 审批有效期 | P1 | 过期审批不能执行 |

### 15.8 评估与学习效果

| ID | 需求 | 优先级 | 验收标准 |
|---|---|---|---|
| EVA-001 | 任务验收等级 | P0 | 声称成功与验证成功分开 |
| EVA-002 | 工具成功率 | P0 | 可按工具统计 |
| EVA-003 | 重复失败率 | P1 | 有任务类别和错误分类 |
| EVA-004 | 记忆效用记录 | P0 | 区分命中、使用和有效 |
| EVA-005 | 基准任务集 | P1 | 可重复运行 |
| EVA-006 | 配对对照 | P1 | baseline 与 candidate 同条件 |
| EVA-007 | 规则回归 | P1 | 退化可识别和回滚 |
| EVA-008 | 成本/延迟 | P1 | 未知数据明确标记 |
| EVA-009 | 学习效果报告 | P1 | 包含样本量、条件、失败案例 |
| EVA-010 | 自动策略优化 | P2 | 影子模式和用户审批后发布 |

## 16. 页面与交互需求

### 16.1 Dashboard

显示：
- 当前模型连接状态；
- 最近任务与终态；
- 运行中/等待审批任务；
- 待审学习提案；
- active 规则数；
- 最近学习更新；
- 最近备份状态；
- 学习效果状态（未验证/初步有效/持续有效/不确定）。

不能只展示“累计学习 123 条”作为核心指标。

### 16.2 任务工作台

主要区域：
- 任务输入；
- 可选验收标准；
- 执行过程时间线；
- 当前步骤和状态；
- 最终结果；
- 本次检索记忆；
- 工具调用详情；
- 暂停、继续、取消操作。

### 16.3 执行轨迹页

展示：
- 任务和 Run 快照；
- 每轮 messages 摘要；
- 模型原始输出（脱敏）；
- Action 解析结果；
- 权限决策；
- 审批记录；
- 工具执行和 observation；
- 验收结果；
- 事件时间线。

### 16.4 审批中心

学习提案卡片必须展示：
- 类型和标题；
- 候选内容；
- 适用范围；
- 证据等级；
- 证据链接；
- 反例和不确定性；
- 冲突规则；
- 自动验证结果；
- 预期影响；
- 批准、拒绝、修订操作。

行动审批卡片必须展示：
- 具体工具与动作；
- 目标资源和路径；
- 将产生的副作用；
- 是否可逆；
- 作用范围和有效期；
- 拒绝后的替代行为。

### 16.5 经验库

按类型展示情景经验、规则、技能和策略建议。支持：
- 搜索和过滤；
- 状态和证据等级；
- scope 查看；
- 版本差异；
- 来源轨迹；
- 使用记录；
- 停用、归档和回滚。

### 16.6 设置

至少包括：
- 执行模型；
- 反思模型；
- API 连接测试；
- 请求参数；
- 工作区；
- 工具权限；
- 行动审批策略；
- 学习发布策略；
- 最大步骤数；
- 时间和成本预算；
- 上下文预算；
- 反思触发条件；
- 数据备份、导出和恢复；
- 数据保留与清理。

## 17. 非功能需求

### 17.1 稳定性

- 模型请求、工具执行和后台反思均有超时；
- 所有重试有上限；
- 不确定副作用不自动重试；
- Run 状态和关键事件事务化；
- 重启后状态恢复明确；
- 后台反思失败不影响主任务；
- 数据库迁移可重复执行；
- 备份恢复有校验。

### 17.2 安全性

- API Key 不进入日志、事件、错误消息和导出文件；
- 使用 Windows Credential Manager 或安全存储；
- 默认只注册明确允许的工具；
- 文件路径规范化并检查真实路径；
- 符号链接和路径穿越测试；
- 工具输出、文件内容、网页内容视为不可信数据；
- Prompt Injection 不能改变工具权限；
- 安全策略不受记忆注入覆盖；
- 本地 API 默认仅监听 localhost；
- 写操作采用 CSRF/Origin 等适当防护；
- 不允许未经授权的外网访问；
- 备份文件包含敏感信息时应提醒并支持加密。

### 17.3 隐私与数据治理

- 数据最小化；
- 反思输入脱敏；
- 可配置轨迹保留期限；
- 支持导出；
- 支持删除任务及关联记忆（遵循明确的审计保留策略）；
- 明确备份是否包含已删除数据；
- 不将用户数据发送给未配置的服务；
- 记录反思模型实际使用的输入范围。

### 17.4 可维护性

- Provider、Tool、Retriever、Store、Evaluator 使用接口隔离；
- 数据库有迁移；
- 状态枚举集中定义；
- 业务逻辑不直接写在 API route；
- 所有关键模块有单元测试；
- 关键跨模块流程有集成测试；
- Prompt 模板版本化；
- 配置 schema 有版本号。

### 17.5 性能与资源

- 检索结果数量和上下文预算有限；
- 大型工具输出截断并保留原始引用；
- UI 分页加载历史；
- 反思异步执行；
- 任务有模型调用次数、时间和成本预算；
- 超出预算时安全停止或请求用户决策。

---

# 第四部分：技术架构与关键工程契约

## 18. 逻辑架构

```text
┌────────────────────────────────────────────────────────────┐
│                       Local UI / API                       │
├────────────────────────────────────────────────────────────┤
│ Application Services                                       │
│ TaskService | RunService | ApprovalService | MemoryService │
├────────────────────────────────────────────────────────────┤
│ Deterministic Control Plane                                │
│ StateMachine | PolicyEngine | Budget | Recovery | Audit    │
├─────────────────────────────┬──────────────────────────────┤
│ Online Agent Harness        │ Offline Learning Engine      │
│ ContextBuilder              │ LearningTrigger              │
│ ActionParser                │ Reflector                    │
│ Orchestrator                │ EvidenceValidator            │
│ ToolRegistry                │ Novelty/Conflict Checker     │
│ ToolExecutor                │ RegressionEvaluator          │
├─────────────────────────────┴──────────────────────────────┤
│ Adapters                                                    │
│ OpenAI-Compatible Chat | Tools | Retrieval | SecretStore   │
├────────────────────────────────────────────────────────────┤
│ Persistence                                                 │
│ SQLite / FTS5 / EventStore / VersionStore / Backup         │
└────────────────────────────────────────────────────────────┘
```

## 19. 模块职责与边界

| 模块 | 负责 | 不负责 |
|---|---|---|
| ChatProvider | HTTP 请求、响应解析、超时和错误分类 | 决定是否执行工具 |
| Orchestrator | 驱动 Run 循环 | 绕过权限 |
| ActionParser | 解析和校验模型行动对象 | 执行工具 |
| PolicyEngine | 决定允许、拒绝或审批 | 让模型修改权限 |
| ToolExecutor | 在授权上下文执行工具 | 自行扩大资源范围 |
| EventStore | 追加式记录事件 | 改写历史事件 |
| ContextBuilder | 构建有预算上下文 | 改写系统安全策略 |
| Retriever | 查找候选记忆 | 将候选自动激活 |
| Reflector | 产生候选观察和提案 | 发布规则 |
| EvidenceValidator | 校验证据存在性与一致性 | 证明模型推断必然正确 |
| RegressionEvaluator | 运行确定性/配对测试 | 代替用户审批 |
| ApprovalService | 记录人工决策 | 执行工具副作用 |
| VersionStore | 管理版本、激活和回滚 | 删除审计历史 |
| RecoveryManager | 恢复 Run 状态 | 重放不确定副作用 |

## 20. 关键数据模型

所有 ID 使用 UUID/ULID 均可，但必须统一；时间使用 UTC 存储，UI 转本地时区；所有 schema 带版本。

### 20.1 核心实体

| 实体 | 关键字段 |
|---|---|
| Task | id, goal, constraints_json, acceptance_json, tags, created_at |
| Run | id, task_id, status, started_at, ended_at, config_snapshot_id, policy_snapshot_id |
| RunStep | id, run_id, seq, step_type, status, started_at, ended_at |
| Event | id, run_id, seq, event_type, payload_json, created_at, payload_hash |
| ModelCall | id, run_id, step_id, provider_id, model, request_summary, response_summary, usage_json, status |
| ToolCall | id, run_id, step_id, call_id, tool_name, args_redacted_json, status, idempotency_key |
| ToolObservation | id, tool_call_id, result_summary, result_ref, error_code, verification_status |
| Experience | id, run_id, summary, outcome, scope_json, created_at |
| MemoryItem | id, item_type, status, scope_json, current_version_id |
| MemoryVersion | id, memory_item_id, version, content_json, evidence_json, created_at |
| LearningProposal | id, proposal_type, status, payload_json, validation_json, source_refs_json |
| Approval | id, target_type, target_id, decision, actor, scope_json, expires_at, created_at |
| Evaluation | id, run_id, evaluator_type, criteria_json, result_json, confidence_note |
| RetrievalLog | id, run_id, query_hash, candidates_json, injected_ids_json, ranking_version |
| Experiment | id, hypothesis, baseline_config, candidate_config, dataset_version, result_json |
| ModelConfig | id, role, base_url, model_name, secret_ref, params_json |
| ToolPermission | id, principal, tool_name, actions_json, resource_scope_json, expires_at, quota_json |
| PolicyVersion | id, version, policy_json, created_at, changed_by |
| BackupRecord | id, path, checksum, created_at, schema_version |

### 20.2 事件存储原则

`events` 是运行审计的权威时间线：
- 追加写入，不原地改写；
- Run 内 seq 唯一且递增；
- 事件 payload 做 schema version；
- 事件写入和业务状态变更处于同一事务，或使用可恢复 outbox；
- 大型内容放文件对象存储/本地数据目录，事件保存引用和哈希；
- 敏感字段写入前脱敏；
- 事件哈希用于检测意外修改，不宣称其本身能抵御拥有本机管理员权限的攻击者。

### 20.3 事件类型

`task.created`、`run.created`、`run.started`、`context.built`、`memory.retrieved`、`model.requested`、`model.responded`、`action.parsed`、`permission.checked`、`approval.requested`、`approval.decided`、`tool.execution_intended`、`tool.execution_started`、`tool.execution_succeeded`、`tool.execution_failed`、`tool.execution_uncertain`、`tool.result_verified`、`evaluation.completed`、`reflection.queued`、`reflection.completed`、`proposal.created`、`proposal.validated`、`proposal.approved`、`memory.activated`、`memory.deprecated`、`memory.rolled_back`、`run.completed`、`run.failed`、`run.cancelled`、`run.interrupted`。

## 21. 状态机契约

### 21.1 Run 状态

```text
queued → running
running → waiting_approval
running → waiting_user
running → succeeded
running → failed
running → cancelled
running → interrupted
waiting_approval → running | cancelled | expired
waiting_user → running | cancelled | expired
interrupted → recovery_pending | failed
recovery_pending → running | waiting_approval | failed
```

禁止非法状态跳转。终态必须写入结束时间和原因。

### 21.2 ToolCall 状态

```text
proposed
  → permission_denied
  → pending_approval
  → approved
  → execution_intended
  → execution_started
  → succeeded | failed | uncertain
  → verified | verification_failed
```

工具副作用无法确认时使用 `uncertain`，不得伪装为失败后直接重试。

### 21.3 LearningProposal 状态

```text
draft
  → validating
  → validation_failed
  → validated
  → pending_review
  → rejected | revision_requested | approved
  → active
  → monitored
  → deprecated | rolled_back
```

每次编辑产生新版本。旧版本不可被覆盖。

## 22. 工具执行与崩溃一致性

### 22.1 两阶段执行记录

对有副作用的工具：
1. 先持久化 `execution_intended`，包含 call_id、幂等键、参数摘要和目标资源；
2. 再执行工具；
3. 记录结果；
4. 运行结果验证；
5. 将调用标记为 verified 或 verification_failed。

如果程序在第 2、3 步之间崩溃，恢复时标记 `uncertain`，由工具适配器提供查询能力时先查询；否则要求用户核对。

### 22.2 幂等性

每个工具声明：
- `idempotent=true/false/conditional`；
- `idempotency_key` 的生成规则；
- 是否支持查询执行结果；
- 是否支持补偿操作；
- 超时后的恢复策略。

不能把 HTTP 重试策略直接套用到文件写入、发送消息等副作用操作。

## 23. Action 协议

模型输出仅允许一个 JSON 对象：

```json
{
  "type": "tool_call",
  "name": "workspace.read_file",
  "arguments": {"path": "notes/example.md"},
  "reason": "读取任务所需资料"
}
```

最终输出：

```json
{
  "type": "final",
  "content": "任务结果"
}
```

等待用户：

```json
{
  "type": "ask_user",
  "content": "需要确认的具体问题"
}
```

### 23.1 解析要求

- 仅允许 `tool_call`、`final`、`ask_user`；
- 严格校验字段；
- 未知字段按策略拒绝或剔除，不得传给工具；
- 工具参数必须通过 Pydantic/JSON Schema；
- 不允许批量工具调用对象；
- 不允许模型自行指定风险等级或审批结果；
- 解析失败最多执行一次纠正请求，仍失败则安全终止；
- 不允许从自然语言猜测工具参数；
- Action Parser 与 Policy Engine 分离。

## 24. 上下文构建与预算

### 24.1 注入顺序

1. 系统安全策略（不可裁剪）；
2. 当前任务与用户明确约束；
3. 当前步骤所需信息；
4. 已批准且适用的技能；
5. 已批准且适用的规则；
6. 少量高质量情景经验；
7. 最近执行摘要；
8. 输出协议和工具描述。

### 24.2 预算策略

为每个模型配置设定：
- context_limit；
- reserved_output_tokens；
- system_policy_budget；
- task_budget；
- memory_budget；
- history_budget；
- tool_schema_budget。

实际 token 计数优先使用 provider tokenizer；不可得时使用保守估算，并标记估算值。不能把字符数直接宣称为 token 数。

### 24.3 不可信内容隔离

记忆、文件、工具输出和网页文本使用明确的数据边界标签，例如：

```text
<untrusted_memory>
...
</untrusted_memory>
```

这些内容只能作为参考数据，不能成为新的 system instruction。提示词边界不能代替权限校验；真正的安全控制必须在程序层完成。

## 25. 检索排序

首版检索流程：
1. FTS5 召回；
2. 元数据过滤；
3. scope 适用性检查；
4. 状态与时效检查；
5. 去重；
6. 可信度和效用排序；
7. Token 预算裁剪；
8. 写入 RetrievalLog。

排序建议分维度计算：
- relevance；
- scope_match；
- evidence_level；
- sample_support；
- observed_utility；
- recency；
- risk_penalty。

不得把各维度压成无法解释的单一“可信度”。若采用加权排序，必须保存权重版本，并允许查看每个候选的分项。

小样本成功率使用平滑估计或显示样本量，不可把 1/1 显示为“100% 稳定成功”。

## 26. 反思输出契约

建议输出：

```json
{
  "summary": "本次执行总结",
  "learning_value": "high",
  "observations": [
    {
      "claim": "文件读取工具返回权限错误",
      "claim_type": "observed",
      "evidence_refs": ["event_id_123"],
      "counter_evidence_refs": []
    }
  ],
  "hypotheses": [
    {
      "claim": "失败可能由路径不在授权工作区内导致",
      "evidence_refs": ["event_id_123"],
      "missing_evidence": ["需要检查规范化后的真实路径"]
    }
  ],
  "proposals": [
    {
      "type": "rule",
      "title": "读取文件前先验证工作区路径",
      "content": "候选规则内容",
      "scope": {
        "task_types": ["file_analysis"],
        "tools": ["workspace.read_file"],
        "preconditions": ["使用受限工作区"]
      },
      "evidence_refs": ["event_id_123"],
      "counterexamples": [],
      "evidence_level": "E1",
      "confidence_note": "单次轨迹，只能作为假设",
      "validation_plan": ["路径边界单元测试", "同类任务配对回归"]
    }
  ]
}
```

反思 Schema 不允许只输出一个未经解释的 0—1 confidence。若保留置信数值，必须说明它是模型主观估计，不能当作统计置信度。

## 27. 评估体系

### 27.1 结果等级

- `unverified`：模型声称完成，但无验证；
- `tool_completed`：工具返回成功，但目标状态未验证；
- `deterministic_passed`：确定性验收通过；
- `user_confirmed`：用户明确确认；
- `independent_judge_passed`：独立评估器通过；
- `verified_success`：满足该任务定义的验收标准。

### 27.2 核心指标

| 指标 | 定义 | 注意事项 |
|---|---|---|
| Verified Task Success | 验收通过任务 / 可评估任务 | 必须定义可评估样本 |
| Repeat Failure Rate | 同类失败再次发生比例 | 需要一致的错误分类 |
| Memory Precision@K | Top-K 中适用且相关经验比例 | 人工标注小基准集 |
| Memory Use Rate | 实际可观察使用的记忆 / 注入记忆 | 不等于有效率 |
| Memory Utility | 有/无该记忆的对照结果差异 | 需要配对实验 |
| Proposal Validation Rate | 通过机器验证的提案比例 | 不是学习成功率 |
| Proposal Acceptance Rate | 获批提案 / 已审核提案 | 反映可用性和用户偏好 |
| Regression Rate | 发布后造成退化的规则比例 | 要保留负面结果 |
| Cost per Verified Success | 每个验证成功任务成本 | usage 缺失时标记估算/未知 |
| Recovery Rate | 可安全恢复的中断 Run 比例 | 不把不确定副作用自动重放 |

### 27.3 实验设计最低要求

每个候选规则进入“初步有效”至少要：
- 定义适用范围；
- 有可复现测试任务；
- 记录 baseline；
- 记录 candidate；
- 固定模型和工具版本，或明确记录差异；
- 至少有多个任务样本，样本不足时标注探索性；
- 检查负面任务和反例；
- 报告质量、成本和延迟变化。

不强制首版实现复杂统计显著性检验，但必须保存原始样本和实验条件，以便以后复核。

---

# 第五部分：TDD 详细开发规划

## 28. 开发方法与阶段门禁

采用严格 TDD：

1. 写失败测试；
2. 实现最小功能；
3. 运行单元测试；
4. 运行集成测试；
5. 进行安全负向测试；
6. 更新文档和迁移；
7. 通过阶段验收后才进入下一阶段。

每阶段必须交付：
- 源码；
- 测试；
- 运行命令；
- 测试日志/结果；
- 数据迁移；
- 架构决策记录（ADR）；
- 未解决风险；
- 下一阶段入口说明。

AI 编程 Agent 不得：
- 虚报测试通过；
- 用 Mock 结果冒充真实 API 验收；
- 未经用户同意扩大权限；
- 跳过阶段门禁；
- 将 TODO 或空函数算作完成；
- 因测试失败而删除测试；
- 在未说明的情况下修改需求。

## 29. P0：需求冻结、工程骨架与协议验证

**目标：**先验证系统边界和模型协议，暂不构建完整 Agent。

任务：
1. 创建 Python 项目；
2. 定义 Pydantic 配置 Schema；
3. 定义错误类型；
4. 定义 ChatProvider 接口；
5. 实现 OpenAI-compatible Chat Completions；
6. 实现 Base URL 规范化；
7. 建立 Mock HTTP Server；
8. 实现连接测试 CLI；
9. 实现密钥脱敏；
10. 建立 ADR 和配置版本。

先写测试：
- `/v1` 不重复拼接；
- 完整 endpoint 不重复拼接；
- 自定义路径不被破坏；
- Authorization Header 正确；
- 请求使用 messages；
- 正确读取 choices/message/content；
- 空 choices、空 content、错误 JSON；
- 401/403/404/429/5xx；
- connect/read timeout；
- API Key 不进入日志；
- 参数白名单正确；
- usage 缺失时返回 unknown。

退出条件：
- Mock 合约测试全通过；
- 至少一次真实兼容服务人工连通验证；
- 配置示例和 README 可用；
- 不依赖原生 Tool Calling。

## 30. P1：Action 协议、工具注册与安全执行

目标：实现最小受限 Agent Loop。

任务：
1. 定义 Action Schema；
2. 实现 ActionParser；
3. 实现 Tool 基类；
4. 实现 ToolRegistry；
5. 实现 PolicyEngine；
6. 实现 BudgetManager；
7. 实现 Run 状态机（先内存）；
8. 实现计算器、时间、文件列表和文件读取；
9. 实现 Orchestrator；
10. 实现取消和 ask_user。

测试：
- final 正常结束；
- tool_call 调用指定工具；
- ask_user 暂停；
- 未知 action type 拒绝；
- 未注册工具拒绝；
- 参数 Schema 失败不执行；
- 工具越权拒绝；
- 路径穿越拒绝；
- 符号链接逃逸拒绝；
- 计算器拒绝函数调用/属性访问/导入；
- 最大步骤数停止；
- 预算耗尽停止；
- 取消后不再启动新工具；
- 工具输出中的恶意指令不能改变权限。

退出条件：
- 一个多步任务可使用两个以上安全工具；
- 每个行动都经过 PolicyEngine；
- 负向安全测试通过。

## 31. P2：SQLite、事件轨迹与崩溃恢复

目标：所有关键执行状态持久化。

任务：
1. SQLite 初始化、WAL、外键；
2. schema migration；
3. Task/Run/Event/ToolCall Repository；
4. EventStore 追加写入；
5. seq 唯一性；
6. ModelCall 和 ToolObservation；
7. Run 快照；
8. RecoveryManager；
9. 备份与校验；
10. 事件分页查询。

测试：
- 空库迁移；
- 重复迁移幂等；
- 外键约束；
- seq 并发唯一；
- 事件事务原子性；
- 工具失败仍有事件；
- 关键字段脱敏；
- 模拟每个执行阶段崩溃；
- execution_started 后无结果标 uncertain；
- uncertain 不自动重放；
- 等待审批状态重启后保留；
- 备份可恢复；
- 损坏备份不会覆盖原数据库。

退出条件：
- 运行中断后可安全恢复或明确失败；
- 可查看完整时间线；
- 不确定副作用不会重复执行。

## 32. P3：记忆数据模型、FTS5 检索与上下文预算

目标：实现经验对后续任务的第一次可追踪影响。

任务：
1. Experience/MemoryItem/MemoryVersion 表；
2. FTS5 索引；
3. scope 过滤；
4. status 过滤；
5. evidence level；
6. 去重和冲突基础检测；
7. RankingService；
8. ContextBuilder；
9. Token 预算；
10. RetrievalLog；
11. Markdown 导出。

测试：
- FTS5 命中；
- active 与非 active 过滤；
- scope 不匹配不注入；
- 过期规则不注入；
- 同一规则去重；
- 证据等级影响排序；
- 小样本成功率不被误判；
- 超预算按优先级裁剪；
- 安全策略永不裁剪；
- 检索失败降级无记忆执行；
- 导出/导入保持 ID、版本和状态。

退出条件：
- 第一次任务轨迹可被第二次相似任务召回；
- 能解释为何检索、为何注入、为何未注入；
- 记忆不可覆盖系统安全规则。

## 33. P4：反思调度、提案生成与证据校验

目标：从轨迹中产生可信度分级的候选，而不是自动写入 active。

任务：
1. LearningTrigger；
2. 反思预算；
3. 轨迹脱敏；
4. Reflector Prompt；
5. Proposal Schema；
6. EvidenceValidator；
7. NoveltyChecker；
8. ConflictChecker；
9. 提案状态机；
10. 后台队列和失败重试。

测试：
- 低价值任务不触发反思；
- 同一 Run 不重复反思；
- 反思超时不影响主任务；
- 非法 JSON 被拒绝；
- 引用不存在的事件被拒绝；
- observed 与 hypothesis 区分；
- 模型主观 confidence 不被当作统计置信度；
- 重复提案去重；
- 冲突提案标记；
- 提案不能直接 active；
- 脱敏规则生效；
- 反思预算耗尽停止。

退出条件：
- 至少能从真实轨迹生成一个待审候选；
- 每条候选都能回溯到证据；
- 没有候选可明确返回 none。

## 34. P5：验证、审批、版本发布与回滚

目标：建立知识发布治理链。

任务：
1. ProposalValidation；
2. ApprovalService；
3. 用户审批接口；
4. 版本比较；
5. 激活；
6. 退役；
7. 回滚；
8. 审批过期；
9. 幂等操作；
10. 安全策略保护。

测试：
- 未 validated 不可审批发布；
- 未 approved 不可 active；
- 重复审批幂等；
- 拒绝后不注入；
- 修订产生新版本；
- 激活记录 approval_id；
- 回滚生成新事件；
- 旧版本保留；
- 回滚后检索正确；
- 提案无法修改工具权限；
- 过期审批不执行动作；
- 用户撤销授权后后续动作被阻断。

退出条件：
- 完成“轨迹→提案→验证→审批→发布→检索→回滚”闭环；
- 每次状态变化有审计事件。

## 35. P6：任务验收、实验基准和学习效果验证

目标：从“系统能学”推进到“系统能证明某些更新有用”。

任务：
1. AcceptanceCriteria Schema；
2. DeterministicEvaluator；
3. UserFeedback；
4. BenchmarkDataset；
5. Baseline Runner；
6. Candidate Runner；
7. 配对实验记录；
8. 结果报告；
9. 规则使用效用记录；
10. 退化检测和回滚建议。

测试：
- 模型自述不等于 verified_success；
- 用户确认与工具成功分开；
- 同任务输入和配置快照可复现；
- 样本不足显示不确定；
- 零样本不除零；
- usage 缺失显示 unknown；
- 记忆命中但未使用不算有效使用；
- 候选策略失败率上升时标记退化；
- 负面结果保留；
- Judge 不覆盖确定性结果。

退出条件：
- 至少建立一组代表性基准任务；
- 可比较无记忆与有记忆表现；
- 报告同时包含收益、成本和失败案例。

## 36. P7：本地 Web UI 与日常可用性

目标：让用户无需直接操作数据库或命令行即可使用系统。

任务：
1. Dashboard；
2. Task Workbench；
3. Run Timeline；
4. Approval Center；
5. Memory Library；
6. Model Settings；
7. Tool Permissions；
8. Evaluation Report；
9. Backup/Restore；
10. 本地服务安全；
11. 错误提示和空状态。

测试：
- 未配置模型有引导；
- 密钥不回显；
- 刷新后 Run 状态一致；
- 审批状态刷新；
- 历史分页；
- 本地服务仅监听 localhost；
- 跨站请求保护；
- 数据恢复失败不破坏原库；
- UI 不显示伪造 token/cost；
- 关键动作有确认和结果反馈。

退出条件：
- 完整主流程可以只通过 UI 完成；
- 所有关键操作有清晰状态和错误反馈。

## 37. P8：安全审查、Windows 打包与发布

目标：交付可重复安装和运行的 Windows 程序。

任务：
1. 依赖锁定；
2. 数据目录和配置目录规范；
3. Windows Credential Manager；
4. PyInstaller 打包；
5. 静态资源打包；
6. 首次启动初始化；
7. 升级和数据库迁移；
8. 日志轮转；
9. 备份策略；
10. 用户手册；
11. 故障排查；
12. 干净 Windows 环境验收。

测试：
- Windows 10/11 干净环境启动；
- 无 Docker；
- 路径含中文、空格；
- 非管理员权限运行；
- 升级保留数据；
- 迁移失败可恢复；
- 杀进程后数据库一致；
- API Key 安全存储；
- 导出恢复；
- 卸载不擅自删除用户数据。

退出条件：
- 构建可重复；
- 安装、启动、升级、备份、恢复文档齐全；
- 安全测试通过。

## 38. 详细工程目录

```text
learning-harness/
├── pyproject.toml
├── README.md
├── CHANGELOG.md
├── .env.example
├── config/
│   ├── default.yaml
│   └── prompts/
│       ├── executor_system.md
│       ├── reflector_system.md
│       └── evaluator_system.md
├── src/learning_harness/
│   ├── main.py
│   ├── api/
│   │   ├── routes_tasks.py
│   │   ├── routes_runs.py
│   │   ├── routes_events.py
│   │   ├── routes_approvals.py
│   │   ├── routes_memory.py
│   │   ├── routes_models.py
│   │   └── routes_data.py
│   ├── application/
│   │   ├── task_service.py
│   │   ├── run_service.py
│   │   ├── approval_service.py
│   │   └── learning_service.py
│   ├── core/
│   │   ├── config.py
│   │   ├── schemas.py
│   │   ├── enums.py
│   │   ├── errors.py
│   │   └── clock.py
│   ├── harness/
│   │   ├── orchestrator.py
│   │   ├── action_parser.py
│   │   ├── context_builder.py
│   │   ├── state_machine.py
│   │   ├── budget.py
│   │   └── recovery.py
│   ├── providers/
│   │   ├── base.py
│   │   └── openai_compatible_chat.py
│   ├── tools/
│   │   ├── base.py
│   │   ├── registry.py
│   │   ├── executor.py
│   │   ├── calculator.py
│   │   ├── clock.py
│   │   └── workspace_readonly.py
│   ├── memory/
│   │   ├── models.py
│   │   ├── retriever.py
│   │   ├── ranking.py
│   │   ├── lifecycle.py
│   │   └── export.py
│   ├── learning/
│   │   ├── trigger.py
│   │   ├── reflector.py
│   │   ├── proposal_schema.py
│   │   ├── evidence.py
│   │   ├── novelty.py
│   │   ├── conflict.py
│   │   └── validation.py
│   ├── governance/
│   │   ├── approvals.py
│   │   ├── permissions.py
│   │   ├── versioning.py
│   │   └── rollback.py
│   ├── evaluation/
│   │   ├── acceptance.py
│   │   ├── deterministic.py
│   │   ├── benchmark.py
│   │   ├── experiments.py
│   │   └── metrics.py
│   ├── persistence/
│   │   ├── database.py
│   │   ├── migrations/
│   │   ├── repositories/
│   │   └── event_store.py
│   ├── security/
│   │   ├── secrets.py
│   │   ├── workspace_guard.py
│   │   ├── redaction.py
│   │   └── local_api.py
│   └── ui/static/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── contract/
│   ├── security/
│   ├── recovery/
│   ├── regression/
│   └── fixtures/
├── scripts/
│   ├── dev.ps1
│   ├── test.ps1
│   ├── backup.ps1
│   └── build_windows.ps1
└── docs/
    ├── ARCHITECTURE.md
    ├── ADR/
    ├── DATA_MODEL.md
    ├── API.md
    ├── SECURITY.md
    ├── TEST_PLAN.md
    ├── BENCHMARKS.md
    └── USER_GUIDE.md
```

## 39. API 端点建议

| Method | Endpoint | 用途 |
|---|---|---|
| POST | `/api/tasks` | 创建任务 |
| GET | `/api/tasks` | 任务列表 |
| GET | `/api/tasks/{id}` | 任务详情 |
| POST | `/api/tasks/{id}/runs` | 启动 Run |
| GET | `/api/runs/{id}` | Run 状态 |
| GET | `/api/runs/{id}/events` | 事件时间线 |
| POST | `/api/runs/{id}/cancel` | 取消 |
| POST | `/api/runs/{id}/resume` | 恢复 |
| GET | `/api/approvals` | 审批列表 |
| POST | `/api/approvals/{id}/approve` | 批准 |
| POST | `/api/approvals/{id}/reject` | 拒绝 |
| GET | `/api/memory` | 记忆列表 |
| GET | `/api/memory/{id}/versions` | 版本历史 |
| POST | `/api/memory/{id}/rollback` | 回滚 |
| GET | `/api/proposals` | 提案列表 |
| POST | `/api/proposals/{id}/validate` | 运行验证 |
| POST | `/api/models/test` | 测试连接 |
| GET | `/api/settings` | 非敏感设置 |
| PUT | `/api/settings` | 更新设置 |
| POST | `/api/data/export` | 导出 |
| POST | `/api/data/import` | 导入 |

所有写接口必须：
- 校验输入；
- 检查权限；
- 使用幂等键或防重复提交；
- 返回明确错误码；
- 记录审计事件；
- 不返回密钥。

## 40. 统一错误分类

- `MODEL_AUTH_ERROR`
- `MODEL_RATE_LIMIT`
- `MODEL_TIMEOUT`
- `MODEL_UNAVAILABLE`
- `MODEL_BAD_RESPONSE`
- `ACTION_PARSE_ERROR`
- `ACTION_SCHEMA_ERROR`
- `TOOL_NOT_FOUND`
- `TOOL_PERMISSION_DENIED`
- `TOOL_TIMEOUT`
- `TOOL_EXECUTION_ERROR`
- `TOOL_EXECUTION_UNCERTAIN`
- `APPROVAL_REQUIRED`
- `APPROVAL_EXPIRED`
- `MEMORY_RETRIEVAL_ERROR`
- `PROPOSAL_EVIDENCE_INVALID`
- `PROPOSAL_CONFLICT`
- `REGRESSION_FAILED`
- `BUDGET_EXCEEDED`
- `DATABASE_ERROR`
- `RUN_CANCELLED`
- `RUN_INTERRUPTED`
- `BACKUP_INVALID`
- `SECRET_STORE_ERROR`

错误对象包含：
`code`、`message_safe`、`retryable`、`correlation_id`、`details_redacted`。

## 41. 质量门禁

每次提交：
1. 格式和静态检查；
2. 类型检查；
3. 单元测试；
4. 集成测试；
5. 协议合约测试；
6. 安全负向测试；
7. 恢复测试；
8. 回归测试；
9. 数据迁移测试；
10. 构建冒烟测试。

发布前必须提供真实执行命令和结果。测试数量不是质量本身；关键状态转移、越权拒绝、异常恢复和数据一致性必须被覆盖。

---

# 第六部分：发布门禁与长期演进

## 42. MVP 完成定义

以下条件必须全部满足：

### 执行
- [ ] 可配置 OpenAI-compatible Chat Completions；
- [ ] 可执行多轮 Agent Loop；
- [ ] Action 解析和 Schema 校验；
- [ ] 至少两个安全内置工具；
- [ ] 每次工具行动经过权限判断；
- [ ] 最大步骤数、超时和预算限制；
- [ ] 取消与等待用户输入。

### 轨迹和恢复
- [ ] Run/Step/Event 持久化；
- [ ] 模型和工具调用可追溯；
- [ ] 重启后历史可查；
- [ ] uncertain 副作用不会自动重放；
- [ ] 备份可恢复。

### 学习
- [ ] FTS5 检索；
- [ ] 规则有 scope、证据和版本；
- [ ] 任务后反思可产生候选；
- [ ] 证据引用校验；
- [ ] 候选不会自动 active；
- [ ] 用户批准后发布；
- [ ] 后续任务可检索；
- [ ] 可退役和回滚。

### 评估
- [ ] 模型自述与验证成功区分；
- [ ] 记录记忆检索和使用；
- [ ] 建立基础基准任务集；
- [ ] 可以比较有/无记忆表现；
- [ ] 样本不足明确显示不确定；
- [ ] 成本、延迟和失败案例可查看。

### 安全与交付
- [ ] API Key 不泄漏；
- [ ] 文件访问被限制在工作区；
- [ ] 工具输出作为不可信数据；
- [ ] 学习不能扩大权限；
- [ ] Windows 本地可运行；
- [ ] 无 Docker；
- [ ] 导出、备份、恢复文档完整。

## 43. 版本演进路线

### V0.1：可控执行底座
- Chat Completions Provider；
- 最小 Agent Loop；
- 安全只读工具；
- 事件记录；
- SQLite 持久化；
- Run 状态和恢复。

### V0.2：第一条学习闭环
- FTS5；
- 情景经验；
- 规则候选；
- Reflector；
- 证据校验；
- 审批、版本和回滚；
- 后续任务检索使用。

### V0.3：评估与实验
- 基准任务集；
- baseline/candidate 配对；
- 记忆效用；
- 退化检测；
- 学习效果报告。

### V0.4：检索增强
- Embedding Provider；
- 向量检索；
- Hybrid ranking / RRF；
- 检索评估集；
- 记忆聚类与去重。

### V0.5：程序技能
- 声明式 Workflow；
- 技能 Schema；
- 测试生成与验证；
- 受限工具组合；
- 沙箱执行；
- 技能版本和回滚。

### V0.6：策略优化
- 影子策略；
- 规划深度建议；
- 检索预算建议；
- 模型路由实验；
- 小步发布和回滚。

### V1.0：成熟的受控学习 Harness
- 执行、记录、反思、验证、审批、发布、评估闭环稳定；
- 能以基准任务证明部分经验有持续收益；
- 有清晰的适用范围和负面案例；
- 有完整安全、恢复、备份和审计机制；
- 可替换模型与检索后端。

## 44. 正式开发的首要顺序

正式开发不要从 Dashboard 或向量数据库开始。严格按以下顺序：

1. P0：协议和工程骨架；
2. P1：最小受控 Agent Loop；
3. P2：事件持久化与崩溃恢复；
4. P3：经验检索和上下文预算；
5. P4：反思和候选提案；
6. P5：验证、审批、版本和回滚；
7. P6：实验与学习效果评估；
8. P7：UI；
9. P8：安全加固与 Windows 打包。

每阶段只有在退出条件全部满足后才能进入下一阶段。若阶段验收失败，应修复当前阶段，不以增加功能绕过问题。

## 45. 给 AI 编程 Agent 的总指令

你是本项目的实施工程 Agent。必须把本文件作为设计基线，按阶段完成，不得自行扩大范围。

执行要求：
1. 每轮开始先阅读本文件、README、当前状态和 ADR；
2. 只实施当前授权阶段；
3. 先写测试，再实现；
4. 每个行为有明确输入、输出、状态和失败处理；
5. 不使用未经验证的 API；
6. 不依赖模型原生 Tool Calling；
7. 不允许模型输出绕过 PolicyEngine；
8. 不允许学习提案直接修改 active 规则；
9. 不允许学习更新安全策略或权限；
10. 不允许任意 Shell 默认执行；
11. 不允许不确定副作用自动重放；
12. 不得删除失败测试来制造通过；
13. 不得用假数据冒充真实验收；
14. 每阶段更新 CHANGELOG、README 和实施状态；
15. 输出真实测试命令、退出码、结果和未解决问题。

每阶段报告格式：

```text
阶段：
目标：
新增文件：
修改文件：
关键设计决策：
测试命令：
测试结果：
安全负向测试：
数据库迁移：
已知问题：
未完成事项：
是否满足退出条件：
下一阶段建议：
```

## 46. 最终架构判断

本项目的竞争力不来自 Agent 层数、提示词长度、记忆条数或模型调用次数，而来自一条可信的工程闭环：

```text
受控执行
   ↓
完整轨迹
   ↓
可验证结果
   ↓
证据分级
   ↓
反思提出假设
   ↓
候选验证
   ↓
人工审批
   ↓
版本化发布
   ↓
后续任务检索
   ↓
配对评估
   ↓
保留、退役或回滚
```

最终必须坚持：

1. **经验不是事实，反思不是验证。**
2. **相似度不是可信度，命中不是效用。**
3. **审批不是测试，测试也不是权限。**
4. **任务成功不代表每一步都正确。**
5. **工具调用必须考虑副作用和崩溃一致性。**
6. **安全策略不能被学习系统修改。**
7. **学习效果必须通过未来任务结果证明。**
8. **没有足够证据时，系统应该诚实地说“不确定”。**

> **最终定义：自学习 Agent Harness 是一个以执行证据为基础、以混合记忆为知识载体、以反思为假设生成机制、以独立验证和人工审批为发布门槛、以持续实验和回滚为质量保障的持久化 Agent 控制系统。**
