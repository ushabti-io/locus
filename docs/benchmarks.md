# Locus Benchmarks

Locus has two benchmark scripts, and they measure different things:

- **`scripts/bench-compare.py`** compares a palace with a flat `MEMORY.md`
  baseline: how many lines and characters the MCP tool calls return for nine
  fixed questions, and whether the answer string shows up in them.
- **`scripts/bench-mcp.py`** is a latency and correctness smoke test for the
  `locus-mcp` server: 45 fixed cases across the five tools, timed, with and
  without `--security`. It has no flat baseline.

Both run against the small fixture palaces in `tests/fixtures/`. Read
[What this does and doesn't show](#what-this-does-and-doesnt-show) before quoting
any number here.

Current numbers come from runs made on 2026-12-19 on the pre-release 0.11.0 code
(0.10.0 plus the unreleased changes in `CHANGELOG.md`), labelled `v0.11.0-dev`. Each
JSON's `git_commit` field names the development commit it was run from.

| | |
|---|---|
| Host | Linux container, Intel Xeon @ 2.30 GHz, 4 vCPUs |
| Python / SQLite | 3.13.18 / 3.53.1, FTS5 available |
| Data | `docs/bench/compare-v0.11.0-dev.json`, `docs/bench/v0.11.0-dev-base.json`, `docs/bench/v0.11.0-dev-security.json`, plus three more base/security pairs in `docs/bench/repeats/` |

Each JSON records its own environment, so check it before comparing runs from
different machines.

---

## Context load: palace vs flat

Nine questions, each with a scripted tool-call path for each fixture:

- **Palace**: `memory_list` of the root and of the room, then `memory_read` of
  the file that holds the answer (the session question also lists `sessions/`;
  the broad question reads two files).
- **Flat**: `memory_list` of the root, then `memory_read` of the 184-line
  `MEMORY.md`.
- **Palace+search** and **Flat+search**: `memory_search` with the question text
  verbatim, then `memory_read` of the top hit. No path is scripted here; the
  ranking picks the file.

"Lines" counts every line the calls returned, listings included; "chars" counts
characters. "Found" means the answer string appears somewhere in those
responses.

![Lines loaded per question](img/lines-comparison.svg)

From `docs/bench/compare-v0.11.0-dev.json`:

| | Palace | Flat | Palace+search | Flat+search |
|---|---|---|---|---|
| Total lines, 9 questions | 813 | 1719 | 571 | 1676 |
| Avg lines per question | 90.3 | 191.0 | 63.4 | 186.2 |
| Total characters | 35,728 | 87,030 | 31,088 | 87,382 |
| Answer string found | 9 / 9 | 8 / 9 | 8 / 9 | 8 / 9 |
| Avg tool calls | 3.2 | 2.0 | 2.0 | 2.0 |

Per question, scripted palace path against flat:

| Kind | Questions | Palace avg lines | Flat avg lines | Fewer lines | Fewer chars |
|---|---|---|---|---|---|
| Specific fact | 7 | 86.7 (82 to 94) | 191 | 54.6% (51% to 57%) | 61.2% |
| Recent session | 1 (`session-n8n`) | 54 | 191, answer missing | 71.7% | 80.0% |
| Broad, two files | 1 (`broad-infra`) | 152 | 191 | 20.4% | 22.2% |
| All nine | 9 | 90.3 | 191 | 52.7% | 58.9% |

Over all nine questions the scripted palace path returns 52.7% fewer lines and
58.9% fewer characters than the flat path, at the cost of 1.2 more tool calls
per question.

The search-first arms:

- **Palace+search** read the same file as the scripted path in 7 of 9
  questions. In `broad-infra` the top hit was the room main file and the answer
  is in `technical-gotchas.md`, so it missed. In `1password-vip` the top hit was
  `technical-gotchas.md`, which does not contain the VIP; the answer string came
  from another hit's snippet in the search output, so it counts as found. Its low line count partly
  comes from skipping the two `memory_list` calls: for the seven specific
  questions it returns fewer lines than the scripted path (68.3 vs 86.7 on
  average) but about the same number of characters (26,529 vs 26,263).
- **Flat+search** always reads `MEMORY.md` (the flat fixture has one content
  file), so it loads about as much as the flat path and misses the same
  question.

> Reproduce: `uv run scripts/bench-compare.py --json-out /tmp/compare.json`

---

## What this does and doesn't show

- **No agent makes a choice in the scripted arms.** The palace and flat paths
  were written by someone who knew which file holds each answer. Wrong turns,
  extra listings and re-reads that a real agent might make are not counted.
  Only the search arms let something other than the script pick the file, and
  even there the query is the question text, not an agent's query.
- **"Found" is a substring check on the scripted paths, so 9 / 9 is by
  construction.** The palace path ends at the file the answer lives in. It says
  the answer string was in context, not that an agent would have used it.
- **The flat miss comes from how the fixture was built.** The `session-n8n`
  answer is in the palace's session log, and the flat `MEMORY.md` was written
  without that session (the scenario's own note: "not yet consolidated into
  flat"). It shows what happens when recent work has not been copied into a
  flat file, not that a flat file cannot hold it.
- **Each question is measured as a fresh context.** The savings assume one
  question per conversation. If all nine questions came up in one session and
  nothing were read twice, the flat side would load 191 lines once (2 calls),
  while making each distinct palace call once (three listings and four file
  reads) would load 234 lines (7 calls). Over a whole session on this fixture,
  the palace loads more.
- **The flat baseline gets no search in the main comparison.** The
  Flat+search arm adds `memory_search`, but with a single content file it
  cannot narrow anything; a flat store split into several files would behave
  differently and is not measured.
- **The fixture is tiny.** The flat `MEMORY.md` is 184 lines; the palace has
  five files and 225 lines. Nothing here says how either approach scales to a
  large memory.
- **Lines are a rough unit.** By characters the palace saves 58.9% over all
  nine questions, more than the 52.7% by lines, because the flat responses have
  longer lines on average (50.6 characters against 43.9 for the palace paths).
- **The `bench-mcp` latency cases are not a workload.** They are 45 fixed calls
  against a five-file palace over stdio, on one host. Use them to catch
  regressions between runs on the same machine, not to predict latency on
  yours.

---

## MCP tool latency

`bench-mcp.py` copies the fixture palace to a temporary directory, starts
`locus-mcp` over stdio, runs one untimed warm-up pass (which also builds the
recall index), then `--repeat` timed passes (default 5; the saved runs used 10)
against the same server, deleting `scratch/` between passes. For each case it
keeps the median across passes. A category's or the overall `avg_ms` is the mean
of those per-case medians; `median_ms`, `p95_ms` and `max_ms` are taken over every
timed call (450 for 45 cases x 10 passes).

![MCP latency by category](img/latency-by-category.svg)

From `docs/bench/v0.11.0-dev-base.json` (no `--security`), 45 / 45 cases passed in
all 10 timed passes:

| Stat | Value |
|---|---|
| avg (mean of per-case medians) | 2.87 ms |
| median of all calls | 2.66 ms |
| p95 of all calls | 7.02 ms |
| max | 10.67 ms |
| Fastest category | safety, 1.26 ms (9 blocked writes and traversals) |
| Slowest category | search, 4.46 ms (8 `memory_search` cases) |

`memory_search` uses the in-process SQLite FTS5 index; ripgrep is only a
fallback when this Python's `sqlite3` lacks FTS5 (it did not on this host).
Search cases took about 3.5 times as long as the blocked safety cases in this
run (4.46 / 1.26 ms); across the four saved base runs the ratio was 3.1 to 3.5.
The safety cases are rejected by the path guards in `locus/mcp/palace.py`
before any file is read.

### Run-to-run spread

Four base runs and four `--security` runs were made in alternation on the same
host (the saved pair plus `docs/bench/repeats/`). Overall `avg_ms`:

| | min | max |
|---|---|---|
| base | 2.84 ms | 3.90 ms |
| `--security` | 4.07 ms | 4.23 ms |

One base run was about a third slower than the other three, so differences
smaller than about 1 ms between two single runs on this host are not
meaningful.

> Reproduce: `uv run scripts/bench-mcp.py --repeat 10 --json-out /tmp/mcp.json`

---

## Security layer overhead

`bench-mcp.py --security` gives the temporary copy a fresh
`locus-security.yaml`, an Ed25519 keypair and signatures for every file (through
the `locus-security` CLI), checks that `memory_read` output comes back tagged
`[TRUSTED]`, and then runs the same 45 cases against a server started with
`--security`. In that mode the server verifies a file's signature before
returning its content from `memory_read`, `memory_list` (for the listing's
`INDEX.md` or a file path) and `memory_batch`, verifies each hit file for
`memory_search`, and signs files after `memory_write` when the session has not
seen unverified input.

From the saved pair (`v0.11.0-dev-base.json` vs `v0.11.0-dev-security.json`),
with the range of the difference across all four pairs:

| Category | Cases | Base (ms) | --security (ms) | Difference, saved pair | Difference, 4 pairs |
|---|---|---|---|---|---|
| safety | 9 | 1.26 | 1.44 | +0.18 | -0.34 to +0.18 |
| navigation | 8 | 2.57 | 3.50 | +0.93 | +0.28 to +1.16 |
| batch | 5 | 2.64 | 4.23 | +1.59 | +0.56 to +1.59 |
| write | 4 | 2.95 | 4.21 | +1.26 | +0.55 to +1.56 |
| fidelity | 5 | 3.29 | 4.93 | +1.64 | +0.49 to +1.82 |
| edge | 6 | 3.36 | 4.69 | +1.33 | +0.53 to +1.33 |
| search | 8 | 4.46 | 6.79 | +2.33 | +0.67 to +2.48 |
| **overall avg** | 45 | 2.87 | 4.13 | +1.26 | +0.33 to +1.26 |

What the data supports:

- Blocked calls (safety) cost about the same with and without `--security`:
  they are rejected before any security code runs.
- Every other category was slower under `--security` in all four pairs, by
  roughly 0.3 to 2.5 ms per call on this host.
- Search showed the largest difference in the saved pair. Under `--security`
  each search hit's file is verified before its snippet is shown, which fits
  that, but this benchmark does not time the verification step on its own.
- For the batch category: the five batch cases read six real files between
  them (1.2 per case); the other paths are a missing file, a directory and a
  traversal, which are reported inline without verification.

What it does not support: a per-operation cost breakdown (SHA-256 vs Ed25519 vs
sidecar I/O), or any estimate for larger files or palaces. The fixture files are
21 to 67 lines.

> Reproduce: `uv run scripts/bench-mcp.py --repeat 10 --security --json-out /tmp/mcp-sec.json`
> (no setup needed; nothing is written outside the temporary copy).

---

## Version history

Overall `bench-mcp` results by version. The method and the host changed over
time, so read across rows with care:

| Run | Cases | Pass | Avg ms | p95 ms | Max ms | Method, host |
|---|---|---|---|---|---|---|
| v0.7.1 (reconstructed) | 40 | 40/40 | 6.8 | 15.8 | 24.3 | Not a saved run, see below |
| v0.8.0 | 45 | 45/45 | 6.6 | 15.4 | 15.8 | Single pass, host not recorded, search on ripgrep |
| v0.9.0-base | 45 | 45/45 | 4.7 | 13.8 | 15.9 | Single pass, host not recorded, search on ripgrep |
| v0.9.0-security | 45 | 45/45 | 4.9 | 10.3 | 14.1 | Single pass, host not recorded, search on ripgrep |
| v0.11.0-dev-base | 45 | 45/45 | 2.87 | 7.02 | 10.67 | Warm-up + 10 passes, mean of medians; host above; search on FTS5 |
| v0.11.0-dev-security | 45 | 45/45 | 4.13 | 9.50 | 17.01 | Same as above, with `--security` |

![MCP latency trend](img/latency-trend.svg)

- `v0.7.1.json` was added in the v0.8.0 release commit with the numbers
  `generate-charts.py` used as its hard-coded fallback. No raw output from a
  v0.7.1 run is in the repo, and its timestamp is a placeholder. The file is
  marked `"reconstructed": true`.
- Before v0.11.0-dev, each run was one pass with no warm-up, so the first
  `memory_search` call also paid for building the index.
- The v0.9.0 search cases ran against ripgrep; `memory_search` moved to FTS5
  later, and the search cases were rewritten for it.
- The drop from v0.9.0 to v0.11.0-dev mixes a different host, a different
  method and different code. It is not evidence that the server got faster.

---

## Reproducing

```sh
# Install dev dependencies (includes matplotlib)
uv sync --extra dev

# 45-case MCP smoke test: temp copy, 1 warm-up + 5 timed passes by default
uv run scripts/bench-mcp.py
uv run scripts/bench-mcp.py --repeat 10 --security

# Save versioned results to docs/bench/vX.Y.Z.json
uv run scripts/bench-mcp.py --repeat 10 --version 0.11.0-base
uv run scripts/bench-mcp.py --repeat 10 --security --version 0.11.0-security

# Palace vs flat comparison (also runs on temp copies)
uv run scripts/bench-compare.py --json-out docs/bench/compare-v0.11.0.json

# Regenerate the three charts in docs/img/ from docs/bench/
uv run scripts/generate-charts.py
```

Both benchmark scripts copy the fixtures from `tests/fixtures/palace/` and
`tests/fixtures/flat-palace/` into a temporary directory and point
`XDG_CACHE_HOME` there, so they never write into the repository or your recall
cache.
