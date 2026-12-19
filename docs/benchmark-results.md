# Benchmark results

**Published results: Experiments 1–3 hit the ceiling. Experiment 4 (convention transfer, Hy4-flash) was the first measurable effect (0/60 → 24/60); Experiment 6 reproduced it on a second model (Ark deepseek-v4-flash, 0/60 → 53/60); Experiment 7 retested after M2 retrieval + memory authority grading (0/60 → 56/60, verdict `初步有效(通过率 +93%)`), and L1 is the first real longitudinal curve (baseline 0/12 → candidate 10/12, 12/12, 12/12 → retention 12/12 after distractors). Preliminarily effective for convention transfer on two models; no general-reasoning claim.** One-page summary: [learning report card](learning-report-card.md).

## Experiment 1 — 2026-12-12

| Item | Value |
|---|---|
| Date | 2026-12-12, 19:24–19:46 (UTC+8); the paired phase took 16 min 42 s |
| Provider · model · tier | OpenRouter · `nvidia/nemotron-3-ultra-550b-a55b:free` · free tier, US$ 0 |
| Tasks | `benchmarks/benchmark_tasks.json`, 6 tasks, all `file_task` |
| Command | `learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5 --gap 2 --max-retries 4` |
| Paired samples | 30 (6 tasks × 5 repeats; one run without memory and one run with memory per sample) |
| Active memories at the start | 2 |
| Candidate runs that injected at least one memory | 30 / 30 (both memories, every run) |
| Provider errors retried / unresolved | 0 / 0 — the report's `valid` flag is `true` |

### How the two memories were produced

The rule was fixed before the experiment started, so that nobody could pick the memories that happened to work.

1. **Seed.** The six tasks were run once each with reflection on and an empty memory. The reflector filed two candidates: two runs produced one each, three runs reported nothing worth learning, and one single-step success was not reflected at all.
2. **Approval rule.** *Approve every candidate that passed validation; none hand-picked.* Both were rules at grade E1:
   - *Use calculator then write_file for arithmetic file_task* (from `calc_to_file`)
   - *Write current local date to file in YYYY-MM-DD format* (from `today`)
3. **Paired phase.** Every task was run five times without memory and five times with memory, each in a fresh workspace, alternating the order. Learning was switched off for this phase, so the memory did not change mid-experiment.

### Result

| | Without memory (baseline) | With memory (candidate) |
|---|---|---|
| Passed deterministic acceptance | **30 / 30** | **30 / 30** |
| Average latency | 15.3 s (median 14.3; range 8–26) | 14.2 s (median 13.3; range 9–26) |
| Model calls per run | 3.27 | 3.40 |
| Tool calls per run | 2.17 | 2.40 |
| Prompt tokens per run | 3,390 | 4,209 |
| Memories injected per run | 0 | 2 |

Per task, both groups passed 5 / 5 on all six tasks (`todo_file`, `inventory`, `calc_to_file`, `sum_of_values`, `guide_only`, `today`).

The verdict printed by the command when the experiment finished:

```text
═══ 配对实验结果 ═══
  无记忆(baseline): 通过 30/30 · 平均 15258.1 ms          ← without memory: passed 30/30 · average 15.3 s
  有记忆(candidate): 通过 30/30 · 平均 14155.8 ms          ← with memory:    passed 30/30 · average 14.2 s
  样本量: 30                                               ← sample size: 30
  结论: 效果不确定: 变化在噪声范围内(Δ=+0%)                 ← verdict: inconclusive, change within noise (Δ = +0 %)
```

That wording is too generous to this result. "Within noise" suggests an effect might be hiding under the variation. It is not: both groups hit the ceiling. The report was therefore extended, and the same saved result now reads:

```text
天花板: 无记忆组通过率已达 100%, 没有提升空间 —— 这组任务对这个模型太简单, 测不出记忆的作用(既不能说有效, 也不能说没用); 换更难或验收更严的任务再测
```

