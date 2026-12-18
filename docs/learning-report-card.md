# Learning report card

**What this is.** A model-card-style summary of what `learning-harness` has
actually measured about its own learning, updated with every experiment.
Each entry states the task set, model, baseline/candidate counts, token
overhead, the verdict **verbatim**, and the limitations. If a result is a
ceiling or inconclusive, it says so — a report card that only lists wins is
marketing, not evidence.

**Headline status (2026-12-19): preliminarily effective for convention
transfer, reproduced on two models** (Hy4-flash 0/60 → 24/60, +40 %;
deepseek-v4-flash 0/60 → 53/60, +88 %). No claim of general reasoning
improvement is licensed. Full records:
[`benchmark-results.md`](benchmark-results.md) and
`benchmarks/records/`.

## Summary table

| # | Date | Task set | Model | Baseline | Candidate | Verdict (verbatim) | What it shows |
|---|---|---|---|---|---|---|---|
| 1 | 2026-12-12 | easy set, 6 tasks × 5 | OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free` | 30/30 | 30/30 | `天花板: 无记忆组通过率已达 100%, …` | Ceiling — tasks too easy; memory cost +24 % prompt tokens, no measurable effect either way |
| 2 | 2026-12-17 | hard set, 12 tasks × 5 | AMD Token Factory `Hy4-flash` (thinking disabled via local proxy, disclosed) | 58/60 | 60/60 | `天花板: 无记忆组通过率已达 97%, …` | Ceiling again on the harder set; memory cost +38 % prompt tokens (retrieval filled top-k with generic rules) |
| 3 | 2026-12-17 | hard set rerun after retrieval fix, 12 × 5 | AMD `Hy4-flash` | 58/60 | 59/60 | `天花板: 无记忆组通过率已达 97%, …` | Still ceiling; token overhead cut +38 % → +5 %; every candidate run injected ≥ 1 memory |
| 4 | 2026-12-18 | convention transfer (preregistered), 12 × 5 | AMD `Hy4-flash` | 0/60 | 24/60 | `初步有效(通过率 +40%)` | First measurable effect: arbitrary project conventions learned in seed tasks transfer to new values. Failure attribution: retrieval miss 20, injected-not-followed 10, partially followed 6 |
| 5 | 2026-12-18 | convention-transfer retest after M2 retrieval fix, subset 6 tasks × 3 | AMD `Hy4-flash` | partial | partial | **not completed — no verdict** | Interrupted during the name task under severe provider throttling (37–172 s/call, 429s, timeouts). Partial candidate: date 3/3, money 3/3 (M1 retrieval-miss, now passed with 2 memories injected/run), truncate 0/3 (memory rolled back during seeding), name 0/2 (seed reflection timed out, memory never formed); baseline 0 in all completed runs; kb/per-mille not reached. Not a completed retest; licenses no claim. |
| 6 | 2026-12-19 | convention transfer, second model, 12 × 5 | Volcengine Ark `deepseek-v4-flash` | 0/60 | 53/60 | `初步有效(通过率 +88%)` | **Second-model reproduction**: effect holds and is stronger; failures only truncate 0/5 and boolean 3/5; token overhead +2 % |
| L1 | — | longitudinal curve | AMD `Hy4-flash` | — | — | n/a | **Not yet run.** Tool implemented and unit-tested; first real curve data still pending. |

## Experiment notes

### Hard task set, rounds 1–2 (Experiments 2–3): ceiling, twice

The seeded hard set (edit traps, exact formats, log counting, rounding,
fixed-date arithmetic) was designed to be harder than the easy set. The
no-memory group still passed 58/60 in both rounds, so **neither round can
show whether memory helps or hurts** — the verdict is ceiling, not
"inconclusive" and not "effective". What the two rounds did measure is
cost: round 1 candidate runs used +38 % prompt tokens because generic
same-task-type memories filled top-k; after the retrieval-threshold fix,
round 2 overhead fell to +5 % with the same ceiling verdict. Two
`date_arithmetic_fixed` failures in both conditions are model arithmetic
errors, not harness errors.

### Convention transfer (Experiment 4, M1): preliminarily effective, one model

Twelve seed tasks each teach an arbitrary convention a model cannot know in
advance (date `DD-Mon-YYYY`, negative money in parentheses, truncation
toward zero, semicolon CSV, Y/N booleans, per-mille, …); twelve transfer
tasks use new values and only say "follow the project convention". Offline
checks first: gold answers 12/12, conventional defaults 0/12. Protocol was
preregistered before the run
([`convention-transfer-benchmark.md`](convention-transfer-benchmark.md)).

Result: baseline **0/60**, candidate **24/60**, verdict
`初步有效(通过率 +40%)`. Per the protocol this licenses only the claim
"preliminarily effective (convention transfer, single model)". It does not
show general reasoning improvement. The boolean convention's seed failed
and is annotated separately (excluding it: 0/55 → 24/55). On the 8 tasks
whose convention memory was actually injected: 0/40 → 24/40. On the 4
retrieval-miss tasks: 0/20 → 0/20 — retrieval, not admission, was the
bottleneck, which is what M2 fixes and Experiment 5 retests.

### What is still missing

1. **Second-model reproduction** of the convention-transfer gain —
   required before any public effectiveness claim. Not yet run.
2. **Harder transfer variants** (composing conventions, distractor
   conventions) and more repeats per task for tighter intervals.
3. **Long-gap forgetting**: the first longitudinal retention probe is a
   short-gap probe after distractor tasks, not days-later retention.
4. **General-task learning**: all non-ceiling evidence so far is
   convention transfer; nothing yet shows improvement on tasks the model
   can already attempt unaided.

## How to read future entries

- Verdict thresholds are fixed in code (`evaluation/metrics.py`) and are
  not tuned per experiment: ≥ +10 points preliminarily effective,
  ≤ −10 regression, baseline ≥ 95 % ceiling, n < 10 exploratory,
  no injection cannot-evaluate.
- Subset runs disclose their scale and selection rationale in the record;
  tasks and acceptance criteria are never edited to improve a score.
- Provider conditions that affect results (thinking disabled via proxy,
  temperature, `max_tokens`, rate-limit retries) are disclosed per run.
