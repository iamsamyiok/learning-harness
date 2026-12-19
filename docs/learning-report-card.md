# Learning report card

**What this is.** A model-card-style summary of what `learning-harness` has
actually measured about its own learning, updated with every experiment.
Each entry states the task set, model, baseline/candidate counts, token
overhead, the verdict **verbatim**, and the limitations. If a result is a
ceiling or inconclusive, it says so — a report card that only lists wins is
marketing, not evidence.

**Headline status (2026-12-19): preliminarily effective for convention
transfer, reproduced on two models** (Hy4-flash 0/60 → 24/60, +40 %;
deepseek-v4-flash 0/60 → 53/60, +88 %; retest after M2 retrieval +
memory authority grading 0/60 → 56/60, +93 %). First longitudinal curve
L1: 0/12 → 10/12 → 12/12 → 12/12, retention 12/12 after distractors
(short-gap probe). No claim of general reasoning improvement is
licensed. Full records: [`benchmark-results.md`](benchmark-results.md)
and `benchmarks/records/`.

## Summary table

| # | Date | Task set | Model | Baseline | Candidate | Verdict (verbatim) | What it shows |
|---|---|---|---|---|---|---|---|
| 1 | 2026-12-12 | easy set, 6 tasks × 5 | OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free` | 30/30 | 30/30 | `天花板: 无记忆组通过率已达 100%, …` | Ceiling — tasks too easy; memory cost +24 % prompt tokens, no measurable effect either way |
| 2 | 2026-12-17 | hard set, 12 tasks × 5 | AMD Token Factory `Hy4-flash` (thinking disabled via local proxy, disclosed) | 58/60 | 60/60 | `天花板: 无记忆组通过率已达 97%, …` | Ceiling again on the harder set; memory cost +38 % prompt tokens (retrieval filled top-k with generic rules) |
| 3 | 2026-12-17 | hard set rerun after retrieval fix, 12 × 5 | AMD `Hy4-flash` | 58/60 | 59/60 | `天花板: 无记忆组通过率已达 97%, …` | Still ceiling; token overhead cut +38 % → +5 %; every candidate run injected ≥ 1 memory |
| 4 | 2026-12-18 | convention transfer (preregistered), 12 × 5 | AMD `Hy4-flash` | 0/60 | 24/60 | `初步有效(通过率 +40%)` | First measurable effect: arbitrary project conventions learned in seed tasks transfer to new values. Failure attribution: retrieval miss 20, injected-not-followed 10, partially followed 6 |
| 5 | 2026-12-18 | convention-transfer retest after M2 retrieval fix, subset 6 tasks × 3 | AMD `Hy4-flash` | partial | partial | **not completed — no verdict** | Interrupted during the name task under severe provider throttling (37–172 s/call, 429s, timeouts). Partial candidate: date 3/3, money 3/3 (M1 retrieval-miss, now passed with 2 memories injected/run), truncate 0/3 (memory rolled back during seeding), name 0/2 (seed reflection timed out, memory never formed); baseline 0 in all completed runs; kb/per-mille not reached. Not a completed retest; licenses no claim. |
| 6 | 2026-12-19 | convention transfer, second model, 12 × 5 | Volcengine Ark `deepseek-v4-flash` | 0/60 | 53/60 | `初步有效(通过率 +88%)` | **Second-model reproduction**: effect holds and is stronger; failures only truncate 0/5 and boolean 3/5; token overhead +2 % |
| 7 | 2026-12-19 | convention-transfer retest after M2 retrieval + authority grading, 12 × 5 | Volcengine Ark `deepseek-v4-flash` (thinking disabled, disclosed) | 0/60 | 56/60 | `初步有效(通过率 +93%)` | Seed 12/12; retrieval miss 0, avg ≈2.4 injected/run; only failure `transfer_status_code` 1/5 (injected-but-not-followed); +3 vs Experiment 6 partly seed completeness |
| L1 | 2026-12-19 | longitudinal curve, 12 tasks × baseline + 3 candidate + retention rounds | Volcengine Ark `deepseek-v4-flash` (thinking disabled) | 0/12 | 10/12 → 12/12 → 12/12, retention 12/12 | rounds_to_stable=1, forgetting 0, negative transfer 0 | First real curve; retention is a short-gap probe after 6 distractors (minutes), not long-term retention; descriptive, n=12/round |
| E1 | 2026-12-19 | embedding paraphrase recall, 36 queries / 18 docs | hash embedding (production) vs semantic mock | — | — | miss rate@5: hash 0.611, mock 0.0 | Hash largely misses synonym paraphrases (real measurement); mock only verifies interface; SiliconFlow `BAAI/bge-m3` connected but API 401 Token invalid — real semantic numbers pending valid key |
| H1 | — | convention transfer, harder variant (compose/distractor/conflict), 24 transfer tasks | — | — | — | n/a | **Not yet run.** Task set built and offline-validated (seed gold 16/16, transfer gold 24/24, conventional defaults 0/24); no model has run it, so it licenses no claim. Protocol preregistered in [`convention-transfer-benchmark.md`](convention-transfer-benchmark.md). |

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

### Convention transfer (Experiment 4, M1): preliminarily effective, first model

Twelve seed tasks each teach an arbitrary convention a model cannot know in
advance (date `DD-Mon-YYYY`, negative money in parentheses, truncation
toward zero, semicolon CSV, Y/N booleans, per-mille, …); twelve transfer
tasks use new values and only say "follow the project convention". Offline
checks first: gold answers 12/12, conventional defaults 0/12. Protocol was
preregistered before the run
([`convention-transfer-benchmark.md`](convention-transfer-benchmark.md)).

Result: baseline **0/60**, candidate **24/60**, verdict
`初步有效(通过率 +40%)`. At the time, per the protocol, this licensed only
"preliminarily effective (convention transfer, single model)". Experiment 6
(2026-12-19, Volcengine Ark `deepseek-v4-flash`, same protocol) then
reproduced it on a second model: baseline **0/60**, candidate **53/60**,
verdict `初步有效(通过率 +88%)`, token overhead +2 %; failures were only
truncate 0/5 and boolean 3/5. The licensed claim is now "preliminarily
effective for convention transfer, reproduced on two models". It still does
not show general reasoning improvement. The boolean convention's seed failed
and is annotated separately (excluding it: 0/55 → 24/55). On the 8 tasks
whose convention memory was actually injected: 0/40 → 24/40. On the 4
retrieval-miss tasks: 0/20 → 0/20 — retrieval, not admission, was the
bottleneck, which is what M2 fixes and Experiment 5 retests.

### Retest, longitudinal curve, embedding recall (Experiments 7, L1, E1)

Experiment 7 reran the preregistered protocol on Ark deepseek-v4-flash
after M2 selective retrieval and memory authority grading: seed 12/12,
baseline **0/60**, candidate **56/60**, verdict `初步有效(通过率 +93%)`.
Retrieval miss dropped to 0 and average injection fell to ≈2.4
memories/run; the only failures are `transfer_status_code` 1/5, where the
convention memory was injected every time but the model rarely applied
the parenthetical `failed -> ST-ERR` mapping. The +3 over Experiment 6
partly reflects the complete seed; thinking was disabled explicitly in
this run (disclosed).

L1 is the first real longitudinal curve: baseline 0/12, candidate rounds
10/12 → 12/12 → 12/12 (rounds_to_stable=1, AUC 0.944), retention 12/12
after 6 distractor tasks — forgetting 0 and negative transfer 0 on a
short-gap probe (minutes), which does not show days-later retention.

E1 measures paraphrase recall: hash embedding miss rate@5 is **0.611**
(36 synonym queries, 18 docs), so hash vectors largely miss reworded
queries. A synonym-expansion mock through the semantic interface scores
0.0 miss, but that only verifies the interface. Real semantic numbers
are still missing: fastembed weights could not be downloaded, and
SiliconFlow `BAAI/bge-m3` is connected but returned `401 Token invalid`.

### What is still missing

1. **Real semantic embedding measurement** (valid SiliconFlow key, then
   rerun E1 protocol with `BAAI/bge-m3`; hash miss rate@5 is 0.611).
2. **Harder transfer variants**: the 24-task compose/distractor/conflict
   set (H1) exists and is offline-validated (gold 24/24, defaults 0/24),
   but **has not been run on any real model**; more repeats per task
   would also tighten intervals.
3. **Long-gap forgetting**: L1 retention is a short-gap probe after
   distractor tasks, not days-later retention.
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
