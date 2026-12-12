# Benchmark results

**Published result (2026-12-12): no detectable effect — the bundled tasks are too easy for the model tested.** The agent passed 30 of 30 runs *without* memory and 30 of 30 runs *with* memory. This is not evidence that memory helps. It is also not evidence that memory is useless: the no-memory group was already at 100 %, so there was nothing left to improve.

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

## What would make the next experiment informative

Not done yet — listed so that the next person does not rediscover it.

1. **A harder task set**, where the no-memory group fails part of the time: multi-step tasks with a non-obvious tool order, or a weaker model.
2. **Stricter acceptance**: check the content of a file, not only that it exists.
3. **Selective retrieval**, so that a memory is injected only when the task touches the tools it talks about.
4. **More repeats and a second model**, to see whether a gain, if one appears, transfers.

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
