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
| Budgets | turn limit stops an endless loop; refused calls still consume the proposal budget | `test_turn_budget_stops_an_endless_loop` |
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
| Advanced learning alignment | hybrid retrieval (BM25 + local hash-embedding signal + recency + credit utility), consolidation relations, credit assignment, skill library from trajectories, poisoning/privacy rejection, namespace isolation, tiered compression, longitudinal metrics, Python SDK, `health` metrics | `tests/unit/test_advanced_learning.py` |
| Maturity hardening | bilingual core CLI/UI (`--lang zh|en`), resident core-memory block, automatic curriculum from failure patterns, DB busy-timeout/indexes/future-schema guard, backup WAL checkpoint + post-restore integrity, export redaction (tokens/PII/nested JSON), API workspace confinement + security headers, SDK validation/context manager, runnable examples, retrieval perf benchmark script | `tests/unit/test_maturity.py` |
| Selective retrieval | relevance threshold (task type, mentioned/implied tools, keywords, text overlap, bilingual concepts) + IDF topical-specificity fusion + relevance-dominant ranking (M2 crowding fix) + top-k + character budget; unrelated same-task-type memories skipped with `low_relevance`; all skip reasons logged. Real-model retest interrupted under provider throttling (partial, no verdict — learning report card) | `test_selective_retrieval_*`, `test_relevance_scoring_is_explainable`, `test_scope_rules`, `tests/unit/test_m2_retrieval_longitudinal.py` |
| Memory typing + error learning (M3) | fact/convention/procedure/error_lesson/preference with per-type admission (error lessons from failed runs, preferences on user confirmation), decay half-life, trial cap/TTL/promotion threshold and injection priority; legacy types mapped, no migration; error lessons weak-injected (summary cap, labelled) and promoted/cleared on verified success; `health` reports `memories_by_type` | `tests/unit/test_m3_typing_error_learning.py` |
| Memory authority grading | injected convention/preference/procedure memories must be applied in scope (override model defaults); fact/weak error-lesson reference only; memory never overrides user instruction/system rules/tool permissions | `tests/unit/test_memory_authority_prompt.py` |
| Merge abstraction + active forgetting (M4) | deterministic clustering → general-rule candidate with supports/conflicts/supersedes relations via contract (`abstract [--supersede]`, SDK `abstract()`); explicit invalidation (`forget`/`forget --stale`, SDK/API) stops injection, audited with reason codes, restorable to previous status, never deleted | `tests/unit/test_m4_abstraction_forgetting.py` |
| Curriculum / self-tuning / distillation (M5) | failure-distribution-weighted practice tasks; bounded small-step contract self-tuning with audit + rollback (`tune [--apply|--rollback]`, SDK `tune()`); verified-trajectory skill distillation with tool credit + per-memory credit report (SDK `distill()`/`credit_report()`) | `tests/unit/test_m5_curriculum_tuning_distill.py` |
| Learning dashboard (M6) | `dashboard [--html]` CLI, `/api/dashboard`, web UI tab, SDK `dashboard()`: learned recently / effective memories / avoided repeat failures / failure distribution / credit / token trend; process metrics only | `tests/unit/test_m6_dashboard.py` |
| Longitudinal learning curve | `longitudinal` command + SDK `longitudinal_curve`: baseline/candidate/retention rounds, sample efficiency, forgetting rate, negative-transfer rate; missing rounds reported not-measurable. First real curve not yet run | `tests/unit/test_m2_retrieval_longitudinal.py` |
| Paired benchmark | honest verdicts for no-injection, small-sample, effective, regressing and ceiling cases; seeded hard task set (`benchmarks/benchmark_tasks_hard.json`); convention-transfer task set (`benchmarks/benchmark_tasks_convention_seed.json` + `benchmark_tasks_convention_transfer.json`, preregistered protocol in `docs/convention-transfer-benchmark.md`; run 2026-12-18 on AMD `Hy4-flash`: baseline 0/60, candidate 24/60, verdict preliminarily effective for convention transfer on one model, second model still required — `docs/benchmark-results.md` Experiment 4); paired phase freezes memory state (no sweep/counting/lifecycle mid-experiment); regressing verdict auto-rolls-back/retires participating memories, preliminarily-effective verdict auto-promotes trials to E3 | `test_effect_report_refuses_to_claim_learning_without_evidence`, `test_benchmark_runner_seeds_and_disposes_on_regression`, `test_hard_benchmark_dataset_is_valid_and_seeded`, `tests/unit/test_convention_transfer_benchmark.py` |
| Thinking-mode option | provider config `thinking: auto|disabled|enabled` + `setup --thinking …`; `disabled`/`enabled` send `thinking:{type:…}` on chat and SSE requests even with a legacy `param_whitelist`, `auto` sends nothing; capability incompatible/supported lists still respected. From a real reasoning-model timeout generating a large file (thinking off: 33 s success) | `test_thinking_disabled_is_sent_even_with_legacy_whitelist`, `test_thinking_value_is_validated` |
| Benchmark execution policy | transient provider errors retried in a fresh workspace; quota / auth errors abort and keep partial results as invalid; `valid` flag in the report; invalid experiments trigger no contract disposition | `tests/unit/test_benchmark_runner.py` |
| Crash recovery | dead owner ⇒ `interrupted`, in-flight calls `uncertain`, nothing replayed; live owner untouched | `test_crash_recovery_marks_interrupted_and_never_replays` |
| Backup / restore / export / replay | restore returns to the backup state; exports contain no key | `test_backup_restore_replay_and_export_without_keys` |
| Key hygiene | key only in `keys.env`; stripped from config; absent from output, JSON, exports | `test_config_save_never_writes_key_and_redacts`, CLI leak scans |
| CLI first-run flow | real executable: `setup → doctor → run → proposals → memory → run` against a local mock model server; contract decision and trial memory visible without any approval step | `test_first_time_user_flow` |
| HTTP API + UI | UI served, foreign host 400, cross-site write 403, form post 415; proposals show contract decisions/reason codes | `test_api_serves_ui_and_runs_with_guardrails`, `test_cli_serve_starts_a_real_server` |
| Docs consistency | commands/flags/links valid, version sync, no hard-coded test counts, no duplicate headings, no stale positioning | `python scripts/check_docs.py` in CI |
| Test hermeticity | suite needs no network/API key; DNS is mocked and proxy env cleared in tests | `tests/conftest.py`, `tests/unit/test_web_tools.py` |

