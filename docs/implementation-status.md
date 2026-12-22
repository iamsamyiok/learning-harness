# Implementation status

Learning publication defaults to the **automatic learning contract**
(`learning_mode: "contract"`, v0.6): candidates from deterministically
verified runs with real evidence, specific scope and low risk are admitted as
trial memories (`monitored`, injection cap + TTL); others are auto-rejected
with reason codes. Trial memories auto-promote on repeated verified success
and auto-roll-back on regressions or a regressing benchmark verdict. No human
approval queue is involved; `learning_mode: "review"` restores the legacy
queue, and manual approve/reject/revoke/rollback/retire/promote remain as
overrides. `autonomy` is separate: it only governs *tool execution* approval
(`review` default, `auto` auto-approves approval-required tools including
shell, never denied actions).

What works, how it is verified, and what is not there yet. This page is the
source of truth for claims made in the README; update it when code changes.
`python scripts/check_docs.py` (run in CI) checks command/flag/link validity,
version sync across pyproject/`__init__`/CHANGELOG, no hard-coded test
counts, no duplicate README headings and no stale human-approval positioning.

Legend: **✓ tested** — covered by an automated test that fails if the
behaviour breaks · **○ untested** — code exists but no test exercises it ·
**✗ missing**.

## Shipped and tested

