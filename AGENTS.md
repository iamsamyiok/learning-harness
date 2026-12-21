# AGENTS.md

Guidance for AI coding agents working in this repository, and for agents that want to *use* learning-harness.

## What this project is

`learning-harness` is a local-first agent harness in which learning is governed by an automatic contract (v0.6): tasks run through an OpenAI-compatible chat model, results are verified deterministically, and learning candidates are admitted as capped trial memories or auto-rejected with reason codes — no human approval queue by default (`learning_mode: "review"` restores the legacy queue). Read [`README.md`](README.md) for the overview and [`docs/architecture.md`](docs/architecture.md) before changing core code.

The non-negotiable properties — do not weaken them to make a test pass or a feature easier:

1. A run is `verified_success` only if deterministic acceptance criteria all pass. Otherwise it is `unverified`.
2. Nothing is published to memory outside the automatic learning contract (`governance/contract.py`): deterministic acceptance, real evidence refs, specific scope, low risk. Manual `approve` is an override, not the default path.
3. A single run can produce evidence grade E1 at most; grades rise only through the contract lifecycle (verified success / benchmark) or manual `promote` with the required evidence.
4. Evidence references that do not exist in the trajectory are rejected, with the reason shown to the user.
5. API keys never reach `config.json`, logs, exports, error messages or this repository.
6. Side effects that may have happened are never replayed (`uncertain`).
7. Reports do not claim a learning effect without evidence — and do not call "nothing was there to measure" an "inconclusive" result. When the no-memory group is already at the ceiling, say so.
8. `shell.run` is the highest-risk tool: child-process environment scrubbed of secret-shaped variables, cwd pinned to the workspace, long-running server commands blocked, timeout kills the process group. Approval tiers (0.14.1, user-directed): inside the configured workspace folder, file read/write/delete and commands run without per-action confirmation (trajectory logged, writes/deletes backed up for rollback); system-destructive commands are always denied; outside-workspace or publish actions require confirmation. Never add shell-invoking code paths that bypass the tool.

## Setup and test

```bash
python -m venv .venv && .venv/Scripts/activate      # or: source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest tests -q
```

- The suite needs no network and no API key; it runs in well under a minute.
- Always run tests with a hard time limit in automated contexts (e.g. `timeout 120 python -m pytest tests -q`). An infinite loop has hidden behind a "slow test" before.
- To test a packaged build (Windows): build it with `python packaging/build_exe.py`, then run the CLI integration tests against it with `LEARNING_HARNESS_EXE=<path to learning-harness.exe> python -m pytest tests/integration/test_cli.py -q`. Do this whenever imports or dependencies change — modules loaded dynamically (`uvicorn`, `anyio`) are the usual casualties. CI does the same in `.github/workflows/windows-exe.yml` when packaging-related files change, and attaches the build to a release when one is published.
- Tests must not write into the repository directory: use `tmp_path`. Result files contain local paths.
- `tests/integration/test_cli.py` starts a local mock OpenAI-compatible HTTP server and drives the real `learning-harness` executable through `setup → doctor → run → proposals → memory`. Mock responses are strict: when the script is exhausted the mock returns HTTP 500, so a test cannot pass by accident.

## Layout

```
src/learning_harness/
  core/           config, enums (state machines), errors, schema (Pydantic), ids and clock
  tools/          tool registry, path-safe workspace tools, calculator, executor (validation, timeouts)
  harness/        action parser, policy engine, orchestrator (the controlled loop)
  providers/      OpenAI-compatible chat adapter, SSE
  memory/         hybrid selective retriever (relevance+BM25+recency+utility, threshold, top-k, budget, skip reasons), advanced alignment layer (poison scan, consolidation, credit, health), embedding channels + status, dreaming consolidation, document import, vector interface
  learning/       trajectory, reflector, proposal validation, declarative skills, skill library, meta strategy (ALMA), context evolution (ACE prompt guidance), experience graph (EXG/ExpeL), archive evolution (DGM/ALMA unified genome)
  sdk.py          Python SDK facade (LearningHarness: learn/search/decisions/health/skills/curriculum/conventions)
  quickstart.py   beginner 5-minute path + starter task pack (`quickstart` command)
  mcp_server.py   MCP stdio server exposing memory search / contract learning to other agents
  governance/     automatic learning contract, approve / reject / revoke / rollback / retire / promote, expiry
  evaluation/     acceptance criteria, metrics, paired experiments, benchmark execution policy, regression detector
  persistence/    SQLite schema + migrations, repositories, event store, replay, export, backup
  application/    run_service: the tested main path shared by CLI and API
  api/, ui/       local FastAPI app and single-page dashboard
  main.py         CLI
tests/
  unit/           safety rules, parser, provider, learning and memory logic
  integration/    controlled loop, full learning loop, crash recovery, API, real CLI end-to-end
packaging/        PyInstaller spec, build script and the Windows beginner launcher files
docs/             architecture, tutorial (en / zh-CN), implementation status, benchmark results
```

