# API stability

## Python SDK (`learning_harness.sdk`, `api_version = "1"`)

Stable public surface since 0.6.0:

```python
from learning_harness.sdk import LearningHarness, LearningHarnessError

with LearningHarness(data_dir="./data", namespace="my-project") as lh:
    lh.learn_candidate(candidate, passed=True, valid_refs={"step_1"},
                       task_type="file_task")
    lh.learn_skill_from_trajectory(...)
    lh.search(goal, task_type="file_task")
    lh.decisions()
    lh.health()
    lh.longitudinal(runs)
    lh.longitudinal_curve(rounds)   # M2: sample efficiency / forgetting / negative transfer
    lh.skills()
    lh.curriculum()
```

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
- `--json` is available on `run`, `resume`, `proposals`, `memory` and
  `runs`; `health` and `curriculum` always emit JSON. JSON output is never
  mixed with streaming or progress text on stdout.
- `--lang zh|en` selects core CLI language; precedence is
  `--lang` > `LEARNING_HARNESS_LANG` > config `language` > `zh`.

## HTTP API

Local only (`127.0.0.1`). Schema: `docs/openapi.json`, interactive docs at
`/api/docs` when serving. Writes require `application/json` and a same-origin
`Origin` when present; foreign hosts are rejected. Endpoints include
`/api/health` and `/api/curriculum` alongside runs/proposals/memory.

## Configuration

`config.json` never stores API keys (only the environment variable name).
Unknown keys are ignored for forward compatibility. Breaking config changes
require a major version bump and a CHANGELOG migration note.
