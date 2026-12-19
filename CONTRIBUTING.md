# Contributing

Thanks for helping make agent learning measurable and governable.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"
timeout 120 python -m pytest tests -q
python scripts/check_docs.py
ruff check src tests examples scripts
```

The suite needs no network and no API key.

## Non-negotiables

Read `AGENTS.md` first. In short: deterministic acceptance decides "done";
learning is published only through the automatic contract (no human queue by
default); a single run is at most evidence E1; keys never reach config, logs
or exports; uncertain side effects are never replayed; reports never claim a
learning effect without evidence.

## Pull requests

- Add a regression test for every bug fix; new features need tests and a
  CHANGELOG entry under *Unreleased*.
- New CLI commands/flags must appear in `README.md`, `README.zh-CN.md` and
  `llms.txt` (`scripts/check_docs.py` enforces this).
- Update `docs/implementation-status.md`; modules not reachable from CLI/UI
  are listed as experimental, not features.
- Keep dependencies minimal and local-first; justify any new dependency.
- Never commit `keys.env`, databases, benchmark results with local paths, or
  real credentials.
- Releases are owner-only: see `docs/release-checklist.md`, including the
  one-time switch to PyPI Trusted Publishing (manual `publish.yml`
  replacement + revoking old API tokens). Do not add token-based publish
  workflows.
