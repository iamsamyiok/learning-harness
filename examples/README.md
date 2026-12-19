# Examples

All examples run without an API key or network:

- `sdk_quickstart.py` — learn a candidate, search memory, read health metrics.
- `contract_demo.py` — automatic contract admission, poison rejection and
  unverified rejection with reason codes.
- `benchmark_demo.py` — generate a practice curriculum from failure signals
  and summarise a longitudinal report (mechanism only, no effect claimed).

New to the CLI instead? `learning-harness quickstart` prints the 5-minute
path to your first `verified_success` task, and
`learning-harness quickstart --write ./lh-quickstart` writes the starter
task pack (acceptance file included).

```bash
python examples/sdk_quickstart.py
python examples/contract_demo.py
python examples/benchmark_demo.py
```
