# Benchmark results

**There are no published numbers yet.** The mechanism for measuring learning is built and tested, but no experiment has been run at a sample size that would justify a claim. This page will be updated only with results that were actually produced, together with the exact conditions.

What *has* been verified (2026-12-12, OpenRouter free tier, model `nvidia/nemotron-3-ultra-550b-a55b:free`) is the loop itself, not an effect:

- Run 2 of a session produced one candidate (`write_file creates parent directories automatically`, scope `file_task`).
- It was approved and published as an E1 memory.
- Run 3, a similar task, reported `注入记忆 1 条` (one memory injected) and passed acceptance.
- Run 3 did not take fewer steps than the earlier runs, because the task itself asked for a directory listing first.

That is the point: *injected ≠ used ≠ effective*. Only a paired experiment can say whether memory helps.

## How to run the experiment

```bash
learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5
```

- Every task runs `runs` times **without memory** and `runs` times **with memory**, each in a fresh workspace; the order alternates to offset rate limits and caching drift.
- A report JSON is written under `~/.learning-harness/data/bench/<timestamp>/results/`.
- Use the same model and the same task file for the whole experiment. Do not change published memories mid-experiment.

The verdict is deliberately conservative:

| Condition | Verdict |
|---|---|
| No candidate run injected any memory | `无法评估: 候选组没有注入任何记忆` |
| Fewer than 10 paired samples | `探索性: 样本不足(n=… < 10), 不能据此宣称学习效果` |
| Pass rate up | `初步有效(通过率 +X%)` |
| Pass rate down | `退化(通过率 -X%): 需要检查已发布的记忆` |
| Change within noise | `效果不确定: 变化在噪声范围内(Δ=…)` |

## How to report a result

A result is only worth sharing if it includes:

1. Date, provider, exact model id, and whether the tier was free.
2. The task file and `--runs` value (so the sample size is known).
3. How many memories were `active` at the start, and how many candidate runs actually injected one.
4. Baseline and candidate pass counts, average latency, and the verdict line printed by the command.
5. Anything unusual: quota errors, `waiting_user` runs, stalled runs.

With six bundled tasks and `--runs 5`, a full experiment is 60 model-driven runs plus reflections — expect it to take a while on a free tier, and expect rate limits.

## Template

```
Date:
Provider / model / tier:
Task file:            benchmarks/benchmark_tasks.json @ <commit>
--runs:               5   (paired samples: 30)
Active memories:      N   candidate runs with ≥1 injected: M / 30
Baseline pass:        a / 30      Candidate pass: b / 30
Average latency:      base … ms   candidate … ms
Verdict line:
Anomalies:
```
