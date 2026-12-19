# 惯例迁移 benchmark（为打破天花板而设计；12 任务集已双模型运行，24 任务难变体待跑）

## 为什么换设计，而不是只把任务加难

前两轮（Experiment 2/3）无记忆组 58/60，天花板。只把通用任务加难，
模型会在有/无记忆两组一起失败，仍然测不出记忆的作用——因为那些任务
需要的能力模型本来就有，记忆里也没有它不知道的东西。

这套设计测的是学习真正该证明的事：**把种子阶段学到的、模型事先不可能
知道的项目惯例，迁移到没见过的新值上。**

## 结构：12 对种子 → 迁移

- `benchmarks/benchmark_tasks_convention_seed.json`：12 个种子任务，每个明说一条
  任意项目惯例并给出一个值（如日期写 `DD-Mon-YYYY`、负金额写
  `(¥1,234.50)`、小数向零截断、CSV 用分号+大写表头、布尔写 Y/N、
  人名写 `FAMILY, Given`、状态/优先级代码、十进制 KB、时长 `HhMMm`、
  千分比 `‰`、发布标签 `rel_主_次_补丁`）。
- `benchmarks/benchmark_tasks_convention_transfer.json`：12 个迁移任务，换新值，
  目标只说「按项目惯例」，不复述惯例本身。无记忆组只能按常规默认猜，
  有记忆组若种子记忆被合同准入且被检索注入，就能答对。

## 已做的离线校验（2026-12-18，未调用任何模型）

用仓库自身的 `BenchmarkDataset` + `AcceptanceCriteria`（测试 `tests/unit/test_convention_transfer_benchmark.py`，gold/naive 输出在 `benchmarks/convention_gold_and_naive.json`）：

- 两份任务集均可加载（各 12 个，验收类型合法）；
- gold 输出：迁移任务 **12/12** 通过；
- 常规默认写法（如 ISO 日期、`4.5%`、`v0.6.0`）：**0/12** 通过。

这只证明验收有区分度，不证明模型会这样答，更不证明学习有效。

## 预注册的运行协议（跑之前先定死，防事后挑结果）

1. 全新空记忆库；12 个种子任务各跑 1 次（learn 开），记录合同准入/
   拒绝条数与理由码。种子失败或记忆未准入的惯例，迁移结果单独标注，
   不混进总判定。
2. 迁移任务配对跑：runs=5，12×5×2=120 次，与前两轮同规模；
   配对阶段 learn 关，记忆不中途变化。
3. 报告必须含：每任务注入率（注入 0 条的任务说明是检索问题，
   不是学习无效）、baseline/candidate 通过数、prompt token 开销、
   判定原文。判定阈值沿用现有 verdict 规则，不为这套任务改标准。
4. 若 candidate 明显高于 baseline，只能宣称「初步有效（惯例迁移，
   单模型）」；公开宣称仍需第二个模型复现。
5. 若两组都低：先分清是种子记忆没形成、没被注入，还是注入了模型
   没照做——三种失败修法完全不同，记录里要能区分。

## 成本与风险

- 120 次迁移 + 12 次种子，量级与前两轮相同（Hy4-flash 约半小时级）。
- 惯例是任意约定，测的是「记住并迁移约定」，不测通用推理提升；
  报告里必须这样限定结论，不能扩大成「学习让模型更聪明」。

## 运行结果（2026-12-18，AMD Hy4-flash）

按上述协议执行：种子 11/12 通过（boolean 种子失败，单独标注），配对
120 次，baseline 0/60、candidate 24/60，判定原文
`初步有效(通过率 +40%)`。失败归因：检索未命中 20、注入未照做 10
（ask_user）、注入部分照做 6。种子阶段发现并修复三个 harness 问题
（配对阶段记忆冻结、单步 verified 反思门槛、巩固误取代），前两轮种子
尝试与一次中断的配对尝试均已披露在执行记录中。详情见
[`docs/benchmark-results.md`](benchmark-results.md) Experiment 4 与
`benchmarks/records/2026-12-18-amd-hy4-flash-convention-transfer.json`。

第二模型复现（2026-12-19，火山引擎 Ark `deepseek-v4-flash`，同一协议）：
baseline 0/60、candidate 53/60，判定原文 `初步有效(通过率 +88%)`，
token 开销 +2%。至此可宣称「惯例迁移初步有效，已在双模型复现」；
仍不证明通用推理提升。详情见
[`docs/benchmark-results.md`](benchmark-results.md) Experiment 6 与
`benchmarks/records/2026-12-19-ark-deepseek-v4-flash-convention-transfer.json`。

## 更难变体：组合 / 干扰 / 冲突（24 个迁移任务，尚未运行）

12 任务集在第二个模型上已接近饱和（53/60），继续在同一任务集上加重复
次数的边际信息有限。难变体测的是同一批惯例在更真实的压力下还能否迁移：

- `benchmarks/benchmark_tasks_convention_hard_seed.json`：16 个种子任务。
  除原 12 条惯例外，新增优先规则：金额四舍五入是普通小数截断的例外、
  文件名日期 `YYYYMMDD` 优先于报告日期、CSV 字段内逗号不加引号、
  大小永不换算 MB、时长永不换算天、千分比可超过 1000‰/为负、
  预发布标签点换下划线、状态/优先级完整代码表（含 pending=ST-PND、
  high=P2、normal=P3、P4 不用）、任务明写的「本次例外」优先于惯例。
- `benchmarks/benchmark_tasks_convention_hard_transfer.json`：24 个迁移
  任务，三类各 8 个，目标只说「按项目惯例」不复述定义：
  - `combo_*` 组合：一个文件里同时用 2–3 条惯例（如日期+负金额+状态、
    CSV 里人名+金额+布尔）；
  - `distractor_*` 干扰：目标里出现外部系统/草稿的默认写法
    （`2027/03/09`、`4.5%`、逗号 CSV、旧编号 P2、`1.18 MiB`…），照抄即错；
  - `conflict_*` 冲突：两条规则互相拉扯，靠种子教的优先规则裁决
    （同值 2.345 金额进位、普通小数截断；例外声明只覆盖日期字段等），
    部分任务带 `file_not_contains` 禁词验收。

离线校验（未调用任何模型，`tests/unit/test_convention_transfer_benchmark.py`，
gold/naive 在 `benchmarks/convention_hard_gold_and_naive.json`）：种子金标
16/16、迁移金标 24/24、常规默认/照抄干扰/用错优先规则 0/24。这只证明
验收有区分度，不证明学习有效。

预注册运行协议（跑之前定死）：全新空记忆库，16 个种子各跑 1 次（learn
开，记录准入/拒绝与理由码，种子失败的惯例单独标注）；24 个迁移任务配对
runs=5（24×5×2=240 次，配对阶段 learn 关、记忆冻结）；报告含每任务注入
率、三类（combo/distractor/conflict）分开的 baseline/candidate 通过数、
token 开销、判定原文；判定阈值沿用现有 verdict 规则。若 candidate 明显
高于 baseline，只能宣称「初步有效（惯例迁移难变体，单模型）」，公开宣称
仍需第二个模型在难变体上复现。
