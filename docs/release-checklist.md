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

## 2. Regularise the publish chain: Trusted Publishing (one-time, owner only)

Current state: `.github/workflows/publish.yml` uploads with a long-lived
PyPI API token stored as a GitHub secret, and manual uploads have also used
project-scoped tokens. The regularised end state is PyPI **Trusted
Publishing** (OIDC, PEP 740 attestations, no stored token). It cannot be
done by automation: the Muse GitHub App installation has no
**Workflows** permission item at all (the app never requested it, so there
is nothing to grant in Settings → Applications), and workflow files can
only be changed by the owner. Do these steps once, in order:

### 2a. Add the trusted publisher on PyPI

PyPI → project `learning-harness` → Settings → Publishing → Add a GitHub
trusted publisher with exactly:

| Field | Value |
|---|---|
| Owner | `iamsamyiok` |
| Repository | `learning-harness` |
| Workflow | `publish.yml` |
| Environment | `pypi` |

### 2b. Manually replace `publish.yml` in the GitHub web UI

GitHub → repository → `.github/workflows/publish.yml` → edit (pencil) →
replace the whole file with the version below → commit directly to `main`
(or via a PR you merge yourself). Key differences from the token version:
`environment: pypi`, `id-token: write`, and the official
`pypa/gh-action-pypi-publish` action with attestations — no token anywhere.

```yaml
name: PyPI publish
on:
  release:
    types: [published]
jobs:
  pypi:
    runs-on: ubuntu-latest
    environment: pypi
    permissions:
      contents: read
      id-token: write
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: python -m pip install -q build twine
      - run: python -m build
      - run: twine check dist/*
      - name: Publish to PyPI (Trusted Publishing)
        uses: pypa/gh-action-pypi-publish@release/v1
        with:
          attestations: true
```

Optional hardening: GitHub → Settings → Environments → `pypi` → require
reviewer approval before the publish job runs.

### 2c. Verify with a real release, then revoke every old token

1. Publish the next GitHub Release (section 4) and confirm the workflow
   succeeds and PyPI shows the version with provenance/attestations.
2. **Only after that succeeds**, revoke the old credentials — in this
   order, so a failed first trusted release still has a fallback:
   - PyPI → Account settings → API tokens: revoke every token created for
     manual uploads of this project, **including any token that was ever
     pasted into a chat, terminal history or file** (treat those as
     compromised regardless of scope).
   - GitHub → Settings → Secrets and variables → Actions: delete the
     `PYPI_API_TOKEN` secret the old workflow used.
3. From then on there is no long-lived PyPI credential to leak or rotate;
   never re-add a token secret as a "temporary" workaround — fix the
   trusted-publisher configuration instead.

## 4. Tag and release

```bash
git tag v0.7.0
git push origin v0.7.0
# Then publish a GitHub Release for the tag; publish.yml uploads to PyPI
# with attestations, windows-exe.yml attaches the exe + zip + SHA256SUMS.
```

Verify afterwards: PyPI shows the new version with provenance/attestations
(once section 2 is done; before that the token workflow uploads without
attestations),
`pip install learning-harness==0.7.0` in a clean venv, then
`learning-harness --version`, `learning-harness health` and the SDK
quickstart example.

## 5. Windows signing (SignPath Foundation, manual approval reserved)

Current state: the standalone exe is **unsigned** (SmartScreen warns).
The SignPath Foundation free-signing application was declined on
2026-12-29 for lack of verifiable project reputation (stars / external
recognition); reapply only once that signal exists. The README home page
already carries the **Code signing policy** section (roles, privacy,
manual approval) in its pre-approval form — do not claim signed releases
before approval.

When signing is approved, the release flow gains a manual gate; reserve
it in every release plan (signing is never fully automatic):

1. CI builds the exe from the tagged source; artifact metadata must carry
   product name `learning-harness` and the release version (SignPath
   artifact-configuration requirement, enforced before signing).
2. Submit the signing request to SignPath; the **approver**
   (iamsamyiok, MFA) manually reviews version + changelog + CI build
   origin and approves in SignPath. No approval, no signed artifact —
   never work around this gate.
3. Verify the signed exe: publisher shows SignPath Foundation, version
   matches the tag, SHA256SUMS regenerated from the signed file.
4. Only then publish the GitHub Release, and include this block verbatim
   in the release/download notes (SignPath requires the term
   "Code signing policy" on home and download/release pages). Until a
   release is actually signed, do **not** paste this block:

   ```markdown
   ## Code signing policy

   Free code signing provided by SignPath.io, certificate by SignPath Foundation.

   Team roles: authors, reviewers and approvers — iamsamyiok
   (https://github.com/iamsamyiok). Each release is manually approved
   before signing. Privacy: this program will not transfer any
   information to other networked systems unless specifically requested
   by the user or the person installing or operating it; configured
   model/search providers receive only user-initiated requests.
   Full policy: see "Code signing policy" in the README.
   ```

Never commit certificates or signing keys to the repository.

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
