---
name: locus-release
description: Post-release verification for locus-mcp. Run after tagging and pushing a new version to ensure all documents, tests, and charts are consistent with the release.
scope: dev
audience: contributors
---

# locus-release

> **Project development only.** This skill operates on the `locus` source repository.
> It is not part of the palace interface and should not be invoked from within the MCP
> server or against a user's palace directory. End users of `locus-mcp` do not need
> this skill.

Post-release verification skill for the `locus` project. Run this after every version
tag to catch stale version strings, prevent test regressions, and keep benchmark charts
current.

## When to use

- After `git tag vX.Y.Z && git push origin vX.Y.Z`
- After merging a version-bump PR
- Whenever docs/img/ charts may be stale (benchmark scripts changed, new tools added)

## Steps

### 1. Read pyproject.toml to get the current version

```python
version = <value of [project].version in pyproject.toml>
```

### 2. Run unit tests — MUST NOT regress

```bash
uv run pytest tests/unit/ -q
```

- If any tests fail, stop. Do not proceed until the regression is fixed.
- Record the test count. If it decreased vs the previous release, investigate.

### 3. Verify version strings in docs

Check the following files contain the current version (or auto-updating badges):

| File | What to check |
|---|---|
| `CHANGELOG.md` | Has an entry for `## vX.Y.Z` |
| `README.md` | Roadmap table includes `vX.Y` milestone as Complete |
| `Dockerfile` | `ARG LOCUS_MCP_VERSION="X.Y.Z"` matches current version |
| `pyproject.toml` | Source of truth — already read in Step 1 |

If any file is stale, update it and commit with the version bump PR (not separately).

### 4. Re-run MCP integration benchmark

`bench-mcp.py` serves a temporary copy of `tests/fixtures/palace`; `--security` signs
that copy itself, so no setup is needed and the fixture is never written to.

```bash
uv run python scripts/bench-mcp.py --repeat 10 --version X.Y.Z-base
uv run python scripts/bench-mcp.py --repeat 10 --security --version X.Y.Z-security
# Writes docs/bench/vX.Y.Z-base.json and docs/bench/vX.Y.Z-security.json;
# exits 1 if any case fails
```

Then verify from the JSON:
```python
import json
for name in ("base", "security"):
    r = json.load(open(f"docs/bench/vX.Y.Z-{name}.json"))
    o = r["overall"]
    assert o["passed"] == o["total"] == 45, f"{name}: {o['passed']}/{o['total']} passed"
    print(name, o["avg_ms"], o["p95_ms"], r["environment"]["cpu"])
```

- All 45 cases must pass in every timed pass. If any fail, investigate before releasing.
- Latency depends on the host. Compare against the previous version's JSON only if its
  `environment` block names the same machine; if it does, flag a p95 that has roughly
  doubled. Do not compare against runs that have no `environment` block.

### 5. Re-run palace vs flat benchmark

```bash
uv run python scripts/bench-compare.py --json-out docs/bench/compare-vX.Y.Z.json
```

Then verify from the JSON:
```python
import json
r = json.load(open("docs/bench/compare-vX.Y.Z.json"))
s = r["summary"]["all"]
assert s["palace"]["found"] == 9, f"palace found {s['palace']['found']}/9"
assert s["flat"]["found"] == 8, f"flat found {s['flat']['found']}/9 (expected to miss session-n8n)"
print("lines saved:", s["lines_saved_pct"], "% · chars saved:", s["chars_saved_pct"], "%")
```

- The scripted palace path must find all 9 answer strings. It is scripted to the right
  file, so a miss means a fixture or a tool output changed, not a recall regression.
- The flat arm should miss only `session-n8n` (the flat fixture leaves the session log
  out). If the fixtures did not change, the line totals should not change either
  (813 palace / 1719 flat at v0.11.0-dev); if they did, update `docs/benchmarks.md`
  and the README benchmark section.

### 6. Regenerate charts

```bash
uv run python scripts/generate-charts.py
```

- Regenerates `docs/img/lines-comparison.svg`, `docs/img/latency-by-category.svg` and
  `docs/img/latency-trend.svg` from the newest `docs/bench/` files.
- Update the numbers in `docs/benchmarks.md` to the new JSON, and say which file they
  come from.
- Stage and include in the release commit or a follow-up `chore(docs): update charts`.

### 7. Verify spec/mcp-server.md is current

- Transport section should list all available transports.
- Configuration examples should use current env var names.
- No "not implemented in vX.Y" stubs referring to already-shipped features.

### 8. Verify README badges

Check all four badges in `README.md` are correct:

| Badge | Expected |
|---|---|
| CI | Points to `.github/workflows/ci.yml` on `ushabti-io/locus` |
| PyPI version | Slug is `locus-mcp`; auto-updates from PyPI — verify the link resolves to the correct package |
| Python version | Matches `requires-python` in `pyproject.toml` (currently `3.11+`) |
| License | Matches the `LICENSE` file (currently MIT) |

The PyPI badge is dynamic — if it shows a stale version after release, PyPI propagation
takes a few minutes. Wait and refresh before concluding it is broken.

### 9. Verify PyPI publish

After the tag push triggers `publish.yml`:

```bash
# Check the workflow completed successfully
gh run list --workflow=publish.yml --limit=3

# Confirm the new version is live on PyPI
curl -s https://pypi.org/pypi/locus-mcp/json | python3 -c "
import json, sys
d = json.load(sys.stdin)
print('latest:', d['info']['version'])
print('all versions:', list(d['releases'].keys())[-5:])
"
```

The version reported must match `pyproject.toml`. If `publish.yml` failed, check
for the Docker/PyPI race condition (see MEMORY.md release gotchas) — rerun docker.yml
after PyPI propagates.

### 10. Verify GHCR image

After `docker.yml` completes:

```bash
# Confirm the image tag exists on GHCR
gh api /orgs/ushabti-io/packages/container/locus-mcp/versions \
  --jq '.[] | {tags: .metadata.container.tags, created: .created_at}' | head -20
```

Expected: a version entry with tag `X.Y.Z` (and optionally `latest`).

Also verify `Dockerfile` `ARG LOCUS_MCP_VERSION` matches the release version:

```bash
grep "ARG LOCUS_MCP_VERSION" Dockerfile
```

### 11. Summary checklist

```
[ ] uv run pytest tests/unit/ — N tests, 0 failures
[ ] CHANGELOG.md has vX.Y.Z entry
[ ] README.md roadmap includes vX.Y milestone
[ ] README.md badges: CI workflow URL correct, PyPI slug correct, Python version matches pyproject.toml
[ ] Dockerfile ARG LOCUS_MCP_VERSION matches release version
[ ] PyPI: locus-mcp X.Y.Z live at pypi.org/project/locus-mcp/
[ ] GHCR: ghcr.io/ushabti-io/locus-mcp:X.Y.Z image published
[ ] bench-mcp.py: 45/45 pass, base and --security, JSON saved to docs/bench/
[ ] bench-compare.py: palace 9/9, flat 8/9 found, JSON saved to docs/bench/
[ ] docs/img/ charts regenerated
[ ] spec/mcp-server.md current
```

## Notes

- Registry entries (Glama, PulseMCP) auto-ingest from PyPI weekly — no action needed.
- Official MCP Registry (`server.json`) should be updated manually if the transport
  or package entry changes significantly.
- Docker/PyPI race: if `docker.yml` fails immediately after a tag push, wait for PyPI
  to propagate (~2 min) then rerun the Docker workflow via `gh run rerun <run-id>`.