| Area | Behaviour | Verified by |
|---|---|---|
| Execution loop | one JSON action per turn, tool then final, observations as `<untrusted_data>` | `test_loop_runs_tools_then_final` |
| Budgets | turn limit stops an endless loop; refused calls still consume the proposal budget; per-run token budget `max_run_tokens` cumulative across retries | `test_turn_budget_stops_an_endless_loop`, `test_run_token_budget_stops_run` |
| Degeneration guard | repeated/embedded tool-call JSON executes only the first (circuit breaker), degenerate reply truncated in context, format correction x2, acceptance-failure repair retry with lesson (off under benchmark freeze) | `test_tool_degeneration_fix.py` |
| Parse handling | one correction request, then fail/degrade closed | `test_bad_output_is_corrected_once_then_fails_closed` |
| Ask user | `waiting_user` pause, resume with the answer, nothing executed while waiting | `test_ask_user_pauses_and_resume_continues`, CLI ask-user test |
| Tool approval gate | overwrite/shell require approval in `dangerous` mode; refusal leaves files untouched; `all` / `yolo` modes; `autonomy=auto` auto-approves tools only | `test_overwrite_needs_approval_and_refusal_keeps_file`, `test_policy_modes`, `test_auto_approval` |
| Path scope | `..`, same-prefix sibling, symlink escape rejected | `test_path_traversal_and_sibling_prefix_rejected`, `test_symlink_escape_rejected` |
| Tools | `workspace.list_files/read_file/write_file/edit/grep`, `shell.run` + background shell (approval gate, secret-scrubbed child env, cwd pinned, dangerous patterns double-gated), `web.fetch` (SSRF hard gate, per-hop redirect revalidation), `web.search` (Tavily/Exa → DuckDuckGo), `plan`, `calculator`, `current_time`, MCP stdio servers (`approval=always`) | `tests/unit/test_shell_tool.py`, `test_web_tools.py`, `test_edit_grep.py`, `test_wave1.py`, `test_wave3.py` |
| Acceptance | nine criteria kinds incl. `tool_used`; no criteria ⇒ `unverified`; missing/unreadable/out-of-workspace files fail closed | `tests/unit/test_acceptance_filestate.py`, learning-loop tests |
| Automatic learning contract | verified-run + evidence + specific-scope + low-risk admission as trial memory; unverified/failed-rule/high-risk/broad-scope auto-rejection with reason codes; vague scope narrowed; weak candidate cannot override stronger memory; audit log with actor `contract` | `tests/unit/test_contract.py` |
| Trial lifecycle | injection cap + TTL; auto-promotion to active/E2 on repeated verified success; auto-rollback on regressions; exhausted/expired trials auto-retire; unverified outcomes neither punish nor promote | `tests/unit/test_contract.py` |
| Evidence validation | non-existent refs rejected with the ref named; `call <id>` refs accepted; single run capped at E1 | `test_forged_evidence_never_reaches_memory`, `test_real_model_style_call_refs_are_accepted` |
| Skill candidates | need ≥ 1 step with registered tools; shell/MCP steps auto-rejected by the contract; `skills sync` exports skill memories as files | `test_skill_with_steps_passes_and_skill_without_steps_fails`, `test_contract_rejects_skill_with_shell_step` |
| Novelty / conflict | duplicate ⇒ `merged_support` (and may auto-promote); conflicts detected for Chinese and English titles | `test_reproposed_rule_counts_as_support_not_a_new_memory`, `test_conflict_detection_works_for_chinese_titles` |
| Manual governance overrides | reject blocks approval; retire; revoke ⇒ `rolled_back`; rollback; promote needs support / experiment | `test_governance_lifecycle_reject_revoke_retire_rollback`, `test_evidence_grade_rises_only_with_evidence` |
| Advanced learning alignment | hybrid retrieval (BM25 + embedding signal — local hash by default, optional local `semantic`, optional SiliconFlow remote `siliconflow`/`BAAI/bge-m3` with hash fallback — + recency + credit utility), consolidation relations, credit assignment, skill library from trajectories, poisoning/privacy rejection, namespace isolation, tiered compression, longitudinal metrics, Python SDK, `health` metrics | `tests/unit/test_advanced_learning.py` |
| Maturity hardening | bilingual core CLI/UI (`--lang zh|en`), resident core-memory block, automatic curriculum from failure patterns, DB busy-timeout/indexes/future-schema guard, backup WAL checkpoint + post-restore integrity, export redaction (tokens/PII/nested JSON), API workspace confinement + security headers, SDK validation/context manager, runnable examples, retrieval perf benchmark script | `tests/unit/test_maturity.py` |
| Selective retrieval | relevance threshold (task type, mentioned/implied tools, keywords, text overlap, bilingual concepts) + IDF topical-specificity fusion + relevance-dominant ranking (M2 crowding fix) + top-k + character budget; unrelated same-task-type memories skipped with `low_relevance`; all skip reasons logged. Hy4-flash retest interrupted under provider throttling (partial, no verdict); Ark retest after M2 + authority grading completed 2026-12-19 (Experiment 7: retrieval miss 0, avg ≈2.4 injected/run, 0/60 → 56/60) | `test_selective_retrieval_*`, `test_relevance_scoring_is_explainable`, `test_scope_rules`, `tests/unit/test_m2_retrieval_longitudinal.py` |
| Memory typing + error learning (M3) | fact/convention/procedure/error_lesson/preference with per-type admission (error lessons from failed runs, preferences on user confirmation), decay half-life, trial cap/TTL/promotion threshold and injection priority; legacy types mapped, no migration; error lessons weak-injected (summary cap, labelled) and promoted/cleared on verified success; `health` reports `memories_by_type` | `tests/unit/test_m3_typing_error_learning.py` |
| Memory authority grading | injected convention/preference/procedure memories must be applied in scope (override model defaults); fact/weak error-lesson reference only; memory never overrides user instruction/system rules/tool permissions | `tests/unit/test_memory_authority_prompt.py` |
| Merge abstraction + active forgetting (M4) | deterministic clustering → general-rule candidate with supports/conflicts/supersedes relations via contract (`abstract [--supersede]`, SDK `abstract()`); explicit invalidation (`forget`/`forget --stale`, SDK/API) stops injection, audited with reason codes, restorable to previous status, never deleted | `tests/unit/test_m4_abstraction_forgetting.py` |
| Curriculum / self-tuning / distillation (M5) | failure-distribution-weighted practice tasks; bounded small-step contract self-tuning with audit + rollback (`tune [--apply|--rollback]`, SDK `tune()`); verified-trajectory skill distillation with tool credit + per-memory credit report (SDK `distill()`/`credit_report()`) | `tests/unit/test_m5_curriculum_tuning_distill.py` |
| Learning dashboard (M6) | `dashboard [--html]` CLI, `/api/dashboard`, web UI tab, SDK `dashboard()`: learned recently / effective memories / avoided repeat failures / failure distribution / credit / token trend; process metrics only | `tests/unit/test_m6_dashboard.py` |
| Longitudinal learning curve | `longitudinal` command + SDK `longitudinal_curve`: baseline/candidate/retention rounds, sample efficiency, forgetting rate, negative-transfer rate; missing rounds reported not-measurable. First real curve run 2026-12-19 (Ark `deepseek-v4-flash`, L1: baseline 0/12 → candidate 10/12, 12/12, 12/12 → retention 12/12 after distractors; short-gap probe, forgetting 0, negative transfer 0 — `docs/benchmark-results.md`) | `tests/unit/test_m2_retrieval_longitudinal.py` |
| Paired benchmark | honest verdicts for no-injection, small-sample, effective, regressing and ceiling cases; seeded hard task set (`benchmarks/benchmark_tasks_hard.json`); convention-transfer task set (`benchmarks/benchmark_tasks_convention_seed.json` + `benchmark_tasks_convention_transfer.json`, preregistered protocol in `docs/convention-transfer-benchmark.md`; preliminarily effective on two models — AMD `Hy4-flash` 0/60 → 24/60 and Volcengine Ark `deepseek-v4-flash` 0/60 → 53/60, Experiments 4 and 6; retest after M2 retrieval + memory authority grading 0/60 → 56/60, Experiment 7 — the +3 vs Experiment 6 partly reflects the complete seed, no significance claim); harder 24-task compose/distractor/conflict variant (`benchmark_tasks_convention_hard_seed.json` 16 seeds + `benchmark_tasks_convention_hard_transfer.json`, offline-validated gold 24/24 / defaults 0/24, **not yet run on a real model**); paired phase freezes memory state (no sweep/counting/lifecycle mid-experiment); regressing verdict auto-rolls-back/retires participating memories, preliminarily-effective verdict auto-promotes trials to E3 | `test_effect_report_refuses_to_claim_learning_without_evidence`, `test_benchmark_runner_seeds_and_disposes_on_regression`, `test_hard_benchmark_dataset_is_valid_and_seeded`, `tests/unit/test_convention_transfer_benchmark.py` |
| Thinking-mode option | provider config `thinking: auto|disabled|enabled` + `setup --thinking …`; `disabled`/`enabled` send `thinking:{type:…}` on chat and SSE requests even with a legacy `param_whitelist`, `auto` sends nothing; capability incompatible/supported lists still respected. From a real reasoning-model timeout generating a large file (thinking off: 33 s success) | `test_thinking_disabled_is_sent_even_with_legacy_whitelist`, `test_thinking_value_is_validated` |
| Benchmark execution policy | transient provider errors retried in a fresh workspace; quota / auth errors abort and keep partial results as invalid; `valid` flag in the report; invalid experiments trigger no contract disposition | `tests/unit/test_benchmark_runner.py` |
| Crash recovery | dead owner ⇒ `interrupted`, in-flight calls `uncertain`, nothing replayed; live owner untouched | `test_crash_recovery_marks_interrupted_and_never_replays` |
| Backup / restore / export / replay | restore returns to the backup state; exports contain no key | `test_backup_restore_replay_and_export_without_keys` |
| Key hygiene | key only in `keys.env`; stripped from config; absent from output, JSON, exports | `test_config_save_never_writes_key_and_redacts`, CLI leak scans |
| Quickstart onboarding | `quickstart [--write DIR] [--force] [--json]` prints the 5-minute path to the first `verified_success` task and writes a starter task pack (acceptance file ready, no overwrite without `--force`); setup wizard shows each preset's thinking-mode note and points at quickstart | `tests/unit/test_quickstart_mcp_conventions.py` |
| MCP server | `mcp-server [--data-dir DIR] [--namespace NAME]` stdio JSON-RPC server exposing `memory_search` / `learning_health` / `learning_decisions` / `learn_candidate`; learning still passes the automatic contract (unverified candidates rejected), no bypass write path | `tests/unit/test_quickstart_mcp_conventions.py` |
| ChatGPT-style UI + plain check + logs | `serve [--no-open]` auto-opens browser, free-port fallback; chat layout (sidebar history/learned/progress/logs/settings, composer, draft kept, dark/light, responsive); check_text plain-language check to deterministic acceptance (undecidable reported, never faked); task-type picker removed, backend infers; structured redacted logs + GET /api/logs[/export] + doctor log summary; corrupted config backed up + defaults; duplicate-submit protection | `tests/unit/test_serve_ui_settings.py`, `test_ui_robustness_logs.py` |
| Chat kernel + learning fusion (0.14.0) | Persistent multi-turn sessions (SQLite, rename/delete, context compression), SSE live stages (plain-language phase + elapsed + steps done/estimate + waiting-for, 1s heartbeat, reply shown before reflection)/confirm-card/stop (segmented cancel during model/tool waits), file tools with version backup + find_files, shell approval-always via confirm card, per-turn memory injection with plain-language list, failure-to-exam in chat, API responses hide internal codes, provider errors plain Chinese | `tests/unit/test_kernel_sessions.py` |
| File preview + no-server hang (0.14.1) | Chat replies link written/edited files to `GET /preview/{path}` (workspace-sandboxed, CSP sandbox, correct content-type); `shell.run` blocks long-running server commands with preview-link guidance, timeout kills the process group; reflector titles in user's language, UI hides English leftovers | `tests/unit/test_html_preview_fix.py` |
| Team convention library | `conventions export [--out FILE]` (redacted, convention memories only) and `conventions import --file FILE [--confirm]` (dry-run by default; confirmed import is a user-confirmed contract submission landing as E1 trial, evidence grade not inherited, high-risk/poison still rejected); SDK `export_conventions` / `import_conventions` | `tests/unit/test_quickstart_mcp_conventions.py` |
| CLI first-run flow | real executable: `setup → doctor → run → proposals → memory → run` against a local mock model server; contract decision and trial memory visible without any approval step | `test_first_time_user_flow` |
| HTTP API + UI | UI served, foreign host 400, cross-site write 403, form post 415; proposals show contract decisions/reason codes | `test_api_serves_ui_and_runs_with_guardrails`, `test_cli_serve_starts_a_real_server` |
| Docs consistency | commands/flags/links valid, version sync, no hard-coded test counts, no duplicate headings, no stale positioning | `python scripts/check_docs.py` in CI |
| Test hermeticity | suite needs no network/API key; DNS is mocked and proxy env cleared in tests | `tests/conftest.py`, `tests/unit/test_web_tools.py` |