*Ceiling: the no-memory group already passes 100 %, so there is no room to improve. This task set is too easy for this model; it cannot show whether memory helps — it proves neither that it works nor that it does not. Measure again with harder or more strictly checked tasks.*

### What this result says

- **No learning effect was observed, and none could have been.** The model solves all six tasks unaided.
- **Memory had a measurable cost.** Runs with memory used about 820 more prompt tokens per run (+24 %) and did not take fewer model calls (3.40 against 3.27) or tool calls (2.40 against 2.17).
- **The latency difference is not a finding.** 14.2 s against 15.3 s lies inside the 8–26 s spread between individual runs on a free tier.
- **Retrieval was not selective.** Both memories were injected into every candidate run, including tasks they do not concern — the date rule went into the inventory task, the calculator rule into the todo task. Scope matching works on the task type, and all six tasks share `file_task`. Irrelevant memories cost tokens now and will add noise as the library grows.
- **Two tasks are checked loosely.** `today` only verifies that the file exists; `guide_only` only verifies that it contains `-`. For those tasks "passed" is a low bar.

What the experiment does establish is narrower: seed → propose → approve → paired runs → report ran end to end at n = 30, with 60 model-driven runs, 200 model calls and no provider-side error. The retry and abort paths are covered by tests, not by this run.

### Note on the code used

The experiment ran on the development tree that was released as v0.1.1. Two source files were edited after the paired phase had started, and neither changes how runs are executed or counted: `main.py` (progress output is now flushed line by line) and `evaluation/metrics.py` (the ceiling verdict above; pass rates and the delta are computed as before).

## Experiment 2 — 2026-12-17 (AMD Token Factory, Hy4-flash, hard task set)

**Ceiling again — but now on the harder seeded set, with a different model.**
Baseline passed 58/60, candidate 60/60. The verdict printed by the command:

```text
无记忆(baseline): 通过 58/60 · 平均 24918.8 ms
有记忆(candidate): 通过 60/60 · 平均 22001.8 ms
样本量: 60
结论: 天花板: 无记忆组通过率已达 97%, 没有提升空间 —— 这组任务对这个模型太简单, 测不出记忆的作用(既不能说有效, 也不能说没用); 换更难或验收更严的任务再测
```

| Item | Value |
|---|---|
| Date | 2026-12-17 (UTC+8), seed + paired phase |
| Provider · model | AMD Token Factory · `Hy4-flash` (echo `self-dploy/Hy4-flash`), thinking disabled via the local proxy (disclosed; reasoning otherwise consumes `max_tokens`) |
| Tasks | `benchmarks/benchmark_tasks_hard.json`, 12 tasks with seed files |
| Command | `learning-harness benchmark --tasks benchmarks/benchmark_tasks_hard.json --runs 5 --gap 2` |
| Seed | 12/12 verified success; contract approved 11 proposals, rejected 2; memories active 5 / monitored 4 / superseded 2 |
| Paired samples | 60 (12 tasks × 5 repeats) |
| Candidate runs injecting ≥1 memory | 50 / 60 (10 tasks × 5 memories each; `preserve_header_footer` and `idempotent_marker` injected 0) |
| Provider errors retried / unresolved | 0 / 0 — `valid: true` |
| Prompt tokens per run | baseline 6,668 · candidate 9,194 (+38 %) |
| Latency | mean baseline 24.9 s · candidate 22.0 s; median baseline 17.1 s · candidate 19.6 s (baseline mean is skewed by two ~218 s provider-latency outliers) |
| Failures | baseline only: `count_errors_in_log` 1/5, `date_arithmetic_fixed` 1/5 — model errors, no provider error codes |

Full sanitized execution record:
[`benchmarks/records/2026-12-17-amd-hy4-flash-round1.json`](../benchmarks/records/2026-12-17-amd-hy4-flash-round1.json)
and the paired log beside it.

### What this result says

