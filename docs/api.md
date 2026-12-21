# API stability

## Python SDK (`learning_harness.sdk`, `api_version = "1"`)

Stable public surface since 0.6.0:

```python
from learning_harness.sdk import LearningHarness, LearningHarnessError

with LearningHarness(data_dir="./data", namespace="my-project") as lh:
    # embedding_mode="hash" (default) | "semantic" (local fastembed)
    #   | "siliconflow" (remote BAAI/bge-m3; key only from env
    #     SILICONFLOW_API_KEY; embedding_model/embedding_base_url/
    #     embedding_timeout_s optional; hash fallback on failure)
    #   | "off"
    lh.learn_candidate(candidate, passed=True, valid_refs={"step_1"},
                       task_type="file_task")
    lh.learn_skill_from_trajectory(...)
    lh.search(goal, task_type="file_task")
    lh.decisions()
    lh.health()
    lh.longitudinal(runs)
    lh.longitudinal_curve(rounds)   # M2: sample efficiency / forgetting / negative transfer
    lh.skills()                    # version/parent/layer/strength/weak reasons
    lh.memory_timeline(item_id)    # temporal graph: validity + supersede timeline
    lh.skill_evolution()           # skill lineage/demonstrations/lessons/retention
    lh.repair_skill(skill_id, held_out_run_ids)  # kept only after held-out + contract
    lh.curriculum()
    lh.forget(item_id, reason)      # M4: explicit invalidation (audited)
    lh.restore(item_id)             # M4: undo a forget
    lh.abstract(supersede=False)    # M4: merge abstraction via contract
    lh.tune()                       # M5: bounded self-tuning proposal
    lh.distill(...)                 # M5: skill distillation + tool credit
    lh.credit_report()              # M5: per-memory/type credit
    lh.dashboard()                  # M6: learning dashboard
    lh.meta_status() / lh.meta_optimize(...)  # ALMA-style strategy, paired-eval gated
    lh.prompt_status()              # context evolution: active guidance + versions
    lh.prompt_optimize(candidate_guidance=..., tasks=..., runner=...)  # paired win only
    lh.prompt_rollback()            # restore previous prompt guidance version
    lh.graph_report()               # experience graph nodes/edges overview
    lh.graph_search(goal, hops=2)   # one/two-hop relation expansion
    lh.graph_extract()              # cross-task extraction via contract
    lh.evolve_status()              # unified genome + lineage (batch E)
    lh.evolve_run(prompt_tasks=..., prompt_runner=...)  # paired win per changed dimension only
    lh.evolve_rollback()            # restore previous adopted genome
    lh.embedding_status()           # configured vs effective channel + fallback hint
    lh.dream() / lh.dream_status()  # idle consolidation via contract (batch F)
    lh.import_document(name, text)  # md/txt -> split/redact/contract/graph
    lh.import_document_file(path)   # same, from .md/.markdown/.txt file
    lh.export_conventions()         # team convention library (redacted dict)
    lh.import_conventions(lib, confirm=False)  # dry-run; confirm=True -> contract, E1 trial
```

Methods added in 0.7.0 (M3–M6) are additive; `api_version` stays `"1"`.
Memory `content.memory_type` is one of
`fact|convention|procedure|error_lesson|preference` (legacy item types map
onto these); memory status may be `invalidated` (forgotten, restorable).

Compatibility policy:

- Within a major version, public method names and required parameters do not
  change; new optional keyword parameters may be added.
- Return values are plain JSON-serialisable dicts/lists. New keys may be
  added; existing keys are not removed or repurposed within a major version.
- Invalid SDK input raises `LearningHarnessError` (a `ValueError`) with an
  actionable message and no secret material.
- Contract reason codes (`CONTRACT_*`) are stable identifiers; new codes may
  be added, existing codes keep their meaning.
- `learning_harness.LearningHarness` is re-exported lazily from the package
  root.

## CLI

- Exit codes: `0` success / task done, `1` task not done or operational
  failure, `2` usage error (argparse), `130` interrupted.
- `--json` is available on `run`, `resume`, `proposals`, `memory`,
  `runs` and `quickstart`; `health` and `curriculum` always emit JSON.
- `quickstart` prints the beginner path (and `--write DIR` emits a starter
  task pack); `mcp-server` serves MCP over stdio; `conventions
  export|import` moves the team convention library (import is dry-run
  without `--confirm`). JSON output is never
  mixed with streaming or progress text on stdout.
- `--lang zh|en` selects core CLI language; precedence is
  `--lang` > `LEARNING_HARNESS_LANG` > config `language` > `zh`.

## HTTP API

Local only (`127.0.0.1`). Schema: `docs/openapi.json`, interactive docs at
`/api/docs` when serving. Writes require `application/json` and a same-origin
`Origin` when present; foreign hosts are rejected. Endpoints include
`/api/health`, `/api/curriculum`, `/api/dashboard` and
`POST /api/memory/{id}/forget|restore`, `GET /api/memory/{id}/timeline`,
`GET /api/skills`, `GET /api/skills/{id}/evolution` and
`POST /api/skills/{id}/repair-candidate` (preview only, never publishes)
alongside runs/proposals/memory.

## Configuration

`config.json` never stores API keys (only the environment variable name).
Unknown keys are ignored for forward compatibility. Breaking config changes
require a major version bump and a CHANGELOG migration note.