Verified by hand against real free-tier providers on 2026-12-12 (Windows 11,
Python 3.13) for the pre-contract flow. The contract flow has since run
against real providers in the benchmark experiments above; the only measured
learning effect claimed is convention transfer, preliminarily effective on
two models (see the learning report card).

## Release / provenance

`.github/workflows/publish.yml` currently publishes to PyPI with a
long-lived API token secret. The regularised path is **Trusted Publishing
(OIDC) with PEP 740 attestations** and no stored token; it is not live yet
because the automation's GitHub App cannot edit workflow files. The owner
steps to switch — manually replacing `publish.yml` in the GitHub web UI,
adding the PyPI trusted publisher (owner `iamsamyiok`, repo
`learning-harness`, workflow `publish.yml`, environment `pypi`), then
revoking the old PyPI tokens and deleting the token secret — are written
out in [`release-checklist.md`](release-checklist.md). The Windows
standalone build workflow is unchanged; the executable remains unsigned.

## In the repository but not wired into the CLI or UI (experimental)

| Module | What it is | Status |
|---|---|---|
| `memory/vector.py` | `VectorRetriever` interface with full-text fallback | ◐ embedding signals wired into retrieval: hash by default; optional local semantic (`memory_embedding: semantic`, fastembed extra) and SiliconFlow remote (`memory_embedding: siliconflow`, default `BAAI/bge-m3` at `https://api.siliconflow.cn/v1/embeddings`, key only from `SILICONFLOW_API_KEY` env, model/base_url/timeout configurable), both falling back to hash on failure |
| `l5_strategy/shadow.py` | `ShadowStrategy`: logs what a candidate strategy would decide, never acts | ○ library only |
| `l7_env/snapshot.py` | `WorkspaceSnapshot` | ○ library only |
| `evaluation/regression.py` | `RegressionDetector` | ○ library only; contract lifecycle handles regression disposition in the main path |
| `providers/sse.py` | streaming client | ✓ tested, not exposed as a command |
| `learning/skills.py` `BatchInduction` | failure-signature induction across runs | ✓ tested, not exposed as a command |