- **Still no measurable learning effect, and still a ceiling.** 58/60 without
  memory leaves almost no room; 60/60 with memory proves neither benefit nor
  harm. A public effectiveness claim still needs a task set where the
  no-memory group fails materially more often, plus a second model.
- **Memory cost is now the clearest signal.** Candidate runs used +38 %
  prompt tokens, +0.45 model calls and +0.67 tool calls per run, and were
  slower at the median. Retrieval filled top-k with generic read-back rules:
  the relevance floor for same-task-type memories was ≈0.413 after BM25
  blending, above the old 0.34 threshold, so unrelated memories were
  injected into 10 of 12 tasks. Two tasks whose goals contain no implied-tool
  words injected nothing, including the one memory written for them.
- **Harness bugs found by this run and fixed** (see CHANGELOG): `health`
  crashed on real audit-scope shapes; benchmark runs could not overwrite seed
  files in non-interactive mode; benchmark records dropped token usage and
  task type; retrieval threshold was not re-applied after BM25 blending
  (default threshold now 0.45, best candidate still kept); implied-tool
  vocabulary missed insert/ensure goals.

## Experiment 3 — 2026-12-17 round 2 (same provider/model, fixed harness)

After the round-1 fixes (retrieval threshold re-applied after BM25 blending,
default `memory_min_relevance` 0.45, implied-tool vocabulary extended,
benchmark token/task-type recording), the same experiment was rerun from a
fresh seed. Seed: 11/12 verified success (`rounding_half_up` failed);
contract approved 11, rejected 2. The first paired attempt was interrupted
by a runtime restart at 96/120 runs and discarded; the record below is the
full rerun (2 transient provider errors retried successfully, `valid: true`).

```text
无记忆(baseline): 通过 58/60 · 平均 18977.6 ms · 平均 prompt tokens 6931.8
有记忆(candidate): 通过 59/60 · 平均 22116.0 ms · 平均 prompt tokens 7296.1
样本量: 60
结论: 天花板: 无记忆组通过率已达 97%, 没有提升空间 —— 这组任务对这个模型太简单, 测不出记忆的作用(既不能说有效, 也不能说没用); 换更难或验收更严的任务再测
```

| Metric | Round 1 | Round 2 |
|---|---|---|
| Baseline pass | 58/60 | 58/60 |
| Candidate pass | 60/60 | 59/60 |
| Candidate runs injecting ≥1 memory | 50/60 | 60/60 |
| Memories injected per candidate run | ≈4.2 (usually top-k 5) | ≈1–2 (5 only on `grep_then_edit`) |
| Prompt tokens/run, baseline → candidate | 6,668 → 9,194 (+38 %) | 6,932 → 7,296 (+5 %) |
| Median latency, baseline → candidate | 17.1 s → 19.6 s | 14.8 s → 15.2 s |
| Failures | baseline: count/date 1 each | date arithmetic: baseline 2, candidate 1 |

The retrieval fix removed most of the memory token overhead (+38 % → +5 %)
and every candidate run now injects at least one memory, including the two
tasks that injected none in round 1. The verdict is unchanged: ceiling.
`date_arithmetic_fixed` failures in both conditions are model arithmetic
errors, not provider or harness errors. Full sanitized record:
[`benchmarks/records/2026-12-17-amd-hy4-flash-round2.json`](../benchmarks/records/2026-12-17-amd-hy4-flash-round2.json).


## Experiment 4 — 2026-12-18 (AMD Token Factory, Hy4-flash, convention transfer)

The preregistered protocol in
[`docs/convention-transfer-benchmark.md`](convention-transfer-benchmark.md) was
executed as written: fresh empty memory, 12 seed tasks once each with learning
on, then 12 transfer tasks × 5 repeats × 2 conditions = 120 paired runs,
learning off and memory frozen during the paired phase, verdict thresholds
unchanged. Three harness bugs were found by the seed phase and fixed before
the final run (below); two earlier seed attempts and one interrupted paired
attempt (runtime restart at 30/120) were discarded and are disclosed in the
record, not mixed into the result.

