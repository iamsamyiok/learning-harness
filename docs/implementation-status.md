# Implementation status

`autonomy` defaults to `review`. Setting it to `auto` in config.json automatically approves approval-required tools (including shell), but not denied actions. Valid novel proposals are approved by actor `auto`; their memories become active and detected conflicts become `superseded`.

What works, how it is verified, and what is not there yet. This page is the source of truth for claims made in the README; update it when code changes.

Legend: **✓ tested** — covered by an automated test that fails if the behaviour breaks · **○ untested** — code exists but no test exercises it · **✗ missing**.

## Shipped and tested

| Area | Behaviour | Verified by |
|---|---|---|
| Execution loop | one JSON action per turn, tool then final, observations as `<untrusted_data>` | `test_loop_runs_tools_then_final` |
| Budgets | turn limit stops an endless loop; refused calls still consume the proposal budget | `test_turn_budget_stops_an_endless_loop` |
| Parse handling | one correction request, then fail with `ACTION_PARSE_ERROR` | `test_bad_output_is_corrected_once_then_fails_closed` |
| Ask user | `waiting_user` pause, resume with the answer, nothing executed while waiting | `test_ask_user_pauses_and_resume_continues`, CLI `test_cli_ask_user_pauses_then_resume_finishes` |
| Approval gate | overwrite requires approval; refusal leaves the file untouched; `all` / `yolo` modes | `test_overwrite_needs_approval_and_refusal_keeps_file`, `test_policy_modes` |
| Path scope | `..`, same-prefix sibling, symlink escape rejected | `test_path_traversal_and_sibling_prefix_rejected`, `test_symlink_escape_rejected` |
| Overwrite protection | explicit `overwrite=true`, atomic write, no temp-file residue | `test_write_requires_explicit_overwrite_and_is_atomic` |
| Expression safety | AST whitelist; imports, dunder access, comprehensions rejected | `test_safe_eval_accepts`, `test_safe_eval_rejects` |
| Executor | validates arguments before running; unknown tool blocked; side-effect timeout ⇒ `uncertain` | `test_executor_*` |
| Acceptance | eight criteria kinds; no criteria ⇒ `unverified`; evaluator error ⇒ failed check | `test_loop_*`, `test_single_step_success_is_not_reflected`, CLI flow |
| Learning loop | run → reflect → `pending_review` → approve → inject into matching task → rollback stops injection | `test_learning_loop_end_to_end`, real-CLI `test_first_time_user_flow` |
| Evidence validation | non-existent refs rejected with the ref named; `call <id>` refs accepted; single run capped at E1 | `test_forged_evidence_never_reaches_memory`, `test_real_model_style_call_refs_are_accepted`, `test_evidence_checks_name_the_missing_refs` |
| Skill candidates | need ≥ 1 step with registered tools; `steps` survives schema parsing | `test_skill_with_steps_passes_and_skill_without_steps_fails`, `test_reflection_schema_keeps_skill_steps` |
| Novelty / conflict | duplicate ⇒ `merged_support`; conflicts detected for Chinese and English titles | `test_reproposed_rule_counts_as_support_not_a_new_memory`, `test_conflict_detection_works_for_chinese_titles` |
| Governance | reject blocks approval; retire; revoke ⇒ `rolled_back`; rollback; promote needs support / experiment | `test_governance_lifecycle_reject_revoke_retire_rollback`, `test_evidence_grade_rises_only_with_evidence` |
| Scope | task-type matching; keyword fallback; out-of-scope memory not injected and the reason reported | `test_scope_rules`, CLI flow step 7 |
| Ranking | separate dimensions; utility smoothing; regression penalty | `test_expiry_and_ranking_dimensions` |
| Value gate | trivial one-step successes are not reflected; no reflection when the model never answered | `test_should_reflect_value_gate`, `test_single_step_success_is_not_reflected` |
| Paired benchmark | honest verdicts for no-injection, small-sample, effective, regressing and ceiling cases | `test_effect_report_refuses_to_claim_learning_without_evidence`, CLI benchmark test |
| Crash recovery | dead owner ⇒ `interrupted`, in-flight calls `uncertain`, nothing replayed; live owner untouched | `test_crash_recovery_marks_interrupted_and_never_replays` |
| Backup / restore / export / replay | restore returns to the backup state; exports contain no key | `test_backup_restore_replay_and_export_without_keys` |
| Provider adapter | capability filtering, vendor usage variants, `"unknown"` instead of estimates | `test_capabilities_filter_request_params`, `test_cached_tokens_read_from_vendor_variants` |
| Error classification | quota vs. rate limit; server message shown; key scrubbed | `test_free_tier_429_distinguishes_quota_from_rate_limit`, `test_server_message_is_shown_but_never_the_key` |
| Key hygiene | key only in `keys.env`; stripped from config; absent from output, JSON, exports | `test_config_save_never_writes_key_and_redacts`, `test_key_resolved_from_env_at_runtime`, CLI leak scans |
| CLI first-run flow | real executable: `setup → doctor → run → proposals → approve → memory → run` against a local mock model server | `test_first_time_user_flow` |
| CLI failure modes | missing key explained without a traceback; quota hint; non-zero exit on failure | `test_missing_key_is_explained_not_crashed`, `test_cli_quota_exhausted_tells_a_beginner_what_to_do` |
| HTTP API | UI served, foreign host 400, cross-site write 403, form post 415, run / events / feedback / metrics | `test_api_serves_ui_and_runs_with_guardrails` |
| Real `serve` process | a real server process starts and serves the UI, `/api/docs` and redacted settings | `test_cli_serve_starts_a_real_server` |
| Benchmark execution policy | transient provider errors retried in a fresh workspace; quota / auth errors abort and keep partial results as invalid; `valid` flag written into the report | `tests/unit/test_benchmark_runner.py` (7 tests) |
| Windows standalone build | the packaged single-file executable passes the CLI integration suite and reaches the real provider over HTTPS | CLI integration tests run with `LEARNING_HARNESS_EXE` (6 passed, 2026-12-12) |

