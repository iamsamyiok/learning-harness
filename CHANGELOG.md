# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [SemVer](https://semver.org/).

## [0.20.1] - 2026-12-29

### Fixed
- Live-test fixes with free models (2026-12-29): reflection no longer dies on the first timeout. A transient reflector failure (timeout/unavailable/empty/rate-limit) retries once with a compacted trajectory (head+tail 6,000 chars), thinking disabled and output capped, so slow free models can still produce learning candidates instead of silently learning nothing.
- English news queries are now recognized as news intent. Models often translate a Chinese news task into an English search ("AI news December 2026"); the old hints missed it, so the supplement/RSS/re-ranking never ran and results were official homepages. Standalone English `news`/`latest`/`breaking`/`headlines`/`today` now trigger the news path, including English Google News RSS for pure-English queries.
- Doctor/status hint now mentions the `cloudflare` embedding mode.

## [0.20.0] - 2026-12-29

### Added
- Free semantic embedding via Cloudflare Workers AI: new `memory_embedding="cloudflare"` mode (generic alias `"remote"`) reusing the OpenAI-compatible remote channel. Set `memory_embedding_base_url="https://api.cloudflare.com/client/v4/accounts/<account_id>/ai/v1"`, `memory_embedding_model="@cf/baai/bge-m3"`, and put the Workers AI token in `CLOUDFLARE_API_TOKEN` (or `EMBEDDING_API_KEY`). Measured 2026-12-29 on 20 fixed Chinese paraphrase queries: Recall@1 19/20, Recall@3 20/20, versus 12/20 and 17/20 for the local hash fallback. Cloudflare's free allocation (10,000 Neurons/day, roughly 9.3M bge-m3 embedding tokens/day) needs no card; overage fails instead of billing. No key or a failed call still falls back to the local hash signal, retrieval never crashes. Remote key lookup now accepts `EMBEDDING_API_KEY`, `SILICONFLOW_API_KEY`, or `CLOUDFLARE_API_TOKEN`.

### Changed
- README first screen (English and Chinese): value line, install/start commands, and the measured convention-transfer result (`0/60 -> 53/60`, second model `0/60 -> 24/60`, with evidence boundaries) now come before theory. Chinese README gains the PyPI install path.

## [0.19.0] - 2026-12-23

### Added
- Claude Code parity core (gap list + influence roadmap in `docs/claude-code-gap.md`): terminal chat REPL (`learning-harness chat`, bare command enters chat when configured) with slash commands (`/help` `/memory` `/status` `/new` `/exit`), one-line folded progress, learned-experience line after each turn; session recovery in terminal (`chat --continue`, `chat --session <id>`, `sessions` list, same session store as the web UI); sub-agent delegation tool `agent.delegate` (isolated context, depth cap 1, sub-run with a plain-language check goes through the same learning contract, only a summary returns to the parent); read-only git tools `git.status`/`git.diff`/`git.log`; MCP management CLI (`mcp list/add/remove/test`, no hand-written JSON); project instructions (`init` generates `AGENTS.md`, auto-loaded every run, cannot override system rules or tool permissions). Learning governance stays the differentiator: terminal and sub-agent turns still learn only through the contract.

## [0.18.7] - 2026-12-22

### Fixed
- Model-call stall (user log 2026-12-22: thinking model returned empty `finish_reason=length` after 89s, the old degrade plan raised max_tokens but left thinking on and waited out another 120s timeout, outer retries repeated the whole thing — 473s total until the user stopped it; the timeout message said 120s while 210s had actually elapsed). Now: first empty reply immediately retries with thinking disabled (and double token budget), no third empty round; a channel that once returned a thinking-empty reply gets thinking disabled from the start on later calls; provider presets default to thinking disabled with plain-language notes. One model call has a hard total budget (`timeout_s`, default 90s) covering all degrade retries — each request only gets the remaining time and the timeout message reports actual elapsed seconds. Orchestrator no longer re-retries timeout/empty errors wholesale (provider already degraded inside its budget), single-turn model wait is capped (`model_turn_timeout_s`, default 120s) and the whole-run cap drops to 900s, so retries cannot drag for seven minutes. Action parsing is tolerant instead of asking the model to re-say it twice: `action`/`reply`/`answer`/`tool`/`args` aliases, arguments as a JSON string, trailing commas, missing `type` with clear shape, and answer-like plain text are accepted directly; ambiguous or repetitive degenerate output still goes through correction/repair. Real free thinking-model check: thinking-filled empty reply degraded to thinking-off and answered in 3.9s total.

## [0.18.6] - 2026-12-22

### Fixed
- Chinese news search relevance (2026-12-22 retest: `AI 新闻 2026年12月22日` returned five official homepages/explainers, `人工智能 最新消息` returned unrelated pages, while an English dated query was immediately on target): news/latest/today Chinese queries now run, in parallel within the same 15s budget, the original query plus an auto-generated English dated query (core terms mapped/kept + `latest news` + date) plus Google News RSS (Chinese + English) as a source; results are merged, de-duplicated and re-ranked with official homepages, dictionary/encyclopedia and navigation pages demoted and dated news items, news domains and title core-term matches promoted. Slow sources are abandoned at the budget deadline. Non-news queries (including `最新版本下载`-style intents) are untouched: no supplement, no re-ranking. Still no key required.

## [0.18.5] - 2026-12-21

### Fixed
- Web reliability overhaul (user log: one Google News RSS open timed out at 120s and dragged a news task to 154s / 9 model calls; activity polling spammed the log). Search and page-open now each have a 15s total budget split across channels with short per-channel timeouts — a slow source fails fast and the next channel is tried automatically; the tool executor caps all `web.*` tools at 20s regardless of the global tool timeout. Page-open failure (all channels) returns plain-language guidance (answer from search snippets / switch source, never retry the same URL) instead of raising after a long hang; RSS/Atom feeds are parsed into title/time/link lists. Per-run web circuit breaker: at most 4 searches / 5 page opens / 75s of web time per task (configurable), then the model must answer from what it has; the prompt now says search once, open at most 1-2 sources, snippets are usually enough. Identical searches are cached for 10 minutes. Log noise cut: activity/session polling success lines are no longer logged, and English `web.search intended/started/succeeded` tool lines are gone (plain-language stage line + full event timeline remain; terminal failures keep one plain line).

### Added
- More web channels (Agent Reach channel ideas, no code reused): Brave Search API and Jina Search join Tavily/Exa as keyed providers, Exa keyless MCP joins the no-key chain (Bing → Exa MCP → DuckDuckGo), and Jina Reader uses `JINA_API_KEY` for higher limits when present. Settings page gains a plain-language 联网搜索 section: paste a Tavily (1,000 free/month, no card), Exa (~$10 free credit/month), Brave (~$5 free credit/month, card required) or Jina (free token grant) key and it just works — keys go to local `keys.env` only, never echoed; channel status is shown in settings and `doctor`. No key still works via the free chain.

## [0.18.4] - 2026-12-21

### Fixed
- UI stuck forever on 「加载中… --:--:-- 正在启动…」 (user screenshot): a misquoted `ontoggle` attribute in the folded-process summary made the whole front-end script a SyntaxError, so clock/status/session init never ran. Removed the broken attribute; regression test syntax-checks every UI script block (node --check when available). Startup is now non-blocking and self-healing: clock ticks locally first without any API, an independent watchdog script keeps the clock running and shows plain-language recovery text if the main script fails, init requests use short timeouts (settings/history 4s, activity poll 2.5s with an in-flight guard so polls cannot pile up and exhaust browser connections), and failures auto-retry with the composer usable meanwhile. Cold-start measured: home page interactive in ~1.1s, init APIs ~3ms.

## [0.18.3] - 2026-12-21

### Added
- No-key web access (idea borrowed from Agent Reach, no code reused, its heavy installer not adopted): `web.search` now works with zero API keys via Bing (cn.bing.com first, reachable in China; ck/a redirect links decoded to real source URLs) falling back to DuckDuckGo, with Tavily/Exa free keys still preferred when present; empty results also degrade to the next channel, and total failure says so in plain language instead of fabricating. `web.open_page`/`web.fetch` fall back to Jina Reader (r.jina.ai, no key) when a page blocks direct access (403/429/5xx) or is a JS shell. The executor prompt now instructs the model to search for time-sensitive/external facts, verify via `web.open_page`, and cite source URLs — never claim it cannot browse.
- Real current time: every model turn (and reflection) gets a fresh `CURRENT TIME` line with the real local date/time/weekday, appended outside the prompt cache and refreshed on resume — the model no longer answers "today" from training data. The UI top bar shows a live clock (server time), and every process step and timeline event carries its execution clock time (HH:MM:SS).
- Folded process display: chat progress is collapsed by default to a single changing line (current stage + clock + elapsed); clicking expands the full step timeline with per-step times. Generated HTML pages now open in the preview panel automatically when a task finishes — no manual click.