```text
无记忆(baseline): 通过 0/60 · 平均 27744.6 ms · 平均 prompt tokens 6918.6
有记忆(candidate): 通过 24/60 · 平均 9624.2 ms · 平均 prompt tokens 3513.5
样本量: 60
结论: 初步有效(通过率 +40%)
```

| Item | Value |
|---|---|
| Date | 2026-12-18 (UTC+8), seed + paired phase |
| Provider · model | AMD Token Factory · `Hy4-flash` (echo `self-dploy/Hy4-flash`), thinking disabled via the local proxy (disclosed), temperature 0.2, `max_tokens` 4096 |
| Tasks | seed `benchmarks/benchmark_tasks_convention_seed.json`, transfer `benchmarks/benchmark_tasks_convention_transfer.json` |
| Command | `learning-harness benchmark --tasks benchmarks/benchmark_tasks_convention_transfer.json --runs 5 --gap 2` |
| Seed (final attempt) | 11/12 verified success (`seed_boolean_yn` wrote `Y` instead of `active=Y`, annotated separately per protocol); proposals approved 16, rejected 1 (`CONTRACT_ACCEPTANCE_FAILED`), merged as support 1; memories before paired phase: active 2 / monitored 13 / superseded 1 |
| Paired samples | 60 (12 tasks × 5 repeats) |
| Candidate runs injecting ≥1 memory | 60 / 60 (3–5 memories each); the task's own convention memory was injected in 40/60 candidate runs (8 of 12 tasks, 5/5 each) |
| Provider errors retried / unresolved | 0 / 0 — `valid: true` |
| Prompt tokens per run | baseline 6,919 · candidate 3,514 (−49 %; baseline runs flail for more turns — 4.2 model calls/run vs 1.7 — so this is not a like-for-like memory-cost comparison) |
| Latency | mean baseline 27.7 s · candidate 9.6 s; median 21.6 s → 9.0 s |
| Contract disposition | verdict preliminarily effective → 7 participating trial memories auto-promoted to E3 |

Per task (baseline → candidate, own convention memory injected):

| Task | Baseline | Candidate | Own memory injected |
|---|---|---|---|
| date format | 0/5 | 5/5 | 5/5 |
| status code | 0/5 | 5/5 | 5/5 |
| duration format | 0/5 | 5/5 | 5/5 |
| release tag | 0/5 | 5/5 | 5/5 |
| CSV semicolon | 0/5 | 2/5 | 5/5 |
| priority code | 0/5 | 2/5 | 5/5 |
| boolean Y/N | 0/5 | 0/5 | 5/5 (seed failed; failure-pattern memory) |
| per-mille | 0/5 | 0/5 | 5/5 |
| money negative | 0/5 | 0/5 | 0/5 |
| truncate decimal | 0/5 | 0/5 | 0/5 |
| name format | 0/5 | 0/5 | 0/5 |
| file size KB | 0/5 | 0/5 | 0/5 |

Excluding the seed-failed boolean convention (per protocol): baseline 0/55,
candidate 24/55. On the 8 tasks whose convention memory was actually
injected: 0/40 → 24/40. On the 4 retrieval-miss tasks: 0/20 → 0/20.

Full sanitized execution record:
[`benchmarks/records/2026-12-18-amd-hy4-flash-convention-transfer.json`](../benchmarks/records/2026-12-18-amd-hy4-flash-convention-transfer.json)
and the paired log beside it.

### What this result says

- **Preliminarily effective — for convention transfer, on one model.** The
  no-memory group cannot guess arbitrary conventions (0/60, as the offline
  naive-default check predicted); with memory, 24/60. Per the preregistered
  protocol this licenses only the claim "初步有效（惯例迁移，单模型）". It does
  not show general reasoning improvement, and a public effectiveness claim
  still needs a second model to reproduce it.