## Not implemented

| Item | Note |
|---|---|
| OS keychain for keys | keys are in `keys.env` (0600 where supported) or environment variables |
| Full multi-page workbench UI | a single-page dashboard exists |
| Full English localisation | core CLI/UI bilingual (`--lang zh|en`); long-form docs/tutorials not fully localised |
| Graphical desktop application | the CLI ships as a Windows standalone executable; the UI is the local web page |
| Neural semantic retrieval | hash signal by default; optional local semantic model via `learning-harness[semantic]`, or SiliconFlow remote embedding (`memory_embedding: siliconflow`, `BAAI/bge-m3`, env-only key, hash fallback) — no retrieval-quality gain measured yet for either |
| A general-task learning effect | convention transfer is preliminarily effective on two models (0/60 → 24/60 Hy4-flash; 0/60 → 53/60 deepseek-v4-flash); nothing yet shows improvement on general tasks the model can already attempt unaided, and the harder 24-task variant plus the longitudinal retention curve have not been run — see [`learning-report-card.md`](learning-report-card.md) |
| Signed Windows executable | unsigned; SmartScreen warning expected |

- Understanding layer (`learning/understanding.py`, `understand` command, SDK `understand()`): causal rule/reason/boundary, self-exam loop, concept restructuring, three-group prediction verdict, uncertainty exploration; Ark experiment no-memory 8/16, rule-only 8/16, causal-model 14/16 (small sample, preliminary).
- Mid/far transfer (`learning/transfer.py`, `transfer` command, SDK `transfer()`): analogy retrieval + concept-graph bonus in ranking v7, cross-field validation, cross-domain exam variants, counterfactual practice, meta-learning schema; Ark experiment mid 0/8→8/8, far 0/8→7/8, counterfactual 2/4→4/4 (small sample, preliminary).
- Failure-to-exam (`exam from-run/list/gate`): immutable Run Bundle + exam bank + improvement gate, implemented and unit-tested locally.