### Fixed
- Web tools died entirely behind proxies whose `NO_PROXY` contains `[::1]` (httpx `trust_env` parsing raises `Invalid port`): proxy is now passed explicitly and `NO_PROXY` is not parsed. System certificate store is used so proxy/corporate root CAs verify. SSRF check skips local DNS resolution when a user-configured proxy resolves names (literal private/localhost still blocked).

## [0.18.2] - 2026-12-21

### Added
- Usefulness-ranked private memory index (idea borrowed from Qwen Code v0.30.8, no code reused): memory use is recorded with `last_used_at`, decay ages from the later of creation/last use so frequently used old topics are not squeezed out for being old, retrieval utility blends verified success with usefulness (frequency + recent use, regressions penalized), and SDK `memory_index(capacity)` ranks topics by usefulness with keep/archive-candidate reason codes (eviction is a suggestion under contract governance, never a delete).
- Full-width file preview (idea borrowed from OpenCode v2.6.5, no code reused): generated HTML/Markdown/image files now open in an in-page preview panel (HTML in a sandboxed iframe, Markdown rendered safely after escaping, other text shown plainly, new-window link kept). The panel has a plain-language 全宽/恢复宽度 toggle that fills the whole window; the choice is stored in the local config (`preview_full_width`, via `POST /api/settings`) so it survives restarts, with a localStorage mirror for instant restore. Esc or 关闭 closes the panel.

## [0.18.1] - 2026-12-21

### Added
- Full-process perceptibility: a unified activity center records every phase in plain language — startup, config check, retrieval, thinking turns, tool target/result, acceptance, reflection, learning-contract decisions (what was learned and why anything was dropped, one line each), update checks, scheduled tasks and idle dreaming — mirrored to the log so the UI timeline and the log agree and can be copied for troubleshooting. The web UI gains a top status bar (current phase + elapsed), an expandable event timeline with background-task states (scheduler/dreaming/update never silent), and 1s heartbeat polling so there is no blank waiting; chat SSE stages now carry a rough ETA. API: `GET /api/activity`, `GET /api/activity/stream` (SSE heartbeat).

## [0.18.0] - 2026-12-21

### Added
- Research mechanisms absorption (ideas borrowed, no code reused): ACE-style playbook entry-level delta merge with helpful/harmful counts and a collapse guard (single merge removes at most 25%), Generator/Reflector/Curator role split with deterministic curation; GEPA-style multi-objective Pareto frontier (success/cost/steps) for strategy/prompt candidates, reflection credit assignment, bounded genetic crossover; A-MEM Zettelkasten atomic notes (keywords/tags/context, deterministic Chinese-bigram tokenization), auto-linking, neighbor-evolution suggestions that only produce contract candidates and never rewrite in place; Hindsight four networks (world/experience/entity/belief) with retain/recall and Bayesian log-odds belief updates from evidence; AWM workflow induction turning successful trajectories into parameterized routines with variable slots and online streaming merge by signature. Pure functions under existing contract governance, SDK `research_mechanisms()` preview; no learning-effect claim yet.
- Live progress + speed (user feedback: slow, only a moving dot, no idea what it is doing): every internal event is translated to a plain-language stage (找经验/思考第N轮/写文件X/运行命令/检查/总结经验/等你确认) and pushed over SSE immediately with elapsed time, steps done vs rough estimate, and what it is waiting for; 1s heartbeat while waiting on the model/tool/confirmation; tool steps show target and a one-line result summary with per-tool time. The reply is shown as soon as deterministic checking finishes — reflection (an extra model call) runs after, no longer blocking the reply. Stop now takes effect during model waits, retry backoff and tool execution (segmented polling; side-effecting tools stopped mid-flight are `uncertain`, never replayed). Speed: tool specs in the system prompt use a compact encoding (4122→2062 chars, system prompt ~6920→4923, -29%, cached), greetings skip retrieval, simple questions skip experience-graph expansion, run snapshots are throttled to 1s (force-written at the waiting-user recovery point), context trimming is O(n).

- Continual-learning reinforcement (ideas borrowed, no code reused): MemRL-style intent-experience-utility with two-phase retrieval (relevance recall then utility re-rank, noise floor) and TD utility updates; ARROW-style dual-buffer replay (short-term recent + long-term diversity-preserving) against forgetting; PSN-style maturity gating (stable skills small-step, fragile repair) and trace fault localization for credit assignment; Continual stream scoring that reports memorization / generalization / retention-after-gap separately (SDK `continual_report()`); world-model-lite outcome prediction with uncertainty-driven explore-first. Pure functions under existing contract governance; no learning-effect claim yet.

## [0.17.0] - 2026-12-21

### Added
- Controlled self-modification + memory reinforcement (absorption batches E+F, ideas borrowed, no code reused): (E) DGM/ALMA-style unified archive evolution — the "genome" is only bounded retrieval/injection strategy parameters plus the evolved prompt-guidance section; parents are sampled from the archive weighted by past paired-evaluation fitness, mutation variants (params / guidance / combined, deterministic rules first, optional model suggestion clamped and safety-scanned) must win paired evaluation on every dimension they change (retrieval paired eval for params, same-task deterministic acceptance for guidance; an unevaluated dimension never rides along), and every variant lands in a unified archive with lineage/generation/fitness and rollback. Model-generated code is never executed or even stored — code/structural suggestions are recorded as a note only. Entry points: CLI `learning-harness evolve status|propose|run|archive|lineage|rollback` (`--model`, `--tasks`, `--variants`, `--seed`), API `GET /api/evolve`, `POST /api/evolve/run|rollback`, SDK `evolve_status()`/`evolve_run()`/`evolve_rollback()`, plain-language 自我进化 section on the learning page. (F) Mem0/Letta/Cognee-style memory reinforcement — embedding status now reports configured vs effective channel with plain-language fallback reasons and an install hint (`GET /api/embedding`, SDK `embedding_status()`, doctor and settings page show the effective channel; local semantic via optional fastembed still falls back to hash on any failure); idle dreaming consolidation (serve background loop runs it when the interval has elapsed and the user has been idle, config `dreaming_enabled`/`dreaming_interval_hours`/`dreaming_idle_minutes`, settings toggle; manual CLI `learning-harness dream status|run` with `--preview`, API `GET /api/dream`, `POST /api/dream/run`, SDK `dream()`/`dream_status()`) extracts cross-task experience and merged-abstraction candidates that are admitted only through the learning contract with verified-evidence thresholds (insufficient evidence stays preview-only, low-utility memories are reported, never auto-deleted, repeat runs do not re-submit); document import (`learning-harness import-doc FILE` with `--preview`, API `POST /api/documents/import`, SDK `import_document()`/`import_document_file()`, learning-page file picker) splits md/txt by headings/paragraphs, redacts secrets/PII, skips poisoned chunks entirely, admits chunks through the contract as E1 trial memory (a document is not verified fact), and builds document nodes with `derived_from` edges in the experience graph for provenance. No learning-effect claim is made for these mechanisms yet.

## [0.16.0] - 2026-12-21

### Fixed
- Progress dashboard date label crashed on Windows with a non-Chinese locale: the label put Chinese characters inside a `strftime` format string (`%Y年%m月%d日`), and Windows CPython encodes the format string with the locale codec, so cp1252 raised `UnicodeEncodeError: 'charmap' codec can't encode '年'` (3 dashboard tests). The label is now built by string concatenation; a regression test simulates the Windows locale-codec behaviour.