- **Failure attribution (candidate 36 failures):** retrieval miss 20
  (money/truncate/name/KB convention memories were formed and admitted but
  never injected — four always-injected high-utility memories plus the
  3,000-char budget crowded them out of top-k); injected but not followed 10
  (boolean/per-mille: model asked the user instead of writing, 0 tool calls —
  the injected boolean failure-pattern memory teaches disambiguation);
  injected and partially followed 6 (CSV/priority applied the convention
  inconsistently, e.g. `P5` without the `priority=` prefix). Memory not
  formed: 0 in the final seed (boolean convention itself was never verified
  in seed and is annotated separately).
- **Retrieval is now the bottleneck, not admission.** Relevance saturates
  (task type + implied tool + ≥3 shared tokens = 1.0) for most same-type
  memories, so ranking falls back to evidence/utility and the same four
  memories inject into every task. Fixing selective retrieval is the next
  experiment's prerequisite; it was deliberately not tuned after seeing
  these results.
- **Harness bugs found by this run and fixed** (see CHANGELOG): paired
  benchmark runs mutated memory state mid-experiment (trial sweep, usage/
  outcome counting, lifecycle promotion/rollback) despite the protocol's
  "memory does not change mid-experiment" — now frozen, disposition once at
  the end; the reflection value gate skipped single-step verified successes
  by step count, so 11/12 convention seeds never formed memory — now
  `file_contains`-verified single steps reflect; consolidation superseded
  distinct conventions whose templated reflector wording was textually
  similar — conflicts/supersedes now require same-subject titles and only
  the strongest relation is disposed.

## What would make the next experiment informative

Updated after Experiments 6–7 and L1 — listed so that the next person does not rediscover it.

1. ~~A second model~~ — done (Experiment 6), retested after M2 + authority grading (Experiment 7).
2. ~~Selective retrieval~~ — M2 fix retested: retrieval miss 0 in Experiment 7, avg injected ≈2.4/run.
3. **Harder transfer variants**: conventions that must compose, or transfer under distractor conventions, to test whether the gain survives interference.
4. **More repeats** for tighter intervals on per-task rates (n=5 per task is coarse).
5. **Real semantic embedding numbers** (SiliconFlow `BAAI/bge-m3` once a valid key is connected) against the hash miss rate@5 of 0.611 on paraphrases.
6. **Long-gap forgetting**: retention days later, not minutes after distractors (L1 is a short-gap probe).


## Experiment 6 — 2026-12-19 (Volcengine Ark, deepseek-v4-flash, convention transfer, second model)

Same preregistered protocol as Experiment 4, second model: fresh empty
memory, 12 seed tasks once, then 12 transfer tasks x 5 x 2 = 120 paired
runs, memory frozen during the paired phase.

```text
无记忆(baseline): 通过 0/60 · 平均 14822.4 ms · 平均 prompt tokens 6120.9
有记忆(candidate): 通过 53/60 · 平均 11432.4 ms · 平均 prompt tokens 6251.7
样本量: 60
结论: 初步有效(通过率 +88%)
```

| Item | Value |
|---|---|
| Date | 2026-12-19 (UTC+8) |
| Provider · model | Volcengine Ark · `deepseek-v4-flash` (echo `deepseek-v4-flash-ga-260731`), temperature 0.2, `max_tokens` 4096 |
| Seed | 11/12 verified (`seed_boolean_yn` failed again); 15 memories before paired phase (active 7 / monitored 8) |
| Candidate injecting ≥1 | 60/60; provider errors 0/0, `valid: true` |
| Prompt tokens | baseline 6,121 · candidate 6,252 (+2 %) |
| Candidate failures | `transfer_truncate_decimal` 0/5, `transfer_boolean_yn` 3/5; all other 10 tasks 5/5 |
| Contract disposition | 8 trial memories auto-promoted |

