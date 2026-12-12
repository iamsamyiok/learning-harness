# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [SemVer](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-12

First public release. **Alpha:** the mechanism is complete and tested; a measured learning effect is not yet demonstrated (see [`docs/benchmark-results.md`](docs/benchmark-results.md)).

### Added

- **Controlled execution loop** — one JSON action per turn (`tool_call` / `final` / `ask_user`), validated with Pydantic; budgets for turns, tool calls and wall-clock time; stall detection; one parse correction; context trimming that never touches the system prompt or the goal.
- **Policy engine and approval gate** — `dangerous` / `all` / `yolo` modes; path scope enforced inside the authorized workspace; overwriting existing files requires approval; in non-interactive use an unaskable approval is a refusal.
- **Deterministic acceptance criteria** — eight kinds (`file_exists`, `file_not_exists`, `file_contains`, `file_not_contains`, `output_contains`, `output_not_contains`, `output_regex`, `deterministic_check`); runs without criteria are `unverified`.
- **Trajectory and reflection** — append-only event timeline, trajectory with citable `step_N` / `call <id>` references, reflector with a value gate.
- **Evidence validation** — candidates whose evidence refs are not in the trajectory are rejected with a reason; skills require concrete steps with registered tools; duplicates of active memory are recorded as support instead of new entries; single-run evidence is capped at E1.
- **Review workflow** — `proposals`, `approve`, `reject`, `revoke`, `rollback`, `retire`, `promote` (E2 needs ≥ 3 independent supporting runs; E3/E4 need an experiment id); approving twice is idempotent.
- **Scoped memory retrieval** — scope matching (`task_types` / `tools` / `preconditions`), expiry, multi-dimension ranking (relevance · evidence · utility · support · risk penalty), retrieval log; reasons for not injecting are reported.
- **Paired benchmark** — `benchmark` runs each task without and with memory in separate workspaces and reports a deliberately conservative verdict.
- **Crash recovery without replay** — runs owned by a dead process are marked `interrupted`; in-flight tool calls become `uncertain` and are never replayed.
- **Data management** — redacted export, verified backup / restore, read-only replay.
- **CLI** — `setup` wizard, `doctor`, `run`, `resume`, and the review / inspection / maintenance commands above; `--json` output.
- **Local web UI and HTTP API** — single-page dashboard bound to `127.0.0.1`; foreign hosts and cross-site writes are rejected.
- **Provider support** — any OpenAI-compatible Chat Completions endpoint; presets for ModelScope and OpenRouter free tiers; per-provider capability flags; quota exhaustion and rate limiting are distinguished and reported with a next step.
- **Key hygiene** — keys live in `keys.env` or environment variables only; checked by tests against leaking into config, logs, exports and error messages.
- **Agent-facing documentation** — `llms.txt`, `AGENTS.md`, static OpenAPI schema, architecture and implementation-status documents.
- **Beginner-proof CLI** — one-time `setup` wizard; `doctor` explains what is wrong; unexpected errors print one plain sentence (full traceback with `LEARNING_HARNESS_DEBUG=1`); output is always UTF-8, so redirection on Windows cannot crash it.
- **Tests** — 119 tests: unit tests for every safety rule, the full learning loop, crash recovery, API guardrails, and an end-to-end run of the real executable against a local mock model server (including a non-UTF-8 console).

### Known limitations

- CLI and web UI text is Simplified Chinese only.
- No shell tool (deliberate boundary for v0.1.0).
- Vector retrieval, shadow strategy, workspace snapshots, regression detection, SSE streaming and batch induction are library modules not yet wired into the CLI or UI.
- Keys are stored in a local file, not the OS keychain. No packaged desktop executable. No MCP server.

[Unreleased]: https://github.com/iamsamyiok/learning-harness/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/iamsamyiok/learning-harness/releases/tag/v0.1.0