- 成熟化加固 (0.12.0): 概念同义扩展+哈希嵌入概念特征、硅基流动重试/缓存/`embedding_status`、doctor 报告检索方式、Windows 安装指南 `docs/windows.md`。硅基流动真 API 仍未验证(无有效 key, 此前 401), mock 测试+哈希回退。
- 通用学习 `learning/general.py` + `general` 命令/SDK `general()`: 五类学习域统一记忆类型与检索(ranking v8 同域加成)、共同原则跨类型迁移任务、间隔重复长期保留(成功延展半衰期上限4倍)。Ark 多类型对照五类全胜出(见 CHANGELOG 0.11.0), 小样本初步, 不证明通用推理/长期保留。

| Temporal graph + skill evolution (0.16.0, absorption A+B) | `valid_from`/`valid_until` validity windows (contract-rejected if invalid/past, retrieval filters not-yet-valid/expired incl. core, old-DB migration backfills `valid_from`), conflict supersede closes validity with bidirectional links + timeline (CLI `memory --timeline`, API, SDK, UI); skill version/parent, redacted demonstration/lesson records layered general/task_specific, weak-skill repair candidates kept only after held-out deterministic validation + contract, Ebbinghaus strength grows only on verified passes | tests/unit/test_temporal_skill_evolution.py |
| Meta strategy (0.16.0, ALMA-inspired) | Governed meta-learning of memory design: failure attribution (not-injected / injected-not-followed / partial) -> bounded parameter candidate -> paired retrieval evaluation -> adopt only on win, regression keeps/rolls back, design archive with sampling + evolution view; structural suggestions recorded only, no model code executed. CLI `meta status|propose|run|archive|rollback`, API `GET /api/meta`, `POST /api/meta/optimize`, UI 优化学习方式 button, SDK `meta_status/meta_optimize` | tests/unit/test_meta_strategy.py |
| Context evolution (0.16.0, absorption C) | ACE-inspired prompt guidance evolution: immutable protocol/safety core, bounded guidance section, safety scan (poison/high-risk/protocol impersonation), versioned archive with hash + reason codes, paired same-task deterministic-acceptance evaluation adopts only on strict win with zero per-task regression, no evaluation = no change, regression re-check auto-rollback. CLI `prompt status|propose|run|archive|rollback|recheck`, API `GET /api/prompt`, `POST /api/prompt/optimize|rollback`, SDK `prompt_status/prompt_optimize/prompt_rollback`, UI prompt section | tests/unit/test_context_evolution.py |
| Experience graph (0.16.0, absorption D) | EXG/ExpeL-inspired graph in SQLite: task/experience/skill nodes, supports/conflicts/supersedes/caused_by/applies_to edges synced from runs/evaluations/injection logs/proposal sources/supersede links/skill records (redacted, namespace-isolated, idempotent); cross-task extraction (≥2 tasks + ≥2 verified, no conflicts; model candidates must cite real members) admitted via contract as trial, insufficient stays preview; 1/2-hop expansion injection under untrusted boundary (expired/conflict excluded, trial usage counted, freeze skips). CLI `graph show|extract|search`, API `GET /api/graph[/search]`, `POST /api/graph/extract`, SDK `graph_report/graph_search/graph_extract`, UI graph section | tests/unit/test_experience_graph.py |
| Archive evolution (0.17.0, absorption E) | DGM/ALMA-style unified archive: genome = bounded strategy params + prompt guidance only; fitness-weighted parent sampling, params/guidance/combined mutation variants (rules first, model suggestion clamped + safety-scanned, code suggestions recorded as note, never executed/stored), paired evaluation required on every changed dimension (unevaluated dimension cannot ride along), lineage/generation/fitness archive, rollback. CLI `evolve status|propose|run|archive|lineage|rollback`, API `GET /api/evolve`, `POST /api/evolve/run|rollback`, SDK `evolve_status/evolve_run/evolve_rollback`, UI 自我进化 section | tests/unit/test_archive_evolution.py |
| Memory reinforcement (0.17.0, absorption F) | Embedding status configured vs effective + plain fallback/install hint (API `GET /api/embedding`, SDK `embedding_status`, doctor/settings); idle dreaming consolidation (serve loop interval+idle check, config `dreaming_*`, settings toggle; manual CLI `dream status|run`, API `GET /api/dream`, `POST /api/dream/run`, SDK `dream/dream_status`) with graph-extract + abstraction candidates contract-admitted only at verified-evidence thresholds, preview-only otherwise, low-utility report-only, no repeat submission; document import (CLI `import-doc`, API `POST /api/documents/import`, SDK `import_document[_file]`, UI picker): md/txt heading/paragraph split, redaction, poisoned chunks skipped, E1 trial via contract, document nodes + `derived_from` edges | tests/unit/test_memory_reinforcement.py |
| Research mechanisms (0.18.0) | ACE playbook delta merge + collapse guard + role split, GEPA Pareto frontier + credit + crossover, A-MEM atomic notes + auto-link + neighbor-evolution candidates (contract only), Hindsight four networks + belief evidence update, AWM workflow slot induction + streaming merge; SDK `research_mechanisms` preview | tests/unit/test_research_mechanisms.py |
| Continual reinforcement (Unreleased) | MemRL two-phase utility retrieval + TD update, ARROW dual-buffer replay, PSN maturity gating + fault localization, Continual stream score (memorization/generalization/retention), world-model-lite prediction; SDK `continual_report` | tests/unit/test_continual.py |
| Interaction fixes (0.15.2) | Check-state distinction + auto code_example_ran check, unverified runs skip reflection, per-stage timing log, plain unverified wording, discarded candidates hidden in chat, vague-proposal quality gate | tests/unit/test_interaction_fixes.py |
| Version update UI (0.15.1) | Sidebar/settings version, PyPI check (auto/manual, silent offline), one-click fixed-command update with pre-update backup | tests/unit/test_update_check.py |
| Gap round (0.15.0) | Real tasks 8/10 Ark; synonym recall@5 1.0 hand set; preference learning; web.open_page; scheduler; progress; onboarding | tests/unit/test_scheduler.py, test_web_tools.py, test_preference_learning.py, test_onboarding.py, test_windows_simulation.py |