**Second-model reproduction achieved.** Hy4-flash (Experiment 4):
0/60 → 24/60 (+40 %). deepseek-v4-flash: 0/60 → 53/60 (+88 %). The
convention-transfer effect reproduces across two models from different
providers; this licenses the claim "preliminarily effective for
convention-transfer learning, reproduced on two models". It still does
not show general reasoning improvement. Sanitized record:
[`benchmarks/records/2026-12-19-ark-deepseek-v4-flash-convention-transfer.json`](../benchmarks/records/2026-12-19-ark-deepseek-v4-flash-convention-transfer.json).


## Experiment 7 — 2026-12-19 (Ark deepseek-v4-flash, retest after M2 retrieval + memory authority grading)

Same preregistered protocol on code `97f22ea` (PR #19): fresh empty memory,
12 seed tasks once, 12 transfer tasks × 5 × 2 = 120 paired runs, memory
frozen during the paired phase. Thinking disabled explicitly
(`thinking:{type:disabled}`, disclosed; the Experiment 6 run used the
channel default), temperature 0.2, `max_tokens` 4096, hash embedding.

```text
无记忆(baseline): 通过 0/60 · 平均 12087.7 ms · 平均 prompt tokens 5732.9
有记忆(candidate): 通过 56/60 · 平均 6959.9 ms · 平均 prompt tokens 4098.0
样本量: 60
结论: 初步有效(通过率 +93%)
```

| Item | Value |
|---|---|
| Seed | 12/12 verified (Experiment 6: 11/12, boolean seed failed) |
| Memories before paired | 14 total, 13 injectable (active 5 / monitored 8 / superseded 1) |
| Candidate injecting ≥1 | 60/60, avg ≈2.4 memories/run (Experiment 6: ≈4.9); provider errors 0/0, `valid: true` |
| Candidate failures | only `transfer_status_code` 1/5; all other 11 tasks 5/5 (truncate and boolean, the Experiment 6 failures, now 5/5 each) |
| Contract disposition | 8 trial memories auto-promoted |

**Failure attribution:** the 4 failures are injected-but-not-followed — the
status convention memory was injected in all 5 runs, but its title/content
foreground `completed -> ST-CMP` and mention `failed -> ST-ERR` only
parenthetically; the model applied it once. Retrieval miss: 0. The +3 runs
over Experiment 6 (53 → 56) partly reflect the complete seed, not retrieval
alone; no significance claim on the difference. Record:
[`benchmarks/records/2026-12-19-ark-retest-authority.json`](../benchmarks/records/2026-12-19-ark-retest-authority.json).

## L1 — 2026-12-19 (Ark deepseek-v4-flash, first longitudinal curve)

Fresh empty memory; seed 12 (12/12 verified) → baseline round (no memory)
→ candidate rounds r1–r3 (memory + learning on, memory evolves) → 6
distractor tasks (learning off, 4/6 passed) → retention round (memory,
learning off). 78 model-driven runs, n=12 tasks/round, provider errors
0/0, `valid: true`, thinking disabled (disclosed).

```text
[baseline r0]  通过 0/12 (0%)   · 平均注入 0.0 条  · 平均 prompt tokens 5656.2
[candidate r1] 通过 10/12 (83%) · 平均注入 4.17 条 · 平均 prompt tokens 4837.9
[candidate r2] 通过 12/12 (100%) · 平均注入 3.75 条 · 平均 prompt tokens 4038.2
[candidate r3] 通过 12/12 (100%) · 平均注入 3.75 条 · 平均 prompt tokens 4207.3
[retention r4] 通过 12/12 (100%) · 平均注入 3.83 条 · 平均 prompt tokens 4583.2
sample efficiency: rounds_to_stable=1 rounds_to_half=1 peak=1.0
遗忘率: absolute_drop_vs_last=0.0, relative_drop_vs_peak=0.0
负迁移(末轮): paired=12, negative=0, positive=12, negative_transfer_rate=0.0
```

Sample efficiency: stable (≥80 % for 2 rounds) from round 1; mean pass
rate (AUC) 0.944. Forgetting 0 and negative transfer 0 **on this probe** —
retention was minutes later after 6 distractors, not days later, so this
does not show long-term retention. The curve is descriptive (memory
evolves between rounds), not causal evidence of paired-experiment
strength. Record:
[`benchmarks/records/2026-12-19-ark-longitudinal.json`](../benchmarks/records/2026-12-19-ark-longitudinal.json).

## Embedding paraphrase recall — 2026-12-19 (hash measured; semantic pending)

12 convention docs + 6 distractor docs, 36 hand-written paraphrase queries
(synonym wording avoiding doc keywords), rank of the target doc. Hash
embedding (production default, real measurement): recall@1 0.167,
recall@5 0.389, **miss rate@5 0.611**, MRR 0.304 — hash vectors largely
miss synonym paraphrases, which is the case for a real semantic model.
The semantic interface was exercised with a synonym-expansion **mock**
(recall@5 1.0), which only verifies the interface and dataset ceiling,
not model quality. Real semantic measurement is pending: fastembed local
weights could not be downloaded (HuggingFace timeout/block, abandoned),
and SiliconFlow `BAAI/bge-m3` is connected but the API returned
`401 Token is invalid`, so no bge-m3 numbers exist yet; rerun the same
protocol once a valid key is connected. Record:
[`benchmarks/records/2026-12-19-embedding-paraphrase-recall.json`](../benchmarks/records/2026-12-19-embedding-paraphrase-recall.json).

## How to run the experiment

```bash
learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5 --gap 2
```

- Every task runs `runs` times **without memory** and `runs` times **with memory**, each in a fresh workspace; the order alternates to offset rate limits and caching drift.
- A report JSON is written under `~/.learning-harness/data/bench/<timestamp>/results/`.
- Use the same model and the same task file for the whole experiment. Do not change published memories mid-experiment.
- `--gap` pauses between runs (useful on a free tier); `--max-retries` sets how often a run is repeated after a transient provider error, in a fresh workspace. Quota and authentication errors abort the experiment, and what already ran is saved as an invalid result.

The verdict is deliberately conservative:

| Condition | Verdict |
|---|---|
| No candidate run injected any memory | `无法评估: 候选组没有注入任何记忆` (cannot be evaluated) |
| Fewer than 10 paired samples | `探索性: 样本不足(n=… < 10), 不能据此宣称学习效果` (exploratory) |
| Pass rate up by at least 10 points | `初步有效(通过率 +X%)` (preliminarily effective) |
| Pass rate down by at least 10 points | `退化(通过率 -X%): 需要检查已发布的记忆` (regression) |
| No-memory group already passes ≥ 95 % | `天花板: … 这组任务对这个模型太简单, 测不出记忆的作用` (ceiling — nothing to conclude either way) |
| Otherwise | `效果不确定: 变化在噪声范围内(Δ=…)` (inconclusive) |

## How to report a result

A result is only worth sharing if it includes:

1. Date, provider, exact model id, and whether the tier was free.
2. The task file and `--runs` value (so the sample size is known).
3. How the memories were produced and approved, and how many candidate runs actually injected one.
4. Baseline and candidate pass counts, average latency, and the verdict line printed by the command.
5. Anything unusual: quota errors, `waiting_user` runs, stalled runs, and whether `valid` is `true`.

With six bundled tasks and `--runs 5`, a full experiment is 60 model-driven runs; on the free tier used above it took about 17 minutes and about 269,000 tokens including the seed runs.

## Template

```text
Date:
Provider / model / tier:
Task file:            benchmarks/benchmark_tasks.json @ <commit>
--runs:               5   (paired samples: 30)
Active memories:      N   candidate runs with ≥1 injected: M / 30
Baseline pass:        a / 30      Candidate pass: b / 30
Average latency:      base … s   candidate … s
Verdict line:
Anomalies:
```
