# Architecture

How learning-harness is put together: modules, state machines, data model, events and extension points. Requirement identifiers (`RUN-008`, `MEM-005`, …) refer to [`development-plan-v2.md`](development-plan-v2.md).

## One path, two front-ends

```
            CLI (main.py)                 Web UI + HTTP API (api/app.py)
                   └──────────────┬──────────────┘
                                  ▼
                    application/run_service.py  — Harness
              (the tested main path; both front-ends call exactly this)
                                  │
      ┌───────────────┬───────────┼──────────────┬──────────────────┐
      ▼               ▼           ▼             ▼                  ▼
  memory/retriever  harness/   evaluation/   learning/        governance/
  (selectively      orchestrator acceptance   trajectory →     contract decision
   inject relevant  + policy   (deterministic) reflector →      · trial lifecycle
   memories)        engine +   verification   proposals         · manual overrides
                    tools/                                        · expiry
      │                                                            │
      └──────────────────────┬─────────────────────────────────────┘
                             ▼
                 persistence/  — SQLite (WAL), versioned migrations,
                                 append-only events, repositories,
                                 export · backup · replay
```

`Harness.execute()` is the whole loop: task → retrieval → controlled execution → acceptance → experience record → reflection → candidate proposals. `Harness.resume()` continues a run that is waiting for the user from a saved message snapshot.

## Execution loop (`harness/orchestrator.py`)

Each turn:

1. Check budgets (turns, wall-clock) and the cancel flag.
2. Trim old tool results if the context estimate exceeds `context_limit_tokens` (system prompt and goal are never trimmed).
3. Call the model. Retryable provider errors are retried up to `retry_max` with exponential backoff; non-retryable ones (auth, quota, bad response) fail immediately.
4. Parse the answer as exactly one JSON action. Malformed output gets one correction request, then the run fails (`ACTION_PARSE_ERROR`).
5. `final` → done. `ask_user` → ask the confirm callback; without an answer the run returns `waiting_user`.
6. `tool_call` → the three-step gate:
   - **Registered?** Unknown tools do not run.
   - **Policy** (`PolicyEngine.decide`): `deny` / `allow` / `approval_required`. In non-interactive use an approval that cannot be asked is a refusal.
   - **Replay guard**: a call whose previous result was `uncertain` is not repeated automatically; the model is told to verify with a read-only tool first.
7. Emit `tool.execution_intended` and `tool.execution_started` *before* running the tool, then exactly one of `tool.execution_succeeded | failed | uncertain`. A side-effecting tool that times out is `uncertain`, not `failed`.
8. Return the observation wrapped in `<untrusted_data>`. Identical repeated calls and results trigger stall detection.

The reported `tool_calls` counts calls that actually started executing; calls the model proposed but that were refused do not inflate it (they still consume the proposal budget).

## Three independent gates

| Gate | Question | Where |
|---|---|---|
| Action permission | May this tool call run now? | `PolicyEngine` + user approval |
| Learning publish | May this candidate become memory? | Automatic contract (`governance/contract.py`); manual approve is an override |
| Policy safety | Is the candidate itself valid and non-conflicting? | `ProposalService` (evidence, skill structure, novelty, conflict) |

Passing one never implies passing another: a perfectly executed run can produce an invalid candidate; an admitted trial memory can be rolled back later without touching the run record.

## State machines (`core/enums.py`)

**Run** (stored record): `queued → running → succeeded | failed | cancelled | interrupted`, with `running ↔ waiting_user`, `running → waiting_approval` and `recovery_pending` for restart handling. `RunRepo.set_status` rejects any transition not in `RUN_TRANSITIONS` (`RUN_ILLEGAL_TRANSITION`).

**ToolCall**: `proposed → permission_denied | pending_approval | approved → execution_intended → execution_started → succeeded | failed | uncertain`.

**Proposal**: `draft → validating → validated | validation_failed`; `validated | pending_review → approved | rejected | revision_requested`; `approved → active | monitored | rolled_back`; `active → deprecated | rolled_back`.

The orchestrator's *result status* is a separate vocabulary — `done | waiting_user | cancelled | budget | stalled | error` — mapped to run states in `run_service.STATUS_TO_RUN`.

## Learning pipeline

```
timeline + tool calls ──► build_trajectory()  ──► "[step_N] event …" / "[call <id>] tool …" / "[result] …"
                                                   valid_ref_set = every citable id
       should_reflect()?  value gate: failed / unverified / ≥ 2 executed tool calls; no reflection when the model never answered
                                                   │
                              Reflector.reflect() ─┤ one model call; output validated against ReflectionOutput;
                                                   │ refs not in valid_ref_set are dropped and recorded as dropped_refs
                                                   ▼
                           ProposalService.submit()
                             ├─ check_evidence          observations must cite real refs
                             ├─ check_proposal_evidence candidate must cite real refs, have content and a scope
                             ├─ _check_skill           skill ⇒ ≥ 1 step, every step uses a registered tool
                             ├─ check_novelty          duplicate of existing memory ⇒ "merged_support", not a new entry
                             ├─ check_conflict         opposite type + overlapping topic ⇒ contract decides by evidence strength
                             └─ evidence_level capped at E1
                                                   ▼
                                   contract ──admit──► trial memory (monitored, E1, cap + TTL)
                                            └─reject─► rejected + reason code (audited)
```