Verified by hand against real free-tier providers on 2026-12-12 (Windows 11,
Python 3.13) for the pre-contract flow. The v0.6 contract flow is verified by
the automated suite (mock model); it has not yet been run against a real
provider, and no measured learning effect is claimed.

## Release / provenance

`.github/workflows/publish.yml` publishes to PyPI via **Trusted Publishing
(OIDC) with PEP 740 attestations** and no long-lived token. This is
configuration only: it takes effect after the repository owner adds the
GitHub trusted publisher (owner `iamsamyiok`, repo `learning-harness`,
workflow `publish.yml`, environment `pypi`) in the PyPI project settings.
Until then, a release upload will fail closed rather than fall back to a
token. The Windows standalone build workflow is unchanged; the executable
remains unsigned.

## In the repository but not wired into the CLI or UI (experimental)

| Module | What it is | Status |
|---|---|---|
| `memory/vector.py` | `VectorRetriever` interface with full-text fallback | ◐ optional local semantic embedding (`memory_embedding: semantic`, fastembed extra, hash fallback); hash signal wired into retrieval by default |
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
| MCP server | HTTP API + `llms.txt` are the agent-facing surfaces; MCP *client* is implemented |
| Neural semantic retrieval | hash signal by default; optional local semantic model via `learning-harness[semantic]` |
| A measured learning effect | two published experiments hit the ceiling (30/30 vs 30/30 on the easy set; 58/60 vs 60/60 on the hard seeded set with AMD Hy4-flash, 2026-12-17); a convention-transfer task set designed for exactly that now ships with a preregistered protocol but has not been run yet — see [`convention-transfer-benchmark.md`](convention-transfer-benchmark.md) and [`benchmark-results.md`](benchmark-results.md) |
| Signed Windows executable | unsigned; SmartScreen warning expected |