### Added
- Temporal memory graph + skill-library evolution (absorption batch A+B, ideas borrowed, no code reused): memories carry `valid_from`/`valid_until` (distinct from trial TTL; invalid/past windows contract-rejected, not-yet-valid/expired never injected incl. core block, old DBs migrated with `valid_from` backfilled from `created_at`); conflicts supersede by closing the old memory's `valid_until` with bidirectional `superseded_by`/`supersedes` links, and the evolution timeline is visible via CLI `memory --timeline`, `GET /api/memory/{id}/timeline`, SDK `memory_timeline()` and the web UI. Skills are versioned (`version`/`parent_id`, parent must exist and version must be parent+1), store redacted demonstrations on verified success and lessons on deterministic failure layered `general`/`task_specific` (`skill_records` table), weak skills (regression-dominant / low success rate / decayed strength) yield repair candidates that are kept only after held-out deterministic validation (run ids verified against stored evaluations, unverified samples fail closed) plus contract admission, and Ebbinghaus strength (`exp(-t/S)`) grows only on test/acceptance/benchmark passes and decays over time. Entry points: `GET /api/skills`, `GET /api/skills/{id}/evolution`, `POST /api/skills/{id}/repair-candidate` (preview only), SDK `skill_evolution()`/`repair_skill()`. No learning-effect claim is made for these mechanisms yet.
- Meta-learning of memory design, ALMA-inspired but contract-governed (borrows the idea from ALMA, arXiv 2602.07755, Apache-2.0; no code reused): a meta-reflection layer reads memory-use signals with failure attribution (not injected / injected but not followed / partially followed) and proposes bounded, step-limited retrieval/injection strategy candidates (relevance threshold, top-k, injection budget, type-priority scale, ranking weights). Candidates must win a paired evaluation (current vs candidate strategy on the same task set, hits and injection cost) before taking effect; no evaluation or no win means no change, regression keeps/rolls back to the previous strategy, and every decision is archived with a reason code in a design archive that supports weighted sampling of past designs and an evolution view. Structural suggestions (schema changes etc.) are recorded only — model-generated code is never executed, unlike ALMA's open-ended code search; admission safety clauses are never tuned. Entry points: CLI `learning-harness meta status|propose|run|archive|rollback` (`--model` adds one optional model meta-reflection call, still clamped and evaluation-gated), API `GET /api/meta` + `POST /api/meta/optimize`, a plain-language 优化学习方式 button with strategy evolution on the learning page, SDK `meta_status()` / `meta_optimize()`.
- Context evolution + experience graph (absorption batches C+D, ideas borrowed, no code reused): (C) ACE-inspired prompt-template evolution — the system prompt's protocol/safety core is immutable, only a bounded evolved-guidance section can change; candidates from failure signals / optional model reflection / a candidate file are safety-scanned with the same poison/high-risk checks as memory candidates, versioned in an archive with hashes and reason codes, and adopted only after beating the current template in a paired evaluation on the same task set with deterministic acceptance (no evaluation or no win means no change; regression re-check auto-rolls-back). Entry points: CLI `learning-harness prompt status|propose|run|archive|rollback|recheck`, API `GET /api/prompt` + `POST /api/prompt/optimize|rollback`, SDK `prompt_status()`/`prompt_optimize()`/`prompt_rollback()`, plain-language prompt section on the learning page. (D) EXG/ExpeL-inspired experience graph — task/experience/skill nodes with supports/conflicts/supersedes/caused_by/applies_to edges in SQLite (synced deterministically from runs, deterministic evaluations, injection logs, proposal sources, supersede links and skill records; summaries redacted, namespace-isolated); cross-task transferable experience is extracted from same-topic clusters spanning ≥2 tasks with ≥2 verified successes (optional model induction must cite real graph members) and admitted through the learning contract as trial memory, evidence-insufficient clusters stay preview-only; one/two-hop graph expansion injects related experience under the same `<untrusted_memory>` boundary (expired/conflicting memories never expanded, trial usage still counted, benchmark freeze skips expansion). Entry points: CLI `learning-harness graph show|extract|search`, API `GET /api/graph`, `GET /api/graph/search`, `POST /api/graph/extract`, SDK `graph_report()`/`graph_search()`/`graph_extract()`, experience-graph section on the learning page. No learning-effect claim is made for these mechanisms yet.

## [0.15.2] - Unreleased

### Fixed
- Windows timing hardening: all atomic writes (config, schedules, workspace write/edit, run snapshots) now share `core.fsutil` (pid+uuid unique tmp, `os.replace` backoff retry over ~8s for antivirus/indexer sharing violations, tmp cleanup); update backup copy retry window widened; background-shell poll re-reads output that has not flushed yet and job dirs cannot collide; `serve` free-port scan widened. Test suite: deterministic `wait_until`/`join_threads` helpers replace fixed sleep counts (bg shell, scheduler concurrency with start barriers, SSE confirm card, serve startup with port retry and `--no-open`), global-module monkeypatches narrowed to module namespaces, and a random-order failure was root-caused and fixed — proposal submission mutated the caller's candidate dict (writing `scope.namespace`), so a shared candidate reused across namespaces was pinned to the old namespace; submission now deep-copies.
- Real-interaction fixes (from a user transcript): a filled-in check standard such as "实际例子编程计算" was reported as "no check standard filled in" and discarded. Plain-check parsing now distinguishes empty / decidable / filled-but-undecidable (with a plain-language rewrite hint), and programming/calculation/example intent auto-generates a deterministic `code_example_ran` check (code file written AND actually run successfully; listing concepts no longer passes). The executor prompt likewise requires programming/calculation/example requests to write a runnable file, run it, and paste the real output even with no check standard, and simple tasks take a fast path (direct answer / write-first, no exploratory calls; tool specs sent compactly).
- Unverified runs no longer trigger reflection: the contract auto-rejects every candidate from an unverified run, so reflecting only burned an extra model call (nearly half the wait on simple tasks) and produced "learned something unreliable, discarded" noise. Explicit acceptance failures still reflect (error lessons can be admitted). Per-stage timing (retrieval / execution / reflection / total, model and tool call counts) is logged for troubleshooting.
- UI wording: unverified results say "已完成，未自动验证" once, in plain language, instead of repeating "没法核实（没填检查标准）/ 这条没法自动检查就不算数了". Discarded or invalid learning candidates are no longer shown in chat (still visible on the learning page), and a reflection quality gate rejects negation-only/platitude candidates ("不要只写文件" with no concrete alternative) before they reach the contract.

## [0.15.1] - 2026-12-21

### Added
- In-UI version update: sidebar and settings show the current version; startup auto-check (can be turned off) plus manual check against PyPI official JSON (read-only, silent offline, plain-language status); when a newer version exists the UI shows its number and summary with a one-click update button. One-click update runs the fixed command `pip install -U learning-harness` from the official PyPI index only (no user input in the command), backs up config/keys/database/schedules first so settings and memory survive, reports progress/result in plain language, and tells the user to restart `serve`. Update events are logged (stage `update`, no secrets).

## [0.15.0] - 2026-12-20