`BatchInduction` (library only, not wired into the CLI) generalises failure signatures across runs at support ≥ 3.

## Memory and retrieval (`memory/retriever.py`)

A memory item has a type (`fact | constraint | heuristic | failure_pattern | preference | skill`), a scope (`task_types`, `tools`, `keywords`, `preconditions`), a version, and per-version content (`content`, `evidence_level`, contract state, promotion record).

Retrieval: load `active` + trial (`monitored`) items → drop expired/exhausted trials → **scope check** → **relevance threshold** (task type, mentioned/implied tools, keywords, text overlap, bilingual concept match) → **IDF topical-specificity fusion** (M2: template terms shared by most memories score ≈ 0, rare subject terms and cross-language concepts dominate; admission also writes source-goal subject terms into `scope.keywords`) → rank → top-k + pack into `memory_budget_chars` → log with skip reasons.

- With an explicit `--task-type`, `task_types` must contain it. Without one, scope keywords are matched against the goal text.
- Ranking keeps the dimensions separate instead of collapsing them into one "trust" number:
  `score = 0.55·relevance + 0.10·bm25 + 0.05·embedding + 0.03·recency + 0.08·evidence + 0.06·utility + 0.05·support − risk_penalty` (M2 relevance-dominant ranking: seniority signals only break ties — the old weights let high-utility memories crowd the topically relevant one out of top-k, 20/36 candidate failures in Experiment 4)
  (hybrid multi-signal ranking aligned with Mem0/Zep; embedding signal is a local deterministic hash vector by default (`memory_embedding: hash`); `semantic` swaps in an optional local fastembed model and `siliconflow` a SiliconFlow remote model (default `BAAI/bge-m3`, `POST https://api.siliconflow.cn/v1/embeddings`, key only from the `SILICONFLOW_API_KEY` environment variable, model/base_url/timeout configurable), both falling back to the hash signal on missing key/timeout/API error so retrieval never crashes; `memory_embedding: off` disables it; only the preliminary top-50 candidates are embedded for scale (one batched request for `siliconflow`)), with credit-assignment utility from `memory/advanced.py` (Beta-smoothed, regression-weighted; 0.5 when nothing is recorded), and `risk_penalty = 0.25` after any observed regression. Namespace isolation (`memory_namespace`) filters before ranking; tiered compression fits injected blocks into the character budget (full → summary).
- Injected text is wrapped in `<untrusted_memory>` with graded authority: contract-published convention/preference/procedure entries must be applied in scope (overriding model defaults); fact and weak error-lesson entries are reference only; memory never overrides the user's current instruction, system rules or tool permissions.
- "Injected", "verified after injection" and "independent support runs" are three different counters.

`memory/embedding.py` provides the bundled local hash-embedding signal plus the optional local semantic (fastembed) and SiliconFlow remote (`BAAI/bge-m3`) providers, each with hash fallback; `memory/vector.py` defines a neural `VectorRetriever` interface with a full-text fallback (library-only). Active memories with `scope.core` form a resident core block under its own budget. `memory/typing.py` (M3) defines the five memory types (fact/convention/procedure/error_lesson/preference) with per-type admission, decay, trial and injection-priority policy plus legacy-type mapping; error lessons are weak-injected until verified success promotes them. `learning/abstraction.py` (M4) clusters related memories into a general-rule candidate (supports/conflicts/supersedes relations, contract-admitted); governance forget/restore provides explicit, audited, reversible invalidation. `governance/tuning.py` (M5) proposes bounded contract self-tuning from health metrics (audit + rollback); `learning/distill.py` distils verified trajectories into procedure candidates with tool credit and reports per-memory credit. `learning/curriculum.py` generates practice tasks from failure patterns. `memory/advanced.py` holds the top-tier alignment layer: poisoning/privacy scan, consolidation relations (supports/conflicts/supersedes), credit assignment, compression, health metrics and longitudinal reports. `learning/skill_library.py` distils procedural skills from successful trajectories (Voyager-style, contract-governed); `sdk.py` exposes `LearningHarness` for programmatic use. `memory/temporal.py` (absorption A) adds validity windows (`valid_from`/`valid_until`, distinct from trial TTL): retrieval never injects not-yet-valid/expired memories, conflicts supersede by closing validity with bidirectional links, and timelines are exposed via CLI/API/SDK/UI; old databases migrate in place. `learning/skill_evolution.py` (absorption B) versions skills (`version`/`parent_id`), stores redacted demonstrations/lessons layered `general`/`task_specific`, locates weak skills whose repair versions are kept only after held-out deterministic validation plus contract admission, and tracks Ebbinghaus strength that grows only on verified passes.

## Evaluation (`evaluation/`)