## Conventions

- **State machines are authoritative.** `RunRepo.set_status` rejects transitions that `RUN_TRANSITIONS` does not allow. Add new states there, not with ad-hoc string comparisons.
- **Events are the record.** Every observable step is appended through `on_event` with a stable `event_type` (`tool.proposed`, `approval.decided`, `tool.execution_uncertain`, …). The timeline is the input to reflection and replay; do not emit events that carry secrets or full file contents.
- **Tool results and memories are untrusted input.** They are wrapped in `<untrusted_data>` / `<untrusted_memory>`. Keep that boundary.
- **Errors carry `message_safe` only.** `HarnessError` subclasses are classified in `core/errors.py`; the classification drives retry behaviour (`retryable`) and the user-facing hint.
- **Fail closed.** If a check cannot run (approval cannot be asked, acceptance evaluator crashes, retrieval fails), the safe outcome is "not done" / "not injected", never "assume fine".
- **Separate vocabularies on purpose.** Orchestrator result `status` (`done | waiting_user | …`) is not the stored run status (`succeeded | failed | …`). Document both; do not merge them silently.
- **Comments are Simplified Chinese; core CLI/UI strings are bilingual via `core/i18n.py` (`--lang zh|en`); identifiers and the action protocol are English-neutral.** Match the surrounding file.
- The specification is [`docs/development-plan-v2.md`](docs/development-plan-v2.md). Identifiers in comments such as `RUN-008`, `MEM-005`, `LRN-003`, `EVA-005`, `MOD-007` and `GOV-009` refer to requirements in that document.

## When you fix a bug

Add a regression test that fails without the fix. Several shipped bugs were only found by real-model runs, so prefer tests that reproduce realistic behaviour over "perfect" mock output — for example: refs cited as `call <id>`, a provider answering 429 with `insufficient balance`, a model omitting optional fields.

## When you add or change a feature

- Update [`docs/implementation-status.md`](docs/implementation-status.md). Modules that exist but are not reachable from the CLI or UI must be listed as experimental there — do not present them as features.
- Every CLI flag or command you add must appear in `README.md`, `README.zh-CN.md` and `llms.txt`, and the flags in those files must exist. Documentation that describes commands which do not work is treated as a bug.
- Regenerate the API schema if endpoints change: `python -c "import json; from learning_harness.api.app import create_app; json.dump(create_app().openapi(), open('docs/openapi.json','w',encoding='utf-8'), ensure_ascii=False, indent=1)"` (set `LEARNING_HARNESS_HOME` to a scratch directory first).
- Add an entry to `CHANGELOG.md` under *Unreleased*.

## Never commit

`keys.env`, `*.db`, anything under `.learning-harness/`, real API keys or tokens, personal paths from a developer machine, benchmark result files that contain workspace paths or keys. `.gitignore` covers the common cases; check before you push.

## Using learning-harness from another agent

- Prefer `learning-harness run "…" --json` for machine-readable results and check `status`, `passed` and `error_code` before trusting `reply`.
- Always pass `--acceptance` (or `acceptance` in the HTTP API). A reply without acceptance is `unverified` by design.
- Approval-requiring actions are refused in non-interactive contexts. Do not use `--yolo` to get past that outside a disposable environment.
- `learning-harness doctor` performs a real (tiny) chat request; it will consume one call on the configured provider.
- Free-tier quota exhaustion is reported as `MODEL_QUOTA_EXHAUSTED` and is not retried; rate limiting is reported as `MODEL_RATE_LIMIT` and is retried with backoff.
- The local HTTP API (`learning-harness serve`) is at `http://127.0.0.1:8765`; writes require `Content-Type: application/json` and are rejected when the `Origin` header is foreign. See `docs/openapi.json`.
