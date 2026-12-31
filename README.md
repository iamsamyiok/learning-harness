# learning-harness

**English** · [简体中文](README.zh-CN.md)

[![CI](https://github.com/iamsamyiok/learning-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/iamsamyiok/learning-harness/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/learning-harness)](https://pypi.org/project/learning-harness/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/learning-harness)](https://pypi.org/project/learning-harness/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Status: alpha](https://img.shields.io/badge/status-alpha-orange)](CHANGELOG.md)

> **A local agent that really does work and learns from it** — contract-governed memory admission, promotion and rollback, with measured, not claimed, learning.

## Install and start

```bash
python -m pip install learning-harness
learning-harness setup
learning-harness serve
```

`setup` runs once (free OpenAI-compatible models work); `serve` opens the local web UI at `http://127.0.0.1:8765`. Windows without Python: download the zip from the [latest release](https://github.com/iamsamyiok/learning-harness/releases/latest).

**Measured, with limits:** in a preregistered convention-transfer test, teaching the agent an arbitrary project convention moved deepseek-v4-flash from **0/60 without memory to 53/60 with memory**; a second model replicated the direction (Hy4-flash 0/60 → 24/60). This is preliminary evidence for learning project conventions — not for general reasoning improvement. See the [learning report card](docs/learning-report-card.md).

## How learning is governed

`learning-harness` runs tasks with an LLM, checks the result **deterministically** instead of trusting the model's "done", reflects on what happened, and puts every learning candidate through an **automatic learning contract**: candidates from deterministically verified runs, with real evidence refs, a specific scope and low risk, are published automatically as **trial memories** (injection cap + TTL); everything else is auto-rejected with a machine-readable reason code. Trial memories that keep helping are promoted automatically; regressions roll them back automatically. No human approval queue. And when you ask "is it actually learning?", it answers with a measurement — or says it can't tell.

- Local-first: Python 3.11+, one SQLite file, no cloud services, no Docker.
- Works with any OpenAI-compatible Chat Completions endpoint, **including free tiers** (presets for ModelScope, OpenRouter, Groq and Z.AI GLM).
- Plain chat completions only — no native tool-calling required.
- Your API key never appears in config files, logs or exports (covered by tests).

## Why it exists

Most "self-improving agent" demos save notes to a vector store and call it learning. You cannot see what was learned, cannot veto it, cannot undo it, and have no idea whether it helps.

**learning-harness** is built on a stricter claim: **everything the agent learns is admitted, promoted and revoked by explicit, auditable rules — and whether it helps is measured, not asserted.** Humans can still inspect every decision and intervene manually (`rollback` / `revoke` / `retire`), but nothing waits for them.

## What makes it different

| Question | Typical agent-memory tool | learning-harness |
|---|---|---|
| What counts as "done"? | The model says so | Deterministic acceptance checks (file exists / contains, output regex, …). No criteria → the result is labelled `unverified` |
| How is experience saved? | Automatically, unconditionally | Through an **automatic contract**: verified run + real evidence + specific scope + low risk → **trial memory** (`monitored`, capped injections, TTL); otherwise auto-rejected with a reason code |
| Is "admitted" the same as "proven"? | Usually conflated | No. Contract admission publishes a trial at evidence grade **E1**; promotion to active/E2 needs repeated verified success, E3/E4 need a controlled experiment — all automatic |
| How good is a memory? | One "relevance" score | Separate dimensions: relevance · evidence · observed utility · support · risk penalty |
| "It learned!" | Asserted | A paired experiment (same tasks with vs. without memory). Under 10 samples, or with nothing injected, the report says so |
| Can I undo it? | Rarely | Versioned memory with `rollback`, `revoke`, `retire`; every run has an append-only timeline |
| Crash in the middle of a tool call | Replayed or corrupted | The in-flight call is marked `uncertain` and is **never replayed** |
| Model requirements | Native tool-calling | One JSON object per turn, parsed and schema-checked by the harness |

## How it works

```
 you:  learning-harness run "task"
          │
          ├─► selectively retrieve relevant memories (relevance threshold + top-k + budget)
          ├─► controlled loop ──┐
          │      model answers one JSON action: tool_call | final | ask_user
          │      policy gate ──► is this tool call allowed / needs approval?
          │      tool runs ──► observation returned as <untrusted_data>
          │      budgets: max turns · max tool calls · wall-clock · stall detection
          │      └──────────────┘ until final / ask_user / budget / stall / error
          ├─► deterministic acceptance check ──► verified_success | unverified
          ├─► reflect (one extra model call, only when there is something to learn)
          └─► learning candidates ──► evidence validation ──► contract decision

        contract admits ──► trial memory (monitored, injection cap + TTL)
        contract rejects ─► rejected with reason code (audited, no queue)
 you:   learning-harness proposals        ──► inspect automatic decisions + reason codes
        learning-harness memory           ──► trial (monitored) and promoted (active) memories
        learning-harness rollback <mem>   ──► optional manual intervention, history kept

 later: matching tasks retrieve the memory, wrapped as <untrusted_memory> (conventions must be applied in scope; facts/weak lessons are reference only)
 you:   learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5
learning-harness transfer --rule "<rule>"  # mid/far transfer toolbox: concept graph, cross-field validation, cross-domain exam variants, counterfactuals, meta-learning
learning-harness understand --rule "<rule>"  # understanding layer: causal structure (rule/reason/boundary), self-exam tasks, concept restructuring, uncertainty exploration
- `learning-harness general --rule "<rule>"` — general learning: five learning domains (code style/writing/troubleshooting/workflow/data format) coverage, cross-type transfer tasks, retention schedule (JSON).
learning-harness exam from-run <run_id>  # turn a failed run into an exam task; exam gate --results r.json must pass before the next improvement
        ──► paired runs, honest verdict
```

Six rules the code enforces:

1. **Done means verified.** Without acceptance criteria a run can only be `unverified`, however confident the reply sounds.
2. **Nothing is learned outside the contract.** The reflector proposes; the contract admits (trial), narrows, or rejects — with reason codes. No human approval is required or waited for.
3. **Evidence is checked, not claimed.** A candidate whose evidence references do not exist in the trajectory is rejected, and the reason is printed.
4. **A single run is worth at most E1.** If the model claims E4, it is capped.
5. **Injected ≠ used ≠ effective.** Each is tracked separately.
6. **Fail closed.** Unknown tool, malformed output, out-of-scope path, refused approval → the action does not run.

## Quick start

You need one free API key ([ModelScope](https://modelscope.cn) or [OpenRouter](https://openrouter.ai)) — or any OpenAI-compatible endpoint you already have.

### 1. Install

**Windows — no Python needed.** Download `learning-harness-…-win-x64.zip` from the [latest release](https://github.com/iamsamyiok/learning-harness/releases/latest), unzip it and double-click `1-配置向导.bat` to run the setup wizard. To run tasks, open a terminal in that folder and use `.\learning-harness.exe …` wherever the examples below say `learning-harness …`. The executable is unsigned (Windows will show a "protected your PC" prompt) and takes 1–3 s to start; details in the [tutorial](docs/tutorial.md#2-install).

**From PyPI or source (Windows / macOS / Linux, Python 3.11+).**

```bash
python -m pip install learning-harness        # from PyPI (recommended)
```

Or from source:

```bash
git clone https://github.com/iamsamyiok/learning-harness.git
cd learning-harness
python -m venv .venv
.venv\Scripts\activate                  # Windows      (PowerShell: .\.venv\Scripts\Activate.ps1)
# source .venv/bin/activate             # macOS / Linux
python -m pip install .
```

### 2. Configure — once

```bash
learning-harness setup
```

Pick a provider, paste the key (input is hidden), choose the workspace folder the agent may touch. The setup ends with `doctor`, which also sends one tiny real chat request — "can list models" is not the same as "can answer".

<details>
<summary>Real output (Windows, OpenRouter free tier, paths shortened)</summary>

```text
═══ learning-harness 配置向导 ═══            ← setup wizard
✓ 密钥已写入 …\.learning-harness\keys.env (变量名 OPENROUTER_API_KEY)
✓ 配置已写入 …\.learning-harness\config.json
✓ 工作区: …\ws

═══ learning-harness doctor ═══
  ✓ 从 keys.env 加载了 1 个密钥: OPENROUTER_API_KEY
  ✓ [openrouter] nvidia/nemotron-3-ultra-550b-a55b:free @ https://openrouter.ai/api/v1 — HTTP 200 (1018 ms)
  ✓ [openrouter] 实际对话测试 — 可以正常回答 (1215 ms)      ← a real chat request succeeded
  ✓ 工作区可读写: …\ws
  ✓ 数据目录: …\data (学习模式 contract · 试用记忆 0 · active 记忆 0 · 待审 0)
═══ 一切正常 ═══
```
</details>

**First time?** `learning-harness quickstart` prints the 5-minute path to your first `verified_success` task and writes the starter task pack to `./lh-quickstart` (acceptance file included, no hand-written JSON; existing files are not overwritten without `--force`); `--write DIR` chooses another directory. Setup also explains each preset's thinking mode (`--thinking auto|disabled|enabled`).

Non-interactive (scripts, CI): `learning-harness setup --preset modelscope --key-stdin --workspace ./ws < key.txt`
Other endpoint: `--preset custom --base-url https://host/v1 --model your-model --env-name MY_KEY`.
Reasoning models that time out or burn the token budget thinking on large outputs: add `--thinking disabled` to setup (sends `thinking: {type: disabled}`; default `auto` sends nothing and keeps the provider default, `enabled` forces it on).

### 3. Run a task

Always pass `--acceptance`: it is what turns "the model said done" into a verified result.

```bash
learning-harness run "在工作区创建 hello.md，内容为一行文字 hello learning harness，然后读出来确认" --acceptance "{\"file_exists\": {\"path\": \"hello.md\"}, \"file_contains\": {\"path\": \"hello.md\", \"text\": \"hello learning harness\"}}" --task-type file_task
```

Real output from the OpenRouter free tier:

```text
运行 run_3330aac22e5f4e9d849b · 状态 done · 验收 verified_success (确定性验收通过)   ← status · verified
轮数 3 · 工具调用 2 · 模型调用 3 · 耗时 10.7s · 注入记忆 0 条                      ← turns · tool calls · time · memories injected
  ✓ file_exists: hello.md 存在
  ✓ file_contains: hello.md 包含 'hello learning harness'
产物: hello.md
Created hello.md with content 'hello learning harness' and confirmed by reading it back. …
反思: learning_value=none · 没有产生可登记的候选                                     ← reflection: nothing worth learning here
```

If the free quota is used up you get a straight answer instead of a hang:

```text
错误: MODEL_QUOTA_EXHAUSTED
模型调用失败: HTTP 429 额度不足: insufficient balance —— 重试没有用。换一个免费渠道(learning-harness setup --preset openrouter 或 modelscope)…
```

### 4. See what it learned — automatically

Multi-step tasks trigger a reflection. Candidates are decided by the contract immediately; there is nothing to approve:

```bash
learning-harness proposals          # recent candidates with contract decision + reason codes
learning-harness memory             # trial (monitored) and promoted (active) memories
learning-harness memory --timeline <mem>  # validity window / supersede evolution timeline
learning-harness rollback <mem>     # optional manual intervention: stop injecting a memory
```

Admission requires all of: the source run passed deterministic acceptance (failure patterns may come from a deterministically *failed* run), evidence refs exist in the trajectory, the scope is specific (wildcards are rejected, vague scopes are narrowed to keywords), and the content does not instruct high-risk behaviour (storing credentials, bypassing approvals/safety, destructive shell, escaping the workspace — those are auto-rejected). A weaker candidate cannot override a stronger-evidence memory. Every decision is written to the audit log with reason codes such as `CONTRACT_OK`, `CONTRACT_UNVERIFIED_RUN`, `CONTRACT_HIGH_RISK_CONTENT`, `CONTRACT_SCOPE_TOO_BROAD`.

Memories carry a validity window (`valid_from`/`valid_until`, distinct from the trial TTL): not-yet-valid or expired memories are never injected, conflicts supersede the old memory by closing its `valid_until` and linking `superseded_by`/`supersedes`, and the evolution timeline is visible via `memory --timeline`, `GET /api/memory/{id}/timeline` and the web UI. Skills are versioned (`version`/`parent`), store redacted demonstrations on verified success and lessons on deterministic failure (layered `general`/`task_specific`), and a weak skill's repair version is kept only after held-out deterministic validation plus contract admission; Ebbinghaus strength grows only on test/acceptance passes and decays over time (`GET /api/skills`, SDK `skill_evolution()`/`repair_skill()`).

Admitted memories start as **trial** (`monitored`): at most `contract_trial_max_injections` injections (default 5) within `contract_trial_ttl_days` (default 30). Repeated verified success promotes them automatically to `active` at E2; regressions beyond the threshold roll them back automatically; exhausted or expired trials retire automatically. Setting `learning_mode: "review"` in config restores the old human approval queue (legacy compatibility only).

### 5. See the memory in use

Run a similar task with the same `--task-type`:

```text
… 注入记忆 1 条
```

If the memory does not apply, the run says why instead of staying silent:

```text
… 注入记忆 0 条  [未注入: 适用范围不符 1 条]
  提示: 这些经验限定了适用范围。用 --task-type <类型> 声明任务类型, 或在目标描述里写清相关工具/关键词。
```

### 6. Optional: local web UI

```bash
learning-harness serve              # opens http://127.0.0.1:8765 in your browser (127.0.0.1 only; --no-open to skip)
learning-harness chat               # terminal multi-turn chat (--continue resumes; /help in chat)
learning-harness sessions           # list conversations
learning-harness init               # generate AGENTS.md project instructions (auto-loaded)
learning-harness mcp list           # MCP servers: list/add/remove/test
```

New task · run history with full event timeline · learning candidates (contract decisions + reason codes; manual revoke as emergency override) · memory (rollback / retire). HTTP API with interactive docs at `/api/docs`; a static copy of the OpenAPI spec is in [`docs/openapi.json`](docs/openapi.json).

A longer walk-through of every step: [`docs/tutorial.md`](docs/tutorial.md) · [中文教程](docs/tutorial.zh-CN.md).

## The learning loop

| Stage | What happens | Who decides |
|---|---|---|
| Execute | Model emits one JSON action per turn; policy gate; tool; observation | Policy engine + your approvals |
| Verify | Acceptance criteria evaluated against the real workspace | Deterministic code |
| Reflect | Model reads the trajectory and proposes observations, hypotheses, candidates | Value gate (trivial one-step successes are skipped) |
| Validate | Evidence refs must exist in the trajectory; skills need concrete steps; duplicates merge as support | Code — invalid candidates are rejected with a reason |
| Contract decision | Admit as trial / narrow scope / reject with reason code | Automatic contract |
| Publish | Trial memory (`monitored`, E1, injection cap + TTL), versioned | Automatic contract |
| Use | Selectively retrieved when relevant (threshold + top-k + budget), ranked by relevance · evidence · utility · support · risk | Retriever (logged, skip reasons recorded) |
| Measure | `benchmark` runs paired with/without-memory experiments | Report refuses weak claims |
| Promote / undo | Verified success promotes; regression or benchmark regression rolls back/retires; manual `rollback` · `revoke` · `retire` remain as overrides | Automatic contract (manual override optional) |

Memory is typed (M3): **fact / convention / procedure / error lesson / preference**, each with its own contract admission, decay half-life, trial parameters and injection priority. Error lessons are learned from failed runs and injected weakly (low priority, summary-capped, labelled unverified) until verified success promotes them; legacy types (`rule`, `failure_pattern`, `skill`, …) map onto the five types without migration.

Related memories can be merged into a general rule (M4): `learning-harness abstract` clusters them deterministically and submits the synthesized rule through the same contract, recording supports/conflicts/supersedes relations (`--supersede` retires the members). Forgetting is explicit and reversible: `learning-harness forget MEMORY_ID --reason "…"` invalidates a memory (stops injection, audited), `learning-harness restore-memory MEMORY_ID` brings it back, and `learning-harness forget --stale` sweeps decayed, never-verified memories. Nothing is deleted.

The practice curriculum is weighted by the actual failure distribution (M5: by reason code and memory type), and the contract can tune its own trial parameters within hard bounds: `learning-harness tune` shows the proposal, `learning-harness tune --apply` applies it with an audit record, `learning-harness tune --rollback` restores the previous parameters. Admission safety clauses are never tuned.

Meta-learning of the memory design itself (0.16.0, ALMA-inspired, contract-governed): `learning-harness meta run` attributes failures (not injected / injected but not followed / partially followed), proposes a bounded retrieval/injection strategy candidate, and adopts it only if it wins a paired evaluation against the current strategy on the same tasks — otherwise nothing changes, and every candidate, evaluation and decision lands in a design archive (`learning-harness meta status|propose|archive|rollback`; the web UI learning page has a plain-language 优化学习方式 button with strategy evolution). Structural suggestions are recorded only; model-generated code is never executed.

Context evolution (absorption batch C, ACE-inspired, contract-governed): the system prompt's protocol/safety core is immutable; only a small evolved-guidance section can change. Candidates (from failure signals, an optional model reflection, or `learning-harness prompt run --candidate-file FILE`) are safety-scanned with the same checks as memory candidates, versioned in an archive, and adopted only if they beat the current template in a paired evaluation on the same task set with deterministic acceptance (`learning-harness prompt run --tasks tasks.json`, optionally `--model`); no evaluation means no change, and a regression re-check (`learning-harness prompt recheck --tasks tasks.json`) or `learning-harness prompt rollback` restores the previous version (`learning-harness prompt status|propose|archive`; the web UI learning page shows prompt evolution).

Experience graph (absorption batch D, EXG/ExpeL-inspired): tasks, experiences and skills form a structured graph (supports/conflicts/supersedes/caused_by/applies_to edges, synced deterministically from runs, injections, proposals and skill records). Cross-task transferable experience is extracted from same-topic clusters spanning at least two tasks with verified successes and admitted through the same learning contract (`learning-harness graph extract`, `--preview` to only look, `--model` for model induction that must cite real graph members); one/two-hop graph expansion adds related experience to injection (`learning-harness graph show`, `learning-harness graph search --goal "..." --hops 2`). Injected-then-passed is recorded, never claimed as causation.

Controlled self-modification (absorption batch E, DGM/ALMA-inspired, contract-governed): strategy parameters and prompt guidance evolve together as one genome in a unified archive — parents are sampled by past paired-evaluation fitness, mutation variants (params / guidance / combined) must win paired evaluation on every dimension they change, and lineage, fitness and rollback are all recorded (`learning-harness evolve status|propose|run|archive|lineage|rollback`, optionally `--model`/`--tasks`; web UI 自我进化 section). Unlike DGM, model-generated code is never executed or stored; only bounded parameters and the guidance section can change.

Memory reinforcement (absorption batch F, Mem0/Letta/Cognee-inspired): embedding status reports the configured vs effective channel with plain-language fallback reasons (local semantic via optional fastembed, hash fallback on any failure); idle dreaming consolidation runs in the background when you have been away (configurable, settings toggle) or on demand (`learning-harness dream run`, `--preview` to only look), submitting cross-task and merged-abstraction candidates through the same contract with verified-evidence thresholds; documents enter the memory graph (`learning-harness import-doc FILE`, `--preview` to only look) — md/txt split by headings, redacted, poisoned chunks skipped, admitted as E1 trial memory with `derived_from` provenance edges, because a document is not verified fact.

See it all in the learning dashboard (M6): `learning-harness dashboard` (JSON) or `learning-harness dashboard --html dashboard.html` — what was learned, which memories are effective, avoided repeat failures and the prompt-token trend; the web UI has the same view as a tab.

## Safety model

- **Sandboxed by path.** Tools resolve every path inside the authorized workspace; `..`, sibling folders with the same prefix and symlink escapes are rejected.
- **Overwrites need approval.** Creating a new file is free; overwriting an existing one asks. In non-interactive use (pipes, CI) an approval that cannot be asked is a refusal — the tool does not run.
- **Web access & search (v0.3).** `web.fetch` reads a public page (HTML→text extraction, truncation) behind an **SSRF hard gate**: only http/https public addresses, every redirect hop re-validated (loopback/private/link-local rejected — no internal-page scraping). `web.search` runs a provider chain (Keenable/Tavily/Exa/Brave/Jina when their keys are set in the settings page — Keenable's free tier is ~100k searches/month — otherwise Keenable keyless public endpoint → Bing → Exa keyless MCP → DuckDuckGo with zero keys; each search/open has a 15s total budget with fast channel switching, and a per-run circuit breaker stops repeat searching); search keys live in `keys.env` and never reach the model or logs. Both are read-only, audited, and approval-free by default.
- **Precise file editing & content search (v0.3).** `workspace.edit` does a unique-match search-and-replace inside an existing file (rejects 0-match and multi-match — no accidental rewrites), approval-gated like an overwrite. `workspace.grep` runs a regex over the workspace (skips `.git`/`node_modules`/binaries) and returns `file:line: text` — cross-platform, no shell needed.
- **Shell, behind an approval gate (v0.2).** Tools: `workspace.list_files`, `workspace.read_file`, `workspace.write_file`, `workspace.edit`, `workspace.grep`, `workspace.find_files`, `shell.run` + `shell.run_bg`/`shell.poll` (background), `web.fetch`, `web.search`, `plan`, `calculator`, `current_time`, plus optional `freehand.delegate_task` and **MCP servers** (`[mcp_servers]` config). Also: provider failover chain, streaming output, hooks, tool allow/deny lists. `shell.run` makes the agent general-purpose — and is the highest-risk surface, so it is approval-gated: every invocation asks in `dangerous`/`all` modes, its child-process environment carries **no secrets**, the cwd is pinned to the workspace, timeouts kill the process, and dangerous command patterns (rm -rf / format c: / git push, …) are double-gated.
- **Untrusted data is marked, memory authority is graded.** Tool output is wrapped in `<untrusted_data>` and is never an instruction. Memories are wrapped in `<untrusted_memory>`: contract-published conventions/preferences/procedures must be applied in scope, facts and weak error lessons are reference only, and memory never overrides the user's instruction, system rules or tool permissions.
- **Bounded.** Max turns, max tool calls, wall-clock timeout, stall detection, one parse-correction.
- **Keys stay out.** The key lives in `~/.learning-harness/keys.env` (or an environment variable). Config, logs, exports and error messages are checked for leaks by the test-suite.
- **Local UI only.** The web UI binds to `127.0.0.1`, rejects foreign hosts and cross-site writes.

Approval modes (`approval_policy` in `config.json`, or `--yolo` for a single run): `dangerous` (default: ask only for risky operations) · `all` (ask for every tool call) · `yolo` (never ask — isolated environments only).

## Evidence grades

| Grade | Meaning | How a memory gets it |
|---|---|---|
| E0 | Directly observed fact | Reserved; not assigned automatically |
| E1 | Inference from a single run | Any contract-admitted trial memory (the ceiling for one run) |
| E2 | Repeated support | Automatic after ≥ 3 verified successes / independent supporting runs (manual `promote` also works) |
| E3 | Controlled experiment | Automatic when a paired benchmark verdict is preliminarily effective (manual `promote --experiment <id>` also works) |
| E4 | Sustained validation | `promote <mem> --to E4 --experiment <id>` |

Grades rise only through the contract lifecycle or the manual `promote` command with the required evidence; there is no way for the model to raise its own grade.

## Does it actually learn? Measuring honestly

```bash
learning-harness benchmark --tasks benchmarks/benchmark_tasks.json --runs 5 --gap 2
# harder set (seeded edit traps, exact formats, counterexamples):
learning-harness benchmark --tasks benchmarks/benchmark_tasks_hard.json --runs 5 --gap 2
```

Each task runs twice in separate workspaces — without memory (baseline) and with memory (candidate) — alternating the order. `--gap` pauses between runs (useful on a free tier). Transient provider errors are retried in a fresh workspace; quota errors abort the experiment and mark the report invalid. The verdict is deliberately conservative:

| Situation | Verdict |
|---|---|
| No candidate run had a memory injected | `无法评估` (cannot be evaluated) — not "no effect" |
| Fewer than 10 samples | `探索性` (exploratory) — explicitly not a claim |
| Pass rate clearly up | `初步有效` (preliminarily effective) |
| Clearly down | `退化` (regression) — participating trial memories are rolled back automatically, active ones retired/demoted, all audited |
| No-memory group already passes ≥ 95 % | `天花板` (ceiling) — the tasks are too easy for this model; nothing can be concluded in either direction |
| Within noise | `效果不确定` (inconclusive) |

**Status of this project: the mechanism is built and tested; convention transfer is preliminarily effective on two models — and that is the whole claim.** Experiments 1–3 hit the ceiling (the no-memory group already passed ≥ 95 %, so nothing could be concluded). Experiment 4 (2026-12-18, AMD `Hy4-flash`, preregistered convention-transfer protocol: 12 arbitrary project conventions taught in seed tasks, then applied to new values) passed 0/60 without memory and 24/60 with memory — verdict `初步有效(通过率 +40%)`. Experiment 6 (2026-12-19, Volcengine Ark `deepseek-v4-flash`, same protocol) reproduced it: 0/60 → 53/60, verdict `初步有效(通过率 +88%)`. A harder variant set (24 transfer tasks composing conventions, with distractor formats and precedence conflicts) is built and offline-validated (gold 24/24, conventional defaults 0/24) but **not yet run on a real model**. None of this is a general "learning makes the model smarter" claim. Raw counts, failure attribution (retrieval miss is now the bottleneck), and what the result does not say are in [`docs/benchmark-results.md`](docs/benchmark-results.md); the one-page evidence summary is the [learning report card](docs/learning-report-card.md).

## Command reference

| Command | What it does |
|---|---|
| `setup` | Wizard: provider (with thinking-mode notes), key, workspace. Ends with a health check |
| `quickstart [--write DIR] [--force] [--json]` | 5-minute path to the first `verified_success` task; writes the starter task pack to `./lh-quickstart` by default (`--write DIR` for another directory) |
| `mcp-server [--data-dir DIR] [--namespace NAME]` | MCP stdio server: `memory_search` / `learning_health` / `learning_decisions` / `learn_candidate` for other agents (contract-governed) |
| `conventions export [--out FILE]` · `conventions import --file FILE [--confirm]` | Team convention library export/import (import is dry-run without `--confirm`; confirmed imports still pass the contract into E1 trial) |
| `doctor [--offline] [--json]` | Config, key, model connectivity, real chat probe, workspace, data directory; `--offline` skips the model probe (no quota) and checks DB integrity, route health, context thresholds and package size; `--json` emits one JSON report |
| `run GOAL` · `-p GOAL` | Run a task. Flags: `--acceptance` / `--acceptance-file`, `--task-type`, `--[no-]learn`, `--no-memory`, `--skills DIR`, `--yolo`, `--json`, `--workspace` |
| `resume RUN_ID --answer "…"` | Answer a question the agent asked and continue |
| `ctl submit GOAL [--acceptance JSON] [--timeout S]` · `ctl status\|list\|cancel\|wait\|events\|stats` | Task control contract for other agents/scripts: crash-safe queue, background worker, fast cancel (kills the process tree), orphan tasks marked interrupted and never silently rerun, one JSON object on stdout, stable exit codes (0 done, 1 failed, 2 usage/not found, 3 cancelled/interrupted, 4 wait timeout), per-task `lh.event/1` redacted event stream (`ctl events TASK_ID --follow --after-seq N` blocks for new events instead of polling; `ctl stats` also reports the per-stage success funnel and acceptance-overturn rate). Provider routing also self-learns: channels under 40% success (≥5 samples) are demoted, 3 straight failures open a circuit breaker, per-provider `daily_budget` caps attempts per day. Also `ctlplane serve\|submit\|status\|cancel\|wait\|events\|heartbeat`: ctlplane v0.2 protocol adapter (standard profile, loopback daemon with three-tier scoped tokens/discovery, parallel dispatch `--max-concurrency` default 3, idempotency, task groups, artifacts, token budget, SSE; client `--scope read|submit|admin`; exit codes 0/1/2/3/4 per ctlplane spec) |
| `proposals` · `--all` | List learning candidates with contract decisions + reason codes |
| `approve ID` · `reject ID` · `revoke ID` | Optional manual override / emergency revocation (not part of the default flow) |
| `memory` · `--status monitored\|active` | List trial/promoted memory with evidence grade and usage |
| `health` | Learning-health metrics as JSON (admission rate, rejection reasons, promotions/rollbacks, utility distribution) |
| `curriculum --out FILE --max-tasks N` | Generate a practice curriculum with deterministic acceptance from failure patterns |
| `meta status\|propose [--model]\|run [--model]\|archive\|rollback` | Meta-learning of memory design: attribution -> bounded candidate -> paired evaluation -> adopt only on win, design archive |
| `prompt status\|propose\|run\|archive\|rollback\|recheck [--candidate-file FILE] [--tasks FILE] [--model]` | Context evolution: prompt-guidance candidates, paired deterministic evaluation, adopt only on win, version archive + rollback |
| `graph show\|extract\|search [--goal TEXT] [--hops N] [--preview] [--model]` | Experience graph: task/experience/skill relations, cross-task extraction via contract, one/two-hop expansion search |
| `dashboard [--html FILE]` · `tune [--apply\|--rollback]` · `abstract [--supersede]` · `forget ID\|--stale` · `restore-memory ID` · `skills DIR` | Learning dashboard, bounded contract self-tuning, merge abstraction, explicit forgetting, skill export |

Every command also accepts `--lang zh\|en` (core CLI language; config `language` / `LEARNING_HARNESS_LANG` also work). `proposals`, `memory` and `runs` accept `--json`.
| `rollback MEM --reason` · `retire MEM` | Stop injecting a memory |
| `promote MEM --to E2\|E3\|E4 [--experiment ID]` | Raise evidence grade |
| `runs` · `show RUN_ID` | Run records · full event timeline |
| `feedback RUN_ID ok\|bad` | Record your verdict on a run |
| `benchmark --tasks FILE --runs N` | Paired with/without-memory experiment |
| `longitudinal --tasks FILE --rounds N` | Longitudinal learning curve: baseline round → candidate rounds (learning on) → retention round; sample efficiency / forgetting / negative-transfer metrics (`--seed-tasks`, `--distractor-tasks`, `--input` to analyse a saved record) |
| `export` · `backup` · `restore FILE` | Redacted export · verified backups |
| `serve --port 8765 [--no-open]` | ChatGPT-style local web UI (auto-opens browser; auto-picks a free port if taken) and HTTP API; multi-turn chat sessions (persistent, follow-ups, stop button, confirm cards for shell commands), file tools with version backup, plain-words check standard, Settings for model/Key, redacted logs page; sessions API: POST/GET /api/sessions, POST /api/sessions/{id}/messages (SSE) |

Exit codes: `0` = task done; `1` = waiting for your answer, failed, over budget, stalled or error. `--json` prints the full result object.

## Acceptance criteria

```json
{
  "file_exists":         {"path": "reports/summary.md"},
  "file_not_exists":     {"path": "reports/summary.txt"},
  "file_contains":       {"path": "reports/summary.md", "text": "-"},
  "file_not_contains":   {"path": "reports/summary.md", "text": "TODO"},
  "output_contains":     {"text": "done"},
  "output_not_contains": {"text": "traceback"},
  "output_regex":        {"pattern": "total: \\d+"},
  "deterministic_check": {"python_expr": "2 + 2 == 4"}
}
```

Add a numbered suffix (`file_exists_2`) to use a kind more than once. All checks must pass for `verified_success`.

## Where things live

```
~/.learning-harness/            (override the whole directory with LEARNING_HARNESS_HOME)
├── config.json                 providers, budgets, approval policy, workspace — never the key
├── keys.env                    API keys (KEY=VALUE, permissions 0600 where supported)
└── data/
    ├── harness.db              runs, events, tool calls, proposals, memory, experiments (SQLite)
    ├── backups/  exports/  bench/
```

| Setting | Default | Meaning |
|---|---|---|
| `approval_policy` | `dangerous` | `dangerous` · `all` · `yolo` |
| `max_turns` / `max_tool_calls` | 50 / 100 | Budgets per run |
| `max_run_tokens` | 80000 | Per-run token budget (cumulative across repair retries; 0 = unlimited) |
| `adaptive_budget_enabled` | true | Scale run budgets 1x-4x by goal complexity (configured values are the floor, hard caps prevent hangs) |
| `repair_retry` | true | Retry once with the failed acceptance checks as a lesson when a run claims done but fails verification |
| `run_timeout_s` / `tool_timeout_s` | 1800 / 120 | Wall-clock limits |
| `reflection_enabled` / `reflection_max_calls` | true / 3 | Reflection after runs |
| `memory_budget_chars` | 3000 | Max memory text injected per run |
| `memory_top_k` / `memory_min_relevance` | 5 / 0.45 | Selective retrieval: max injected memories and relevance threshold |
| `memory_namespace` | `default` | Namespace isolation: only same-namespace memories are injected or consolidated |
| `learning_mode` | `contract` | `contract` = automatic admission (default); `review` = legacy human approval queue |
| `contract_trial_max_injections` / `contract_trial_ttl_days` | 5 / 30 | Trial memory injection cap and time-to-live |
| `contract_promote_verified` / `contract_rollback_regressions` | 3 / 2 | Auto-promotion and auto-rollback thresholds |
| `context_limit_tokens` | 32000 | Old tool results are trimmed first; system prompt and goal never are |
| `disabled_tools` | `[]` | Remove tools from the agent entirely |
| `language` | `zh` | Core CLI/UI language: `zh` or `en` |
| `memory_embedding` | `hash` | Retrieval embedding signal: `hash` = local deterministic hash vector (default); `semantic` = optional local neural embedding (`pip install learning-harness[semantic]`); `siliconflow` = SiliconFlow remote semantic embedding (default model `BAAI/bge-m3`); `cloudflare` = free Cloudflare Workers AI embedding (set base URL to `https://api.cloudflare.com/client/v4/accounts/<account_id>/ai/v1`, model `@cf/baai/bge-m3`, token in `CLOUDFLARE_API_TOKEN`; 10,000 free Neurons/day, no card); remote keys are read only from environment variables (`EMBEDDING_API_KEY`/`SILICONFLOW_API_KEY`/`CLOUDFLARE_API_TOKEN`) — never stored in config or logs; `semantic`/remote modes fall back to the hash signal when unavailable (no key, timeout, API error), so retrieval never crashes; `off` disables it |
| `memory_embedding_model` / `memory_embedding_base_url` / `memory_embedding_timeout_s` | `BAAI/bge-m3` / `https://api.siliconflow.cn/v1` / `10` | SiliconFlow embedding model, base URL (write up to `/v1`, or the full `/v1/embeddings`), and request timeout in seconds (timeout falls back to hash) |
| `core_memory_budget_chars` | 1000 | Resident core-memory block budget (active memories with `scope.core` only) |

Environment variables: `LEARNING_HARNESS_HOME` (data directory) · `LEARNING_HARNESS_KEYS` (alternative keys file) · `LEARNING_HARNESS_DEBUG=1` (full traceback on unexpected errors) · your provider key (e.g. `MODELSCOPE_API_TOKEN`) if you prefer not to use `keys.env` · `SILICONFLOW_API_KEY` (only for `memory_embedding: siliconflow`; the CLI also loads it from `keys.env` into the environment — it is never written to `config.json`).

## What is implemented — and what is not

Full list with per-module detail: [`docs/implementation-status.md`](docs/implementation-status.md). Summary:

**Implemented and covered by the test-suite** — controlled execution loop; policy engine and tool approval gate; deterministic acceptance; trajectory and reflection; evidence validation; automatic learning contract (trial admission, reason-coded rejection, auto-promotion, regression/benchmark rollback, audit log; manual approve/reject/revoke/rollback/retire/promote as overrides); hybrid selective retrieval (relevance + IDF topical specificity + bilingual concept matching + BM25 + embedding signal (local hash by default; optional local `semantic` or SiliconFlow remote `siliconflow`/`BAAI/bge-m3`, both with hash fallback) + recency + credit utility, threshold/top-k/budget, tiered compression, skip reasons; ranking is relevance-dominant so senior memories cannot crowd out the topically relevant one); resident core-memory block (active `scope.core` only); automatic practice curriculum from failure patterns (`curriculum` command); bilingual core CLI/UI (`--lang zh|en`); consolidation relations (supports/conflicts/supersedes); credit assignment; procedural skill library from successful trajectories; memory-poisoning/privacy rejection; namespace isolation; Python SDK (`learning_harness.sdk.LearningHarness`); learning-health metrics (`health` command); longitudinal learning-curve tool (`longitudinal` command + SDK `longitudinal_curve`: sample efficiency, forgetting rate, negative-transfer rate) and longitudinal metrics in benchmark reports; paired benchmark with conservative verdicts, seeded hard tasks and convention-transfer sets (12-task set preliminarily effective on two models; harder 24-task compose/distractor/conflict variant offline-validated, not yet run); `quickstart` starter pack; MCP stdio server; team convention library export/import; crash recovery without replay; redacted export; verified backup / restore; CLI; local web UI and HTTP API; key hygiene.

**In the repository but not wired into the CLI or UI (experimental)** — neural vector-retrieval interface (`memory/vector.py` itself is library-only; the wired-in embedding signals are hash by default, optional local `semantic`, and optional SiliconFlow remote `siliconflow`), shadow strategy, workspace snapshots, regression detector, streaming (SSE) client, batch induction of failure patterns.

**Not implemented yet** — storing keys in the OS keychain; a full multi-page workbench UI; a graphical desktop app (the Windows build is a console executable and the UI is the local web page); full English localisation of long-form docs/tutorials (core CLI/UI text is bilingual via `--lang zh|en`); a general-task learning effect beyond convention transfer (preliminarily effective on two models for arbitrary project conventions only; the harder 24-task variant and the longitudinal retention curve have not been run yet).

## FAQ

**Do I need a paid model?** No. Both presets target free tiers. Free quotas run out; the harness tells you when that happens and suggests switching providers.

**Which models work?** Any endpoint that implements Chat Completions and returns text. Stronger instruction-following gives better tool use; the bundled tests do not depend on any model.

**Can it run shell commands?** Yes since v0.2 — `shell.run`, behind the approval gate: every invocation asks for confirmation in the default `dangerous` mode, the child environment carries no secrets, and dangerous patterns are blocked outright. In `--yolo` mode it runs without asking (isolated environments only).

**What if I don't give acceptance criteria?** The run still executes, but the result is `unverified`: the harness will not call it a success.

**Is contract admission proof that a memory works?** No. It means the candidate met the admission rules and entered a capped trial. Proof is repeated verified success or a benchmark result, and the report will not overstate one.

**Where is my data?** On your machine, in the directory above. Nothing is uploaded anywhere except the model provider you configured.

**Why did it say `注入记忆 0 条` (0 memories injected)?** Either the memory is empty or out of scope. The run prints the reason; `--task-type` is how a task declares its type.

**Is there an MCP server?** Yes: `learning-harness mcp-server` (stdio) exposes `memory_search`, `learning_health`, `learning_decisions` and contract-governed `learn_candidate` to other agents. The harness can also *call* external MCP servers (`[mcp_servers]` config, `approval=always`).

## For AI agents

- [`llms.txt`](llms.txt) — short, factual summary for retrieval.
- [`AGENTS.md`](AGENTS.md) — how to use and how to modify this repository.
- [`docs/openapi.json`](docs/openapi.json) — HTTP API schema.
- [`docs/architecture.md`](docs/architecture.md) — modules, state machines, data model.
- [`docs/development-plan-v2.md`](docs/development-plan-v2.md) — the design document this project implements (Chinese). Identifiers such as `RUN-008` or `LRN-003` in code comments refer to it.

## Development

```bash
python -m pip install -e ".[dev]"
python -m pytest tests -q
```

The suite (no network, no API key; DNS and proxy environment are mocked/cleared in tests) includes unit tests for every safety and contract rule and an end-to-end run of the real `learning-harness` executable against a local mock model server: `setup → doctor → run → proposals → memory → run again`. Documentation consistency (commands, links, version sync, no hard-coded test counts, no stale positioning) is checked by `python scripts/check_docs.py` in CI.

## Code signing policy

**Current status:** the Windows executable is **not yet code-signed**, so
Windows SmartScreen may warn on first run. A free-signing application to
SignPath Foundation was declined on 2026-12-29 pending verifiable project
reputation; no signed release is claimed until that changes. The policy
below is the one that will apply once signing is approved, and it already
governs how releases are built and approved.

- Once approved: Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).
- Only binaries built verifiably from this repository's own source code in
  CI (GitHub Actions) will be signed. Third-party/upstream binaries are
  never signed with this project's certificate.
- **Every release needs manual approval for signing.** The approver reviews
  the release version, changelog and CI build origin, then approves the
  signing request in SignPath by hand. Signing is never fully automatic,
  and the release is published only after the signed artifact is verified
  (publisher name and SHA-256 checksum).
- Team roles (sole maintainer, MFA enabled on GitHub and SignPath):
  - Authors / committers: [iamsamyiok](https://github.com/iamsamyiok)
  - Reviewers: [iamsamyiok](https://github.com/iamsamyiok) — every external
    pull request is reviewed by the maintainer before merge.
  - Approvers: [iamsamyiok](https://github.com/iamsamyiok) — approves each
    signing request.
- Privacy: this program will not transfer any information to other
  networked systems unless specifically requested by the user or the person
  installing or operating it. The only network destinations are the model
  and search providers the user configures, which receive only the requests
  the user initiates; their own privacy policies apply to those requests.
  No telemetry is collected.
- Uninstall: delete the executable and its folder, or
  `pip uninstall learning-harness` for the PyPI install. Local data lives
  in the data directory shown by `learning-harness doctor` and can be
  deleted with it.


## License

[MIT](LICENSE) © 2026 iamsamyiok

## Write-up & first benchmark

**An agent harness where learning is a proposal, not an event** (https://dev.to/dkdf_ban_3a3cc1a478807d8a/an-agent-harness-where-learning-is-a-proposal-not-an-event-2acb) — the why behind the design,
plus the first paired benchmark (30/30 vs 30/30, a ceiling result, reported honestly).

## Ecosystem (iamsamyiok)

| Project | What it is |
|---|---|
| [agents-chat-cli](https://github.com/iamsamyiok/agents-chat) | Multi-agent group-chat CLI (npm) |
| [freehand-rs](https://github.com/iamsamyiok/freehand-rs) | Rust agent harness with FREEHAND.md conventions |
| [llm-resilience](https://www.npmjs.com/package/llm-resilience) | Zero-dependency LLM resilience layer: classify/retry/circuit-break/AIMD |
| [llm-compactor](https://www.npmjs.com/package/llm-compactor) | Tool-result compactor for long agent contexts |
| [skillhub](https://github.com/iamsamyiok/skillhub) | Curated agent skills collection |

All MIT-licensed, local-first, designed to run on free OpenAI-compatible models.

<!-- 0.15.2: interaction fixes - check-state, code example auto-check, faster simple tasks -->
<!-- 0.15.1: in-UI version update check + one-click update -->
<!-- 0.15.0: scheduled tasks, web.open_page, chat preference learning, progress dashboard, onboarding -->