- Chinese news search relevance (Unreleased): news/latest/today Chinese queries parallel-run original + auto English dated supplement + Google News RSS (zh/en) within the same 15s budget, merged/de-duplicated/re-ranked (homepage/dictionary/nav demoted, dated news items promoted); non-news queries untouched | tests/unit/test_web_news_relevance.py
- Web reliability (0.18.5): 15s total budget per search/open split across channels (keyed Tavily/Exa/Brave/Jina → Bing → Exa keyless MCP → DuckDuckGo; Jina Reader fallback with optional key), executor caps web.* at 20s, RSS/Atom parsing, per-run web circuit breaker (4 searches/5 opens/75s), 10-min search cache, settings-page web keys (keys.env only) + channel status in settings/doctor, polling/English tool log noise removed | tests/unit/test_web_reliability.py
- UI startup resilience (0.18.4): fixed front-end SyntaxError that froze the UI on 加载中/正在启动; local-first clock, independent watchdog script, short-timeout init requests, activity-poll in-flight guard, auto-retry with composer usable | tests/unit/test_ui_startup_resilience.py
- No-key web access + real time + folded process (0.18.3): `web.search` Bing→DuckDuckGo zero-key chain (Tavily/Exa key preferred), `web.open_page`/`web.fetch` Jina Reader fallback on 403/429/5xx/JS-shell (Agent Reach-inspired, no code reused); fresh `CURRENT TIME` injected every turn + live UI clock + per-step clock times; chat process folded to one line by default, expandable; generated HTML auto-opens preview | tests/unit/test_web_time_fold.py
- Full-width file preview (0.18.2): in-page preview panel for generated HTML/Markdown/images, 全宽 toggle fills the window, choice persisted in local config `preview_full_width` across restarts (OpenCode-inspired, no code reused).
- Full-process perceptibility (0.18.1): unified activity center (`core/activity.py`), `GET /api/activity` + SSE stream, top status bar, expandable timeline, background states, learning-decision lines.
- Usefulness-ranked private index (0.18.2): `last_used_at` recorded on injection/outcome, decay ages from later of creation/last use, retrieval utility blends usefulness (success/frequency/recent use), SDK `memory_index(capacity)` ranks topics by usefulness with keep/archive-candidate reason codes, never deletes (Qwen Code-inspired, no code reused) | tests/unit/test_usefulness_index.py
