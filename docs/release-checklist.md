# Release checklist (owner steps)

Nothing here is automated away: publishing, signing and real-model evidence
need the repository owner. Everything else is verified in CI/local checks.

## 1. Before merging a release PR

- [ ] CI green on the PR (Ubuntu/Windows × Python 3.11/3.12/3.13) and the
      Windows exe workflow green when packaging files changed.
- [ ] `python -m pytest tests -q`, `python scripts/check_docs.py` and
      `ruff check src tests examples scripts` pass locally.
- [ ] Version identical in `pyproject.toml`, `src/learning_harness/__init__.py`
      and the newest `CHANGELOG.md` heading (checked by `check_docs.py`).
- [ ] CHANGELOG *Unreleased* entries moved under the release version/date.

## 2. Publish workflow permission (one-time)

The prepared `.github/workflows/publish.yml` (PyPI Trusted Publishing +
attestations) could not be pushed by the Muse GitHub App because the
installation lacks **Workflows: read and write** permission.

1. GitHub → Settings → Applications → Muse → Configure.
2. Grant **Workflows: Read and write** (and keep Contents / Pull requests
   read-write), select the `learning-harness` repository, save.
3. Push `.github/workflows/publish.yml` to the release branch (or ask Muse
   to retry the single-file push) and confirm CI still passes.

## 3. PyPI trusted publisher (one-time, owner only)

PyPI → project `learning-harness` → Settings → Publishing → Add a GitHub
trusted publisher with exactly:

| Field | Value |
|---|---|
| Owner | `iamsamyiok` |
| Repository | `learning-harness` |
| Workflow | `publish.yml` |
| Environment | `pypi` |

Until this exists, releases fail closed at upload (no token fallback by
design). Never add a long-lived PyPI token as a workaround.

## 4. Tag and release

```bash
git tag v0.7.0
git push origin v0.7.0
# Then publish a GitHub Release for the tag; publish.yml uploads to PyPI
# with attestations, windows-exe.yml attaches the exe + zip + SHA256SUMS.
```

Verify afterwards: PyPI shows the new version with provenance/attestations,
`pip install learning-harness==0.7.0` in a clean venv, then
`learning-harness --version`, `learning-harness health` and the SDK
quickstart example.

## 5. Windows signing (optional, owner decision)

The standalone exe is currently unsigned, so Windows SmartScreen warns.
Options, cheapest first: (a) keep unsigned and document the warning;
(b) SignPath Foundation free signing for open-source projects;
(c) Azure Trusted Signing (paid, identity verification). Signing must happen
in the release workflow after the exe build; never commit certificates or
signing keys to the repository.

## 6. Real-model benchmark evidence

No learning effect is claimed until this is run and recorded honestly,
including a ceiling or regression result:

```bash
learning-harness setup            # free-tier key is enough
learning-harness benchmark --tasks benchmarks/benchmark_tasks_hard.json --runs 5 --gap 2
```

Record in `docs/benchmark-results.md`: date, provider/model, task set,
runs per condition, baseline vs candidate pass counts, prompt-token cost,
verdict exactly as printed, and what the result does **not** show. A verdict
below 10 samples is exploratory; a ceiling result proves neither benefit nor
harm. Repeat with a second model before making any public effectiveness
claim.