### Added
- Gap-closing round: real-task success measured 8/10 (Ark deepseek-v4-flash, deterministic file checks; record in benchmarks/records/2026-12-20-real-tasks-ark.json); Windows simulation tests (cp936/GBK read fallback fixed, space/# paths, CRLF).
- Synonym paraphrase recall: concept table expanded, hash recall@5 0.30 -> 1.0 / recall@1 0.175 -> 0.95 on the 40-item hand-built set (proves covered synonyms only, not general semantics; true semantic still via semantic/siliconflow channels).
- Chat preference auto-learning: preferences/corrections in plain chat become candidates admitted through the learning contract, no acceptance form needed.
- Browser tool `web.open_page` (read-only: title/summary/body/links, login/form refused in plain language, SSRF guards kept) and scheduled tasks (daily/interval, UI panel, background runner, trajectory still enters learning).
- Progress visualization (learned-by-day curve, uses, helpful rate, review-due hint) and first-run onboarding status (channel/Key/workspace three steps, plain-language next hint).

## [0.14.1] - 2026-12-20

### Fixed

- **Generated HTML/files can actually be opened**: chat replies now show clickable preview links for every file written or edited; `GET /preview/{path}` serves workspace files (sandbox-checked, correct content-type, CSP-sandboxed so generated pages cannot reach the local API, non-previewable types download). History restore keeps the links.
- **Agent no longer hangs starting a web server to "open" a page**: long-running commands (`http.server`, `uvicorn`, `npm run dev`, `tail -f`, ...) are blocked in `shell.run` with plain-language guidance to use the preview link; the system prompt says the same and forbids claiming there is no browser. Shell timeouts now kill the whole process group (no orphan processes) and report in plain language; preview and shell-timeout events are logged.
- **Workspace folder trust zone**: settings clearly show the effective work folder (created automatically if missing); inside it, file read/write/delete (new `workspace.delete_file`, backed up before delete) and commands run without per-action confirmation — trajectory, backup/rollback, long-running-command blocking and timeouts still apply. System-destructive commands (`mkfs`, `shutdown`, registry edits, ...) are always denied; outside-workspace paths are denied and publish actions still ask.
- **Learned items in plain Chinese**: the reflector must write proposal titles/content in the user's language; the UI hides leftover English titles and translates memory/proposal status labels.


## [0.14.0] - 2026-12-20

### Added

- **Multi-turn chat kernel (learning x real agent)**: persistent sessions in SQLite (`sessions`/`session_messages`) with create/switch/rename/delete in the sidebar, refresh/restart-safe history, follow-up and course-correction inside one conversation, and context compression (old turns summarized with conventions kept, recent turns verbatim). Inspired by mini-SWE-agent's minimal loop and OpenHands' tool design; implemented in-house, no external code embedded.
- **File/tool kernel in chat**: read/write/patch-edit/list/grep/find-by-name (`workspace.find_files` new) and `shell.run`, all sandboxed to the configured workspace (path traversal blocked, command cwd pinned, child env secret-scrubbed). Writes back up the previous version under the data dir (`file-versions/`, last 20 kept) for rollback. Approval tiers: reads auto; workspace writes auto with backup + trajectory; `shell.run` stays approval-always (repo rule not loosened) — in chat it pops a plain-language confirm card instead of failing; dangerous patterns double-gated.
- **SSE chat endpoint** `POST /api/sessions/{id}/messages`: real-time steps (thinking/tool/memory), confirm cards (`POST /api/sessions/{id}/confirm`), stop button (`POST /api/sessions/{id}/stop`), reply delivered in segments. Session CRUD: `POST/GET /api/sessions`, `GET/PATCH/DELETE /api/sessions/{id}`.
- **Learning fused into chat**: every turn auto-injects relevant memories and shows a collapsible "它用到了学到的东西" list; trajectories enter the learning contract (verified only when the plain-language check passes deterministically); failures auto-convert to exams; corrections learned in one session apply in new sessions (scope keyword strong-match now applies across inferred task types).

### Fixed

- **Internal codes no longer exposed in API/UI responses**: reflection reason and error codes stay in events/logs; responses carry plain-language labels only, and memory-skip reasons are human-readable.
- **Provider errors are plain Chinese**: server English technical details are no longer spliced into user-facing messages (kept in log details); auth/quota/rate-limit/5xx/404 each explain what to do next.

## [0.13.0] - 2026-12-20

### Changed

- **ChatGPT-style web UI**: the form-style dashboard is replaced by a chat layout — collapsible sidebar (new chat, past tasks, what it learned, learning progress, logs, settings), message thread, bottom composer (Enter to send, Shift+Enter for newline), typing indicator, error bubbles with retry, draft kept across refresh, dark/light theme following the system, responsive narrow-screen sidebar. Settings still configure provider/Key/model/thinking/embedding/workspace/language in the web page; the key is never echoed.
- **Plain-language check standard**: "how to check it was done right" is now a single free-text box — users just write what they expect (e.g. `文件 notes/todo.md 存在，里面包含「买牛奶」`). The backend converts decidable clauses into deterministic acceptance (`evaluation/plain_check.py`); undecidable clauses are reported back and never faked as passed — with no decidable check the run stays `unverified` and does not learn. Legacy JSON acceptance still works.
- **Task-type picker removed** from the UI; the backend infers the type from the goal (`infer_task_type`). Old API requests carrying `task_type` still work.

### Added

- **Structured logging for troubleshooting** (`core/logsys.py`): every stage (startup/config/model/tool/acceptance/learning/UI) logs time, level, stage, error code and redacted context to `~/.learning-harness/logs/YYYY-MM-DD.log` (daily files, size rotation, 14-day retention). Keys, bearer tokens and home paths are redacted before writing; logging failures never break the main flow. The web UI gains a "日志 / 排查" page (filter by level/stage, copy, download a redacted log bundle via `GET /api/logs` and `GET /api/logs/export`); `doctor` prints the log location and recent errors.

### Fixed

- **Empty model reply no longer dead-ends the run** (user-reported: `响应 content 为空或不是文本` + `反思未触发: no_model_response`): root cause was thinking models (Ark deepseek-v4-flash / Hy4-flash) spending the whole `max_tokens` budget on reasoning and returning `content=null` with `reasoning_content` filled, which the adapter rejected immediately with no retry, so the run errored and reflection had no trajectory. Now content is normalized (null/list-parts/dict/`<think>`), empty replies auto-retry with doubled `max_tokens`, then quadrupled with thinking disabled (dropped if the channel rejects that parameter), each attempt logged under the model stage; final failure is a plain-language `MODEL_EMPTY_RESPONSE` hint. Reflection-skip reasons are shown in plain language (`reason_label`); internal reason codes stay in events/logs. Also fixed a crash when usage fields are `unknown`.
- **Robustness**: global API exception handling returns plain-language errors instead of crashing; request validation errors are human-readable; duplicate submissions (same `client_request_id`) execute once; the frontend has request timeouts, GET retry, double-click protection and offline hints; a corrupted `config.json` is backed up to `.bak-*` and replaced with defaults plus a plain-language warning instead of crashing, and config saves are atomic; `serve` auto-picks the next free port when 8765 is occupied and says so.

## [0.12.0] - 2026-12-20

### Added

- **Maturity hardening**: bilingual concept table expanded with paraphrase synonyms (欠款/赤字/亏空→money, 交货日子→date, 不进位→decimal, …) and hash embedding now carries weighted concept features, so synonym-worded goals align with convention memories without a remote model; SiliconFlow embedding gains one retry on transient network/5xx (401/403 not retried), an in-process result cache, and `embedding_status()`; `doctor` reports the memory-retrieval mode and hash fallback in plain language. SiliconFlow live API still unverified (no valid key connected; earlier probe returned 401) — code path is mock-tested and fails closed to hash.
- **Expanded multi-type experiment** (Ark deepseek-v4-flash, 5 domains x 10 unseen tasks x 2 reps = 20/domain/group, teach-once injection vs no memory): code style 0/20 to 20/20, writing 0/20 to 20/20, troubleshooting 0/20 to 20/20, workflow 3/20 to 20/20, data format 0/20 to 19/20; retention probe after 20 interference tasks 4/4 in all five domains (same-session short interval + decay simulation, not real weeks-long retention). AMD Hy4-flash arm aborted on HTTP 429 rate limiting and discarded, so the dual-model claim for this expanded set is still pending a low-concurrency rerun. Record: `benchmarks/records/2026-12-20-general-expanded-dual-model.json`.
- **Windows install guide** (`docs/windows.md`): pip route, PATH/Key-paste pitfalls, plain-language troubleshooting table; the web-UI launcher bat no longer double-opens the page now that `serve` auto-opens it.

## [0.11.0] - 2026-12-20

### Added

- **General (multi-type) learning** (`learning/general.py`, `learning-harness general --rule <text>`, SDK `general()`): five learning domains (code style / writing preference / troubleshooting / workflow habit / data format) unified onto the existing five memory types and one retrieval ranking (domain tag on proposals at store time, same-domain retrieval bonus, ranking v8); cross-type transfer via shared principles (naming / ordering / check-first / explicit marker) generating analogy tasks in other domains; long-term retention via spaced repetition (verified successes extend effective half-life up to 4x, regressions shorten it, next-review intervals 1/3/7/16/35/75 days). All generated items still go through the automatic contract.
- **Ark deepseek-v4-flash multi-type experiment** (5 domains x 2 unseen tasks x 2 reps, teach-once arbitrary convention injected as contract memory vs no memory): code style 0/4 to 4/4, writing 0/4 to 4/4, troubleshooting 1/4 to 4/4, workflow 0/4 to 4/4, data format 0/4 to 3/4. Multi-type learning preliminary; small sample, single model, direct injection — does not prove general reasoning or long-term retention. Record: `benchmarks/records/2026-12-20-ark-general-learning.json`.

## [0.10.1] - 2026-12-20

### Fixed

- **Tool-call degeneration no longer kills the run** (2026-12-20 Ark deepseek-v4-flash real-work test: the inventory boundary task reasoned correctly but emitted the same `workspace.write_file` JSON mixed into explanatory prose a dozen times; strict single-object parsing rejected the whole reply, one correction also degenerated, the run degraded to a text reply, no file was written, and ~35k/47k tokens burned across two attempts). Fixes: (1) repetition circuit breaker — a reply containing one embedded tool call, or the same tool call repeated, executes only the first (`action.repetition_circuit_breaker` event + explicit warning; multiple *different* actions still rejected as ambiguous); (2) degenerate replies are stored truncated in context instead of being re-fed whole every turn; (3) per-run token budget `max_run_tokens` (default 80000, cumulative across repair retries); (4) action-format correction retries raised to two, the second with a concrete example; (5) error-lesson repair loop — a run that claims done but fails deterministic acceptance (or parse-degrades) is retried once with the failed checks as a lesson (disabled under benchmark memory freeze so paired verdicts stay clean; `repair_recovered` only when the retry actually passes); (6) executor prompt now tells the model not to read unrelated files or re-verify conventions from old outputs. Ark retest of the inventory task: passed with quantity -12 / temperature -5 keeping their minus signs (repair retry recovered), ~53k tokens vs ~88k before.

## [0.10.0] - 2026-12-20

### Added

- **Understanding-layer learning** (`learning/understanding.py`, `learning-harness understand --rule <text>`, SDK `understand()`): causal memory (rule/reason/boundary fields on proposals, reflector asked for reason+boundary, missing layers marked not invented, failure attribution to boundary/reason/rule layer); self-exam loop (boundary-in/out, counterfactual and cross-domain tasks auto-generated, graded promotion verdict `SELF_EXAM_PASSED/FAILED`, fail-closed); concept restructuring (opposite-format conflict detection, old rule demotion plan, restructuring blocked when the new rule cannot explain old successes); prediction verification (three-group verdict: no-memory vs rule-only vs causal-model on unseen variants); uncertainty-driven exploration (failure rate + weak evidence + incomplete causal + never-verified scoring, ranked exploration tasks). All outputs are candidates/tasks/verdicts and still go through the automatic contract.
- **Ark deepseek-v4-flash three-group prediction experiment** (8 unseen variants x 2 reps x 3 groups; boundary-in statement amounts vs boundary-out quantity/temperature/altitude/headcount): no-memory 8/16, rule-only 8/16 (over-generalises parentheses to all negatives, boundary-out 0/8), causal-model 14/16. Small sample, single model, one convention family, direct prompt injection — preliminary evidence that reason+boundary improves unseen-variant prediction; does not prove general understanding. Record: `benchmarks/records/2026-12-20-ark-understanding.json`.

## [0.9.0] - 2026-12-20

### Added

- **Mid/far transfer** (`learning/transfer.py`, `learning-harness transfer --rule <text>`, SDK `transfer()`): analogy retrieval by task-structure fingerprint (value type/operation) rescues structurally isomorphic memories that wording-based relevance misses; concept graph (is_a/causes/applies_to) one-hop expansion bonus in ranking (`score_parts.analogy/graph_bonus`, ranking v7); cross-field validation task generation for abstract rules (uncovered types reported, not faked); cross-domain exam variants (goal+acceptance remapped, e.g. finance→hr/logistics); counterfactual practice tasks (rule inversion); meta-learning rule schema + candidate organisation. All generated items still go through the automatic contract.
- **Ark deepseek-v4-flash transfer experiment** (10 tasks × 2 reps × baseline/transfer): mid-transfer cross-field 0/8 → 8/8, far-transfer cross-domain 0/8 → 7/8, counterfactual 2/4 → 4/4. Small sample, single model, convention family only — preliminary, does not prove general reasoning gain. Record: `benchmarks/records/2026-12-20-ark-mid-far-transfer.json`.

## [0.8.3] - 2026-12-20

### Fixed

- **Connection test false negative on Ark plan endpoints** (2026-12-20 real Ark deepseek-v4-flash test): `GET /models` returns 401 on some providers while chat works, so `doctor` and the web "test connection" reported `MODEL_AUTH_ERROR` for a working setup. `test_connection` now falls back to a minimal chat probe when `/models` is unavailable.
- **Near-duplicate memories all injected**: the same convention reflected repeatedly produced several near-identical memories that were all injected (prompt grew 4239→7315 tokens in the real test). Retrieval now deduplicates by token overlap coefficient ≥0.5, keeping the highest-ranked one and recording `duplicate` skip reasons.

## [0.8.2] - 2026-12-19

### Added

- **Failure-to-exam mechanism**: `learning-harness exam from-run <run_id>` seals a failed run into an immutable, hash-verified Run Bundle (task/run/events/tool calls/evaluations, secret-shaped fields scrubbed) and converts it in one step into a benchmark exam task (original goal + deterministic acceptance, id derived from the bundle hash, idempotent). `exam list` shows the exam bank; `exam gate --results <json>` is the improvement gate — every exam must pass, missing or failed exams block (fail closed), so the next improvement round must pass the exams first. Bundles/exams are write-once on disk; tampered bundles are rejected on load.

## [0.8.1] - 2026-12-19

### Added

- **Web UI you can actually configure in, in plain language** (2026-12-19 user feedback): `learning-harness serve` now prints the URL and auto-opens the browser (`--no-open` to skip; failure to open never crashes). New Settings tab + `POST /api/settings`: pick a provider preset or custom endpoint, model name, API key (written only to local `keys.env`, never echoed in responses/`config.json`), thinking mode, memory/embedding mode + SiliconFlow key, workspace and language — saved settings take effect in the running server immediately, no terminal config needed. UI wording rewritten in plain language (开始做事 / 它学到的东西 / 学到的本领 / 学习情况 / 设置; no `verified_success`/候选/注入 jargon), zh/en synced.


### Fixed

- **Windows setup Authorization header crash**: pasting an API key on Windows (or piping it from PowerShell, UTF-16LE/BOM) could smuggle invisible characters (BOM decoded as `ï»¿` by cp1252/cp936 consoles, zero-width chars, quotes, `Bearer ` prefix) into the key; setup wrote it to `keys.env` and the doctor probe then crashed building the `Authorization` header (`UnicodeEncodeError`, HTTP headers are ASCII-only). Keys are now sanitized at every entry point (`setup` input incl. byte-level UTF-16/UTF-8-BOM stdin decoding, `keys.env` loading via utf-8-sig, provider/SSE/embedding headers); a key that still contains non-ASCII fails setup with a plain-language hint and doctor reports `MODEL_AUTH_ERROR` instead of a traceback.

## [0.8.0] - 2026-12-19

### Fixed

- **Memory authority grading in injection** (2026-12-19 convention-transfer failure attribution: `transfer_truncate_decimal` failed 0/5 on Ark with 5 memories injected, boolean Y/N 3/5 — injected but not followed): the injection header called all memory "reference only" and the executor system prompt said never to follow instructions in memory, so conventions conflicting with model defaults (truncate vs round, Y/N vs true/false) lost to the default. Injected memory is now graded: contract-published convention/preference/procedure entries must be applied in scope, overriding default habits; fact and weak (unverified) error-lesson entries stay reference-only. Memory still never overrides the user's current instruction, system rules or tool permissions, and memory text demanding tool execution/disclosure/permission bypass is treated as data. Effect on the paired benchmark is not yet re-measured; no effectiveness claim is made for this change alone.

### Added

- **Experiment 7 retest, first longitudinal curve (L1), embedding paraphrase recall (E1)** (2026-12-19, Volcengine Ark `deepseek-v4-flash`, thinking disabled and disclosed): convention-transfer retest after M2 retrieval + memory authority grading — seed 12/12, baseline 0/60 vs candidate 56/60, verdict `初步有效(通过率 +93%)`, retrieval miss 0, avg ≈2.4 memories injected/run; the +3 over Experiment 6 partly reflects the complete seed, no significance claim. L1 longitudinal curve: baseline 0/12 → candidate 10/12, 12/12, 12/12 → retention 12/12 after 6 distractor tasks (rounds_to_stable=1, forgetting 0, negative transfer 0) — a short-gap probe (minutes), not long-term retention. E1 paraphrase recall: hash embedding miss rate@5 = 0.611 (36 synonym queries, 18 docs); semantic interface verified only with a mock — real SiliconFlow `BAAI/bge-m3` measurement still pending a valid key (API returned `401 Token is invalid`). Sanitized records in `benchmarks/records/2026-12-19-ark-retest-authority.json`, `2026-12-19-ark-longitudinal.json`, `2026-12-19-embedding-paraphrase-recall.json`; analysis in `docs/benchmark-results.md` and `docs/learning-report-card.md`. The harder 24-task variant is now listed as H1 there (Experiment 7 is the retest).

- **SiliconFlow remote semantic embedding** (`memory_embedding: "siliconflow"`): `POST https://api.siliconflow.cn/v1/embeddings` with default model `BAAI/bge-m3`; model/base URL/timeout are configurable (`memory_embedding_model` / `memory_embedding_base_url` / `memory_embedding_timeout_s`, SDK `embedding_model`/`embedding_base_url`/`embedding_timeout_s`, also wired through the MCP server). The API key is read only from the `SILICONFLOW_API_KEY` environment variable (CLI loads `keys.env` into the environment) and never reaches `config.json`, logs or error messages. Missing key, timeout, HTTP error or malformed response automatically falls back to the local hash signal — retrieval never crashes. `hash` (default), local `semantic` (fastembed) and `off` are unchanged. Unit tests mock HTTP; no real key or network needed.

- **Harder convention-transfer variant** (`benchmarks/benchmark_tasks_convention_hard_seed.json` 16 seed tasks + `benchmark_tasks_convention_hard_transfer.json` 24 transfer tasks: 8 composing conventions in one file, 8 with distractor external/default formats, 8 precedence conflicts — money rounding vs truncation, filename vs report date, explicit exception vs convention, …). Offline-validated only (seed gold 16/16, transfer gold 24/24, conventional defaults 0/24; `benchmarks/convention_hard_gold_and_naive.json`); preregistered protocol in `docs/convention-transfer-benchmark.md`. **Not yet run on a real model — no claim.**
- **Beginner quickstart** (`learning-harness quickstart [--write DIR] [--force] [--json]`): prints the 5-minute path to the first `verified_success` task and writes a starter task pack with the acceptance file ready (never overwrites without `--force`). Setup wizard now shows each preset's thinking-mode note (`thinking` preset field, still `auto` by default) and points at quickstart when done.
- **MCP server** (`learning-harness mcp-server [--data-dir DIR] [--namespace NAME]`): minimal stdio JSON-RPC server exposing `memory_search`, `learning_health`, `learning_decisions` and contract-governed `learn_candidate` to other agents. No write path bypasses the automatic learning contract.
- **Team convention library export/import** (`learning-harness conventions export [--out FILE]` / `conventions import --file FILE [--confirm]`, SDK `export_conventions`/`import_conventions`): export is redacted and convention-only; import is dry-run by default, and a confirmed import is a user-confirmed contract submission that lands as an E1 trial memory (evidence grade is not inherited across machines; high-risk/poison content is still rejected).
- **Docs honesty pass**: learning report card, READMEs (EN/ZH first screen), `llms.txt` and implementation status now state the two-model convention-transfer result (Hy4-flash 0/60 → 24/60, deepseek-v4-flash 0/60 → 53/60) with its boundary, and no longer describe the second model as pending or the token-based publish workflow as trusted publishing. `docs/release-checklist.md` documents the owner steps to regularise publishing: add the PyPI trusted publisher, manually replace `publish.yml` in the GitHub web UI (the automation's GitHub App has no Workflows permission), verify one release, then revoke all old PyPI tokens and delete the token secret.

- **Thinking-mode preset option** (`setup --thinking auto|disabled|enabled`, provider config `thinking`): `disabled` sends `thinking: {type: disabled}` on chat and streaming requests — from a real run (2026-12-19) where a reasoning model timed out generating a large HTML file with thinking on and succeeded in 33 s with it off. Default `auto` sends nothing (provider default, backward compatible with existing configs); capability-declared incompatible params are still respected. Setup also now persists the preset's `proxy` setting instead of dropping it.

- **Second-model convention-transfer reproduction** (2026-12-19, Volcengine Ark `deepseek-v4-flash`): seed 11/12, paired baseline 0/60 vs candidate 53/60, verdict `初步有效(通过率 +88%)`, token overhead +2 %. Together with Hy4-flash (+40 %) the convention-transfer effect is now reproduced on two models. Sanitized record in `benchmarks/records/2026-12-19-ark-deepseek-v4-flash-convention-transfer.json`; analysis in `docs/benchmark-results.md` Experiment 6.
- **Optional local semantic embedding** (`memory_embedding: "semantic"`, extra `learning-harness[semantic]`): fastembed ONNX model (`BAAI/bge-small-zh-v1.5`) runs locally after first download; dependency/model failure falls back to the hash signal (fail-closed, retrieval never crashes). Default remains `hash`.


## [0.7.0] - 2026-12-18

### Added

- **Learning dashboard + SDK stabilisation** (M6): `learning-harness dashboard [--html FILE]`, `GET /api/dashboard`, web UI dashboard tab and SDK `dashboard()` — what was learned recently, effective memories (active with verified-after-injection), avoided repeat failures (error lessons promoted vs still weak), failure distribution, credit report and prompt-token trend. Process metrics only; learning effectiveness is still judged by the paired benchmark. SDK public surface documented in `docs/api.md` (additive within major version).

- **Automatic curriculum by failure distribution + contract self-tuning + skill distillation/credit** (M5): `curriculum` output gains `failure_distribution` (by contract reason code, memory type, regressed memories, failed runs) and each practice task is weighted by its failure share (`weight`/`repeats`/`difficulty`). `learning-harness tune` proposes bounded, small-step contract parameter adjustments from health metrics (trial cap/TTL, promotion/rollback thresholds; hard bounds, minimum sample, admission safety clauses untouched), `--apply` writes config with an audit record and `--rollback` restores the previous parameters; SDK `tune()`. Skill distillation from verified trajectories produces a `procedure` candidate with per-tool credit annotation (SDK `distill()`), and `credit_report()` summarises per-memory/per-type utility and disposition — deterministic statistics, honestly not gradient credit assignment.

- **Merge abstraction + active forgetting** (M4): deterministic clustering of related memories synthesizes a general-rule candidate with recorded `supports`/`conflicts`/`supersedes` relations, admitted through the same contract (`learning-harness abstract [--supersede]`, SDK `abstract()`); members are kept unless supersede is explicit. Active forgetting is explicit invalidation — `learning-harness forget ID --reason …` / `forget --stale` (decayed, never-verified memories), SDK `forget()`/`restore()`, `POST /api/memory/{id}/forget|restore` — status `invalidated` stops injection immediately, every invalidation/restore is audited with reason codes, and `restore-memory` returns the memory to its previous status. Nothing is deleted.

- **Memory typing + error learning** (M3): five canonical memory types — `fact` / `convention` / `procedure` / `error_lesson` / `preference` — each with independent contract admission, decay half-life, trial parameters and injection priority (`memory/typing.py`); legacy types map compatibly (`rule`/`constraint`/`heuristic`→convention, `failure_pattern`→error_lesson, `skill`→procedure, no data migration). Error lessons may be learned from deterministically failed runs and enter as **weak injection** (low priority, summary-capped, labelled 避坑·未验证); after repeated verified success they promote to active/E2 and the weak flag clears (`CONTRACT_ERROR_LESSON_PROMOTED`). Preferences may be admitted on user confirmation. `health` gains `memories_by_type`; ranking `score_parts` gains `type_priority`/`weak_injection` and recency decay is per-type.

- **Longitudinal learning-curve tool** (M2): `learning-harness longitudinal --tasks FILE --rounds N [--seed-tasks FILE] [--distractor-tasks FILE] [--input RECORD]` and SDK `longitudinal_curve(rounds)` — same task family over multiple rounds (baseline round → candidate rounds with learning on, memory evolving → optional distractor tasks → retention round), reporting sample efficiency (rounds to a stable pass rate), forgetting rate (retention drop vs last/peak candidate round) and negative-/positive-transfer rates (paired against the baseline round). Missing baseline/retention rounds report those metrics as not measurable instead of inventing values. First real curve data still pending; retrieval-fix retest interrupted under provider throttling, recorded as partial/no-verdict in `docs/learning-report-card.md`.
- **Learning report card** (`docs/learning-report-card.md`): one-page evidence summary per release — task set, model, baseline/candidate, token overhead, verbatim verdict, limitations; hard-task rounds 1–2 ceiling, convention-transfer preliminarily effective on one model, second-model reproduction still pending.

### Fixed

- **Retrieval crowding** (M2, from Experiment 4 failure attribution: 20/36 candidate failures were retrieval misses — four high-utility memories injected into nearly every task while the relevant convention memory never reached top-k): relevance no longer saturates on template terms — IDF topical specificity (terms shared by most memories score ≈ 0, rare subject terms dominate) is fused into relevance, bilingual domain-concept matching bridges English reflector memories and Chinese goals (金额↔money, 日期↔date, …), admission writes source-goal subject terms into `scope.keywords`, the reflector is instructed to emit bilingual subject keywords, and ranking is relevance-dominant (evidence/utility/support are tie-breakers only, `risk_penalty` 0.5 → 0.25, ranking version `v6-2026-12-topical-idf`, `score_parts` gains `topical`). Generic goals with no discriminative subject term are not penalised.

- **Convention-transfer benchmark** (`benchmarks/benchmark_tasks_convention_seed.json` + `benchmark_tasks_convention_transfer.json`): 12 seed tasks each teach an arbitrary project convention a model cannot know in advance, 12 transfer tasks use new values and only say "follow the project convention". Run 2026-12-18 under the preregistered protocol (`docs/convention-transfer-benchmark.md`) on AMD Token Factory `Hy4-flash`: seed 11/12 verified, paired baseline 0/60 vs candidate 24/60, verdict `初步有效(通过率 +40%)` — preliminarily effective for convention transfer on one model only; a public effectiveness claim still needs a second model. Sanitized record in `benchmarks/records/2026-12-18-amd-hy4-flash-convention-transfer.json`; analysis in `docs/benchmark-results.md` Experiment 4.
- **Maturity hardening**: bilingual core CLI/UI (`--lang zh|en`, config `language`, `LEARNING_HARNESS_LANG`); resident core-memory block (active `scope.core` memories under `core_memory_budget_chars`, trial memories can never be resident); local deterministic hash-embedding retrieval signal (`memory_embedding: hash|off`, top-50 scale guard, cached); automatic practice curriculum from failure patterns (`learning-harness curriculum`, SDK `curriculum()`, `/api/curriculum`); `/api/health` endpoint; `--json` on `proposals`/`memory`/`runs`; runnable `examples/` (SDK, contract, benchmark/curriculum); `scripts/bench_retrieval.py` deterministic retrieval benchmark; `SECURITY.md`, `CONTRIBUTING.md`, issue/PR templates, Dependabot; API stability policy (`docs/api.md`) and owner release checklist (`docs/release-checklist.md`); Ruff configuration; `py.typed`; Beta classifier.
- **Reliability**: SQLite `busy_timeout`, additional indexes, future-schema guard, old-database auto-migration on restore, backup WAL checkpoint + microsecond names + post-restore integrity check with rollback, memory list JOIN (no N+1).

### Fixed

- Convention-transfer run feedback (AMD Token Factory `Hy4-flash`, 2026-12-18): paired benchmark runs no longer mutate memory state mid-experiment (trial sweep, usage/outcome counting and lifecycle promotion/rollback are frozen during the paired phase; contract disposition is applied once at the end — the preregistered protocol always said memory must not change mid-experiment, and a trial cap equal to `--runs` could otherwise exhaust a memory before its own task finished); the reflection value gate no longer skips single-step verified successes by step count when `file_contains` acceptance deterministically verified the artifact content (`verified_artifact_content` — pure-text and `file_exists`-only single steps are still skipped; 11/12 convention seeds had formed no memory at all); consolidation conflicts/supersedes now require same-subject titles (title similarity ≥ 0.4) and only the strongest relation is disposed, so templated reflector wording no longer makes distinct conventions supersede each other.
- Real-model benchmark feedback (AMD Token Factory `Hy4-flash`, 2026-12-17, hard task set, 60 paired samples, ceiling verdict 58/60 vs 60/60; record in `benchmarks/records/`): `health` no longer crashes on real audit-scope shapes (promotion records store `contract` as a reason-code string); benchmark runs approve `workspace.*` tools inside their disposable workspaces (shell stays gated) so edit tasks no longer false-fail non-interactively; benchmark records now carry prompt/completion tokens, model/tool calls and `task_type`, and the CLI prints average prompt tokens; retrieval re-applies the relevance threshold after BM25 blending and the default `memory_min_relevance` rises 0.34 → 0.45 (generic same-task-type memories had a ≈0.413 relevance floor and filled top-k, costing +38 % prompt tokens; the single most relevant candidate is still kept); implied-tool vocabulary covers insert/append/ensure/check goals.
- Windows CI: examples now reconfigure stdout/stderr to UTF-8 (printing Chinese curriculum JSON crashed under a cp1252 console); backup verification builds its SQLite URI via `Path.as_uri()` so Windows paths with spaces/`#` verify correctly; a failed database migration no longer leaks the connection (which locked the file on Windows); benchmark seed files are written with `newline="\n"` so seeded content is byte-identical across platforms.
- Export redaction no longer leaks grouped secret patterns (e.g. `ghp_…` tokens were partially preserved); redaction now covers GitHub/AWS/Slack tokens, private keys, email/phone PII and nested JSON strings.
- Web API can no longer widen the authorised workspace via the `workspace` field; security headers added; run-list limit clamped.
- Retrieval performance at 2,000 memories: hash embedding limited to preliminary top-50, tokenisation cached, relevance no longer eagerly recomputed in ranking.
- Web UI proposals text no longer claims human approval is required; language toggle added.

### Added

- **Top-tier agent-memory alignment** (Mem0 / Letta / Zep-Graphiti / LangMem / Cognee / A-MEM / Reflexion / Voyager): hybrid retrieval (selective relevance + BM25 + optional embedding signal + recency decay + credit utility, explainable `score_parts`), memory consolidation with `supports`/`conflicts`/`supersedes` relations, credit assignment (utility score drives low-utility auto-retirement and high-utility promotion acceleration), procedural skill library distilled from successful trajectories with success-rate tracking, memory-poisoning/privacy defence (secret/PII/injection candidates auto-rejected with reason codes, never stored verbatim), longitudinal learning-curve/transfer/cost metrics in benchmark reports, tiered context compression under the injection budget, a Python SDK (`learning_harness.sdk.LearningHarness`: learn/search/decisions/health/skills), namespace isolation (`memory_namespace`, cross-namespace memories are never injected or merged), and learning-health observability (`learning-harness health` JSON: admission rate, rejection reasons, promotions/rollbacks, utility distribution).

## [0.6.0] - 2026-12-17

### Changed (breaking)

- **Automatic learning contract is now the default** (`learning_mode: "contract"`). Learning candidates no longer wait in a human approval queue: candidates from deterministically verified runs with real evidence refs, a specific scope and low-risk content are admitted automatically as trial memories (`monitored`, injection cap `contract_trial_max_injections`, TTL `contract_trial_ttl_days`); unverified runs, failed rules, high-risk content (credentials, bypassing safety, destructive shell, workspace escape), wildcard scopes and candidates weaker than a conflicting verified memory are auto-rejected. Every decision is audited with machine-readable reason codes (`CONTRACT_OK`, `CONTRACT_UNVERIFIED_RUN`, `CONTRACT_HIGH_RISK_CONTENT`, …). Set `learning_mode: "review"` to restore the legacy human queue. Manual `approve`/`reject`/`revoke`/`rollback`/`retire`/`promote` remain as overrides.
- **Trial lifecycle is automatic**: repeated verified success promotes trial memories to `active`/E2; regressions beyond `contract_rollback_regressions` roll them back; exhausted/expired trials retire. A regressing paired-benchmark verdict rolls back/retires participating memories; a preliminarily-effective verdict promotes trials to E3. Evidence-insufficient verdicts (ceiling/inconclusive/exploratory) trigger no disposition.
- **`autonomy` now only governs tool-execution approval**, decoupled from learning publication.

### Added

- **Selective retrieval**: relevance threshold (`memory_min_relevance`), top-k (`memory_top_k`) and character budget; relevance combines task type, mentioned/implied tools, keywords and text overlap. Unrelated same-task-type memories are skipped with recorded reasons (`low_relevance`, `top_k`, `budget`, `trial_expired`, `trial_exhausted`, …).
- **Harder benchmark set** `benchmarks/benchmark_tasks_hard.json`: seeded edit traps (duplicate strings, preserve header/footer, idempotent markers), exact CSV/JSON/Unicode formats, log counting, rounding and fixed-date arithmetic. Tasks may declare `seed_files`, written into each run's isolated workspace. Not yet run against a real model — no learning effect is claimed.
- **Docs consistency checks** in `scripts/check_docs.py` (CI): version sync across pyproject/`__init__`/CHANGELOG, no hard-coded test counts, no duplicate README headings, no stale human-approval positioning.
- **PyPI Trusted Publishing + attestations** in `.github/workflows/publish.yml` (OIDC, no long-lived token). Requires one-time owner setup of the GitHub trusted publisher in PyPI project settings before it can succeed; until then releases fail closed.

### Fixed

- Regression counting for injected memories now actually runs (the old code path referenced a nonexistent attribute and swallowed the error; `record_outcome` counts both verified outcomes and regressions).
- `skills sync` no longer crashes on undefined names and exports trial + active skill memories.
- `__version__` was stale (0.4.4) relative to pyproject (0.5.0); both are now 0.6.0 and checked in CI.
- Test suite is hermetic: DNS is mocked and proxy environment variables are cleared in tests, so host fake-IP DNS / proxy settings no longer fail web/provider tests.
- Documentation inconsistencies: shell/web/edit/grep and other shipped tools are no longer listed as "not implemented"; duplicate Install heading removed; test counts no longer hard-coded.

## [0.5.0] - 2026-12-17

### Added

- **MCP integration (C2)** — `HarnessConfig.mcp_servers` attaches stdio MCP servers as harness-level long-lived connections (shared across registry rebuilds, closed on `Harness.close()`). Their tools register as `mcp.<server>.<tool>` with `approval=always`. Server config keys: `command`, `args`, `env`, `cwd`, `timeout_s`.
- **Autonomy mode (C3)** — `HarnessConfig.autonomy: "review"` (default) | `"auto"`. In `auto`, approval-required tools are approved automatically with an `approval.auto_approved` audit event, and validated novel memory proposals are published through governance with `actor="auto"` (conflicting items are superseded, all trail preserved). Deny rules, workspace jail and uncertain-replay protection stay active in both modes.
- New test coverage: autonomy branches and file-state acceptance (`tests/unit/test_autonomy.py`, `tests/unit/test_acceptance_filestate.py`). Suite: 163 passed.

### Fixed

- **Negative file checks fail closed (P0-2)** — file reads are now three-valued (`ok` / `missing` / `error`): `file_not_exists` passes only when the file is *confirmed missing* (unreadable or out-of-workspace paths can no longer masquerade as "not exists"); `file_not_contains` requires the file to be actually readable (a missing file no longer vacuously satisfies a forbidden-text check).
- **Regression counter typo** — `_finish` accessed `self.memories` (nonexistent attribute), so the failure-regression count for injected memories silently never ran; now uses `self.memory`.

### Docs

- `docs/implementation-status.md` and this changelog aligned with actual behavior.

## [0.4.1] - 2026-12-13

### Fixed

- **Provider proxy field** — `proxy = "auto" | "direct" | URL` on ProviderConfig. Chinese domestic presets default to "direct" — the Windows system proxy was intercepting domestic Chinese API connections (found by the free-LLM evaluation).
- **402 quota alert** — HTTP 402 triggers an ntfy notification (2-hour dedup).
- **Native tool_calls default** — `protocol = "auto"`: tool schemas sent in OpenAI format when tools are offered.

## [0.4.0] - 2026-12-13

### Added

- **Provider failover chain** — when >1 provider is configured, channel-level failures (rate limit, quota, server error, timeout) rotate to the next provider automatically; auth errors raise immediately. The provider actually used is visible in events (`model.responded.model`).
- **Streaming output** — interactive terminals see model deltas as they arrive (echoed to stderr, `--no-stream` to disable, never mixed into `--json`).
- **Thinking-model adaptation** — `<think>…</think>` prefixes are stripped from content; `finish_reason=length` with empty content auto-retries once with doubled max_tokens (the volces v4.1-flash failure mode).
- **`plan` tool** — the agent writes and maintains a numbered plan with done/failed marks (Codex `update_plan` pattern); long tasks get visible progress and a self-correction anchor.
- **`shell.run_bg` / `shell.poll`** — background shell: submit without blocking, poll for status and output tail. State lives in workspace `.lh-jobs/`, approval gate identical to `shell.run`.
- **`workspace.edit` unique-match replace** (v0.3 completion): 0-match and multi-match rejected with counts.
- **`workspace.grep`** — regex + glob + binary skipping + result cap (v0.3 completion).
- **`web.fetch` / `web.search`** (v0.3 completion): SSRF hard gate (all resolved IPs public, redirect hops re-validated), provider chain Tavily → Exa → zero-key DuckDuckGo.
- **Hooks** (`hooks_pre_tool` / `hooks_post_tool` config): commands run around every tool execution, JSON on stdin; pre-hook nonzero exit blocks the tool with the reason in the timeline.
- **Tool allow/deny config** — `tool_allow` / `tool_deny` lists wired into the policy engine.
- **MCP stdio client** — configure servers in `[mcp_servers]`; tools are listed at startup and registered with `approval=always`. Connects to the MCP server ecosystem (filesystem, git, databases, …).
- **Native tool_calls entry** — `protocol = "native"` sends tool schemas in OpenAI format and converts native tool_calls back into the JSON action protocol; hybrid (text JSON still accepted).
- **Context trimming keeps skeletons** — dropped tool results keep their first 160 chars instead of vanishing (the agent no longer "forgets" opening context mid-task).
- **`usage_total`** — prompt/completion/total tokens aggregated per run and shown in CLI output.
- **Memory: selective retrieval bonus** — memories whose scope.tools overlap the tools mentioned in the goal get a retrieval score bonus.
- **Memory: regression wiring** — an injected memory followed by a failed run increments its `regression_count` (rank penalty in retrieval).
- **Memory: `promote --suggest`** — lists active E1 memories with ≥3 verified outcomes, ready for E2.
- **Memory: `skills sync <dir>`** — exports approved skill-type memories as skill files usable via `--skills` (closes the learning→executable loop).

## [0.3.0] - 2026-12-13

### Added

- **`web.fetch`** — read a public page, return extracted text. Safety: http/https only; SSRF hard gate (every resolved IP of the host must be public — loopback/private/link-local/reserved rejected, so the agent cannot read `127.0.0.1`, `169.254.169.254` or intranet pages); redirects followed manually with every hop re-validated; HTML→text extraction with truncation. Known limitation: the resolved-IP check happens before httpx re-resolves — full DNS-rebinding defence (IP pinning) is future work.
- **`web.search`** — provider chain with graceful degradation: Tavily and Exa when their keys are present in `keys.env`/environment, DuckDuckGo as the zero-key fallback. Search keys are consumed inside the tool and never appear in results, logs or model-visible content.
- **`workspace.edit`** — unique-match search-and-replace inside an existing file. 0-match and multi-match are rejected with the count shown (no accidental rewrites); approval semantics identical to overwrite.
- **`workspace.grep`** — regex search across the workspace with `glob` filtering; skips `.git`/`node_modules`/binaries; returns `file:line: text` with a result cap.
- Toolset is now: workspace list/read/write/**edit**/**grep** + shell.run + **web.fetch**/**web.search** + calculator/current_time + optional freehand delegate.

### Changed

- Docs updated for the new toolset (README ×2, llms.txt, tutorials, implementation status, architecture).

## [0.2.0] - 2026-12-13

### Added

- **`shell.run` tool — the agent is now general-purpose.** Executes a shell command in the workspace (build steps, scripts, system queries) and returns exit code plus stdout/stderr. Safety architecture (TOOL-010 threat model applied): approval=always — every invocation asks in `dangerous`/`all` modes; the child-process environment is scrubbed of **all** secret-shaped variables (vault keys never leak into `echo %KEY%`/env); cwd pinned to the workspace (`subdir` is workspace-validated); per-call timeout auto-terminates and returns partial output (tool ceiling 110 s, below the executor's 120 s uncertain-semantics gate); output truncated; dangerous command patterns (`rm -rf`, `format c:`, `git push`, …) are double-gated by the policy engine.
- Localhost endpoints never use a system proxy: `ChatProvider` forces `trust_env=False` for `127.0.0.1`/`localhost` — fixes MODEL_UNAVAILABLE against local mock/self-built endpoints when the Windows registry system proxy is on (e.g. iKuuu running). Found by the integration suite the moment the user's proxy came up.

### Changed

- Docs updated everywhere the v0.1 "no shell tool" boundary was stated (README ×2, llms.txt, tutorials, implementation status, FAQ).

## [0.1.1] - 2026-12-12

### Added

- **Windows standalone build** — `packaging/build_exe.py` produces a single-file `learning-harness.exe` and a beginner zip (the executable, two double-click `.bat` launchers, a Chinese quick-start note). No Python needed. Verified by running the CLI integration tests against the packaged executable, including a real `serve` process and a real HTTPS call to the model provider.
- **Benchmark execution policy** (`evaluation/benchmark_runner.py`) — provider-side errors no longer count as task failures. Transient errors (rate limit, network, empty response) are retried with backoff in a fresh workspace; quota and authentication errors abort the experiment and keep what was already run as an *invalid* result; every report carries a `valid` flag and retry statistics. New flags: `--gap`, `--max-retries`.
- **Ceiling verdict** — when the no-memory group already passes ≥ 95 % of the runs, a flat result is reported as `天花板` ("the task set is too easy for this model; nothing can be concluded either way") instead of "within noise". Found by the first published experiment, which printed the older wording.
- **First published benchmark experiment** (2026-12-12, 30 pairs, free tier): 30/30 without memory, 30/30 with memory — no detectable effect, about 24 % more prompt tokens per run. Method, raw counts and what the result does and does not say: [`docs/benchmark-results.md`](docs/benchmark-results.md).
- **Windows build in CI** — publishing a release builds the standalone executable on a clean Windows runner, runs the CLI integration tests against the packaged exe and attaches the exe, the beginner zip and `SHA256SUMS.txt` to that release (`.github/workflows/windows-exe.yml`).

### Changed

- `benchmark` reports how many memories are active before it starts and warns when there are none (the verdict would then be "cannot be evaluated").
- `LEARNING_HARNESS_EXE` lets the integration tests target a specific executable; this is how the packaged build is tested.
- `benchmark` output is flushed line by line, so progress is visible when redirected to a file.

### Fixed

- The benchmark unit tests no longer write result files (which contain local paths) into the repository root.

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
- (v0.1.0 的 no-shell 边界于 v0.2.0 解除, 见上。)
- Vector retrieval, shadow strategy, workspace snapshots, regression detection, SSE streaming and batch induction are library modules not yet wired into the CLI or UI.
- Keys are stored in a local file, not the OS keychain. No packaged desktop executable. No MCP server.

[Unreleased]: https://github.com/iamsamyiok/learning-harness/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/iamsamyiok/learning-harness/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/iamsamyiok/learning-harness/releases/tag/v0.1.0