- `AcceptanceCriteria.evaluate` runs every criterion against the workspace and the reply; an evaluator crash counts as a failed check. `verified_success` only when all pass; no criteria ⇒ `passed = None`.
- `ExperimentRunner.run_paired` runs each benchmark task twice per repeat — baseline without memory, candidate with memory — in separate workspaces and alternating order, then writes a JSON report.
- `benchmark_runner.run_experiment` is the execution policy: provider-side failures are not agent failures. Transient ones (`MODEL_RATE_LIMIT`, `MODEL_UNAVAILABLE`, `MODEL_TIMEOUT`, `MODEL_BAD_RESPONSE`) are retried with exponential backoff in a fresh workspace; quota and authentication errors abort the experiment, and what already ran is saved as an invalid result. Reports carry `valid` and `provider_errors`.
- `evaluation/longitudinal.py` (M2) runs the same task family over multiple rounds — baseline round, candidate rounds with learning on (memory evolves), optional distractor tasks, retention round — and reports sample efficiency (rounds to a stable pass rate), forgetting rate (retention drop) and negative-transfer rate (baseline-pass/candidate-fail pairs); missing baseline/retention rounds report those metrics as not measurable instead of inventing values. CLI: `longitudinal` command; SDK: `longitudinal_curve`.
- `learning_effectiveness_report` refuses weak claims: `无法评估` (nothing injected), `探索性` (n < 10), `初步有效` / `退化` (pass rate moved by ≥ 10 points), `天花板` (the no-memory group already passes ≥ 95 %: the task set is too easy, nothing can be concluded either way), `效果不确定`. Published experiments: [`benchmark-results.md`](benchmark-results.md).

## Persistence (`persistence/`)

SQLite in WAL mode. Schema changes are append-only migrations in `database.MIGRATIONS`; idempotent extra columns are declared in `EXTRA_COLUMNS`.

| Table | Purpose |
|---|---|
| `runs`, `run_steps` | Run records and status history |
| `events` | Append-only timeline (the source of truth for what happened) |
| `tool_calls`, `tool_observations` | Every proposed call and its outcome text |
| `model_calls` | Per-call model, usage, latency |
| `learning_proposals` | Candidates with payload, source refs, status and validation result |
| `approvals` | Approve / reject / revoke / rollback / retire / promote audit trail |
| `memory_items`, `memory_versions` | Memory and its full version history (FTS5 trigram index with LIKE fallback) |
| `retrieval_logs` | What was ranked, injected and skipped per run |
| `evaluations`, `experiences` | Acceptance results and user feedback; one experience per run |
| `experiments` | Paired benchmark runs |

`export` redacts sensitive keys and writes JSON; `backup` copies the database through the SQLite backup API and records its SHA-256; `restore` verifies the hash first and keeps the pre-restore file; `replay` rebuilds a read-only view of a run.

### Crash recovery

`Harness.recover()` runs at CLI start-up. For each run still `running`, it looks at the last `run.owner` event (`pid`, `host`). If the owner is a live process on this machine, the run is left alone; otherwise in-flight tool calls are marked `uncertain`, a `run.interrupted` event is written and the run becomes `interrupted`. No side effect is ever replayed.

## Providers (`providers/`)

`ChatProvider` speaks only `POST {base_url}/chat/completions` with `messages` and `stream=false`. Request parameters are the intersection of a whitelist and the provider's declared capabilities. `usage` is reported as given; missing fields are `"unknown"`, never estimated.

HTTP errors are classified by status **and** the server's message: a 429 whose body says `insufficient balance` is `MODEL_QUOTA_EXHAUSTED` (not retried, with a "switch provider" hint); other 429s are `MODEL_RATE_LIMIT` (retried with backoff). Error objects carry `message_safe` only.

`sse.py` provides a streaming client (tested, not wired into the CLI).

## Security boundaries

- **Path scope** — `resolve_in_workspace` resolves the real path and requires it to be a child of the workspace root (blocks `..`, same-prefix siblings, symlink escapes).
- **No arbitrary code** — `safe_eval` walks a whitelisted AST only; `calculator` is the only expression evaluator; there is no shell tool.
- **Approval** — overwriting needs it; free-form arguments containing dangerous text need it; `--yolo` disables it for one run.
- **Local API** — `TrustedHostMiddleware` (localhost only), writes must be `application/json` and same-origin.
- **Secrets** — `ProviderConfig` stores `api_key_env`, not the key; `HarnessConfig.save()` strips any `api_key`; exports redact; the test-suite asserts that keys never appear in config, logs, exports or error messages.

## Extending

- **A tool**: decorate a function with `@tool(...)` in `tools/workspace.py` / `tools/shell.py` / `tools/web.py` or pass it in `ToolRegistry(extra_tools=…)`. Declare `risk`, `side_effects`, `approval` and `idempotent` honestly — the policy engine and the uncertain-timeout rule depend on them. Toolset v0.3: workspace list/read/write/edit/grep + shell.run(审批闸) + web.fetch(SSRF 闸) + web.search(免费降级链) + calculator/current_time (+ freehand 委托)。
- **A provider**: any OpenAI-compatible endpoint via `--preset custom` or `config.json` `providers[]`; declare `capabilities` for incompatible parameters.
- **A front-end**: call `learning_harness.application.run_service.Harness` — the same path the CLI and API use — and inject `provider_factory` / `reflector_factory` for tests.