Verified by hand against real free-tier providers on 2026-12-12 (Windows 11, Python 3.13): OpenRouter — `setup`, `doctor` with real chat probe, a verified task run, and a full learning cycle (candidate → approve → 1 memory injected on the next task); ModelScope — `setup` / `doctor` reachable, and quota exhaustion correctly reported as `MODEL_QUOTA_EXHAUSTED`. The Windows standalone executable built with `packaging/build_exe.py` passed the same CLI flow against the mock server and a real `doctor` against OpenRouter over HTTPS.

## In the repository but not wired into the CLI or UI (experimental)

| Module | What it is | Status |
|---|---|---|
| `memory/vector.py` | `VectorRetriever` interface with full-text fallback | ○ no embedding provider bundled; not used by `Harness` |
| `l5_strategy/shadow.py` | `ShadowStrategy`: logs what a candidate strategy would decide, never acts | ○ library only |
| `l7_env/snapshot.py` | `WorkspaceSnapshot` | ○ library only |
| `evaluation/regression.py` | `RegressionDetector` | ○ library only; the retriever's regression counter is maintained but no detector feeds it |
| `providers/sse.py` | streaming client | ✓ tested, not exposed |
| `learning/skills.py` `BatchInduction` | failure-signature induction across runs | ✓ tested, not exposed as a command |

## Not implemented

| Item | Note |
|---|---|
| `shell.run`(v0.2) | approval=always 闸 + 子进程环境脱敏 + cwd 钉工作区 + 超时终止 + 危险模式双闸 | `tests/unit/test_shell_tool.py` (11 tests) |
| `web.fetch`(v0.3) | SSRF 硬闸(所有解析 IP 必须公网)+重定向逐跳校验+HTML 正文提取+截断 | `tests/unit/test_web_tools.py` |
| `web.search`(v0.3) | provider 降级链 tavily→exa→duckduckgo(零 key 兜底), key 不进输出 | `tests/unit/test_web_tools.py` |
| `workspace.edit`(v0.3) | old_string 唯一匹配替换(0/多匹配拒绝), 审批语义与覆盖一致 | `tests/unit/test_edit_grep.py` |
| `workspace.grep`(v0.3) | 正则+glob+跳二进制+上限截断, 工作区作用域 | `tests/unit/test_edit_grep.py` |
| Provider failover (A1, v0.4) | 多渠道自动轮转(认证错误立即上抛), cfg.failover 开关 | `tests/unit/test_wave1.py` |
| Hooks (D2, v0.4) | pre_tool 非零退出拦截工具+入时间线; post_tool 审计 | `tests/unit/test_wave1.py` |
| 思考模型适配 (A3, v0.4) | <think> 前缀剥离 + finish_reason=length 自动加倍 max_tokens 重试 | `tests/unit/test_wave1.py` |
| 流式输出 (A2, v0.4) | chat_stream(SSE) → model.delta 事件 → stderr 回显(交互 tty); --no-stream/--json 关闭 | `tests/unit/test_wave2.py` |
| plan 工具 (B2, v0.4) | 写计划/标记 done-failed/note, 状态入事件时间线 | `tests/unit/test_wave3.py` |
| 后台 shell (B3, v0.4) | run_bg/poll, jobs 落工作区 .lh-jobs/, 审批闸同 shell.run | `tests/unit/test_wave3.py` |
| 裁剪保留骨架 (B1, v0.4) | 被裁剪的工具结果保留前 160 字符摘要(不再全丢) | `tests/unit/test_wave3.py` |
| MCP stdio 客户端 (C1, v0.4) | [mcp_servers] 配置→initialize/tools/list→注册(approval=always) | 手动冒烟 |
| 原生 tool_calls 入口 (C3, v0.4) | protocol=native 时工具 Schema 随请求下发, 原生调用转回 JSON 行动协议 | 手动冒烟 |
| 检索工具重叠加分 (E1, v0.4) | scope.tools ∩ goal 提及工具 → +0.3 分 | 行级改动 |
| promote --suggest (E2, v0.4) | 列出 E1 且 verified≥3 的可晋级记忆 | CLI 冒烟 |
| skills sync (E3, v0.4) | 已批准 skill 记忆导出为技能文件(闭环) | CLI 冒烟 |
| 回归接线 (E4, v0.4) | 注入记忆后任务失败 → regression_count+1(检索降权) | 行级改动 |
| OS keychain for keys | keys are in `keys.env` (0600 where supported) or environment variables |
| Full multi-page workbench UI | a single-page dashboard exists |
| English UI text | CLI and web UI are Simplified Chinese; prompts and action protocol are language-neutral |
| Graphical desktop application | the CLI ships as a Windows standalone executable; the UI is the local web page |
| MCP server | HTTP API + `llms.txt` are the agent-facing surfaces |
| Automatic evidence promotion | E2–E4 are raised only by the `promote` command |
| Regression-driven automatic demotion | `regression_count` lowers a memory's rank; demotion is manual (`rollback` / `retire`) |
| A benchmark that can show an effect | the one published experiment hit the ceiling (30/30 with and without memory); a harder task set with stricter acceptance is still to be built — see [`benchmark-results.md`](benchmark-results.md) |
| Selective retrieval | a memory is injected into every run whose task type matches, even when the task does not touch the tools it talks about |
