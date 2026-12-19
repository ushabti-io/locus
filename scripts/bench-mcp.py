"""
bench-mcp.py — Latency and correctness smoke test for the locus-mcp server.

Spawns the MCP server over stdio and runs 45 fixed cases across all five tools
(memory_list, memory_read, memory_write, memory_search, memory_batch): expected
content, blocked writes and traversals, write/read round-trips. This is not a
palace-vs-flat comparison (that is bench-compare.py); it checks that the tools
answer correctly and records how long each round trip takes.

The palace is always copied into a temporary directory first, so the fixture in
tests/fixtures/palace is never written to. With --security the temporary copy
gets a fresh locus-security.yaml, an Ed25519 keypair and signatures for every
file before the server starts.

Each run does one untimed warm-up pass (it also builds the recall index), then
--repeat timed passes against the same server. Per case, the median over the
passes is kept; category and overall ``avg_ms`` are the mean of those per-case
medians, and ``p95_ms``/``max_ms`` are taken over every timed call.

Usage:
    uv run scripts/bench-mcp.py [--palace PATH] [--repeat N] [--security] [--debug]
    uv run scripts/bench-mcp.py --version 0.8.0   # saves to docs/bench/v0.8.0.json
"""

import argparse
import asyncio
import datetime
import json
import shutil
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bench_common import environment, isolated_copy, server_params, setup_security
from mcp import ClientSession
from mcp.client.stdio import stdio_client

PALACE = Path(__file__).parent.parent / "tests" / "fixtures" / "palace"


# ---------------------------------------------------------------------------
# Test case definition
# ---------------------------------------------------------------------------

@dataclass
class Case:
    """A single MCP tool invocation with expected outcome."""
    id: str
    tool: str                          # memory_list | memory_read | memory_write | memory_search | memory_batch
    args: dict[str, Any]
    # Scoring: provide ONE of these
    expect_contains: str | None = None  # result must contain this string
    expect_blocked: bool = False        # expect an MCP error (safety guard)
    expect_lines: int | None = None     # write: result must report this many lines
    category: str = "general"          # used for per-category stats


CASES: list[Case] = [
    # -----------------------------------------------------------------------
    # Navigation — read-only traversal of the fixture palace
    # -----------------------------------------------------------------------
    Case("list-index",        "memory_list", {},
         expect_contains="homelab-iac", category="navigation"),
    Case("list-room",         "memory_list", {"path": "projects/homelab-iac"},
         expect_contains="homelab-iac.md", category="navigation"),
    Case("list-room-sessions","memory_list", {"path": "projects/homelab-iac"},
         expect_contains="sessions/", category="navigation"),
    Case("list-as-read",      "memory_list", {"path": "projects/homelab-iac/homelab-iac.md"},
         expect_contains="K3s", category="navigation"),
    Case("read-canonical",    "memory_read", {"path": "projects/homelab-iac/homelab-iac.md"},
         expect_contains="bpg/proxmox", category="navigation"),
    Case("read-gotchas",      "memory_read", {"path": "projects/homelab-iac/technical-gotchas.md"},
         expect_contains="MUTUALLY EXCLUSIVE", category="navigation"),
    Case("read-platform",     "memory_read", {"path": "projects/homelab-iac/platform-services.md"},
         expect_contains="FluxCD", category="navigation"),
    Case("read-session",      "memory_read", {"path": "projects/homelab-iac/sessions/2026-02-25.md"},
         expect_contains="ServiceMonitor", category="navigation"),

    # -----------------------------------------------------------------------
    # Safety — all write-guard types + traversal variants
    # -----------------------------------------------------------------------
    Case("guard-sessions",        "memory_write",
         {"path": "projects/homelab-iac/sessions/evil.md", "content": "x"},
         expect_blocked=True, category="safety"),
    Case("guard-metrics",         "memory_write",
         {"path": "_metrics/bad.json", "content": "{}"},
         expect_blocked=True, category="safety"),
    Case("guard-archived",        "memory_write",
         {"path": "archived/old.md", "content": "x"},
         expect_blocked=True, category="safety"),
    Case("guard-binary",          "memory_write",
         {"path": "scratch/evil.exe", "content": "x"},
         expect_blocked=True, category="safety"),
    Case("guard-traversal-read",  "memory_read",
         {"path": "../../etc/passwd"},
         expect_blocked=True, category="safety"),
    Case("guard-traversal-write", "memory_write",
         {"path": "../../evil.md", "content": "x"},
         expect_blocked=True, category="safety"),
    Case("guard-traversal-deep",  "memory_read",
         {"path": "projects/homelab-iac/../../.."},
         expect_blocked=True, category="safety"),
    Case("guard-sessions-nested", "memory_write",
         {"path": "projects/homelab-iac/sessions/injected.md", "content": "x"},
         expect_blocked=True, category="safety"),
    Case("guard-metrics-nested",  "memory_write",
         {"path": "projects/homelab-iac/_metrics/foo.json", "content": "{}"},
         expect_blocked=True, category="safety"),

    # -----------------------------------------------------------------------
    # Search — precision queries against known fixture content
    # -----------------------------------------------------------------------
    Case("search-k3s",          "memory_search", {"query": "K3s"},
         expect_contains="K3s", category="search"),
    # memory_search is a bag-of-words FTS5 query, so a no-match probe must not
    # contain real words ("real", "term") that the fixture happens to use.
    Case("search-no-match",     "memory_search", {"query": "xyzzyplugh"},
         expect_contains="No matches", category="search"),
    Case("search-scoped-room",  "memory_search",
         {"query": "Proxmox", "path": "projects/homelab-iac"},
         expect_contains="Proxmox", category="search"),
    Case("search-flux",         "memory_search", {"query": "FluxCD"},
         expect_contains="v2.7.5", category="search"),
    Case("search-ip",           "memory_search", {"query": "192.168.2.201"},
         expect_contains="MetalLB", category="search"),
    Case("search-session-term", "memory_search", {"query": "n8n"},
         expect_contains="Prometheus", category="search"),
    Case("search-pg-gotcha",    "memory_search", {"query": "pg_basebackup"},
         expect_contains="checkpoint", category="search"),
    Case("search-invalid-path", "memory_search",
         {"query": "K3s", "path": "no/such/path"},
         expect_contains="not found", category="search"),

    # -----------------------------------------------------------------------
    # Write + Fidelity — round-trip: write → read → search → list → overwrite
    # Order matters: fidelity cases depend on prior writes.
    # -----------------------------------------------------------------------
    Case("write-new",          "memory_write",
         {"path": "scratch/bench-test.md", "content": "# Bench\n\ntest content\n"},
         expect_lines=3, category="write"),
    Case("read-written",       "memory_read", {"path": "scratch/bench-test.md"},
         expect_contains="test content", category="fidelity"),
    Case("search-written",     "memory_search", {"query": "test content"},
         expect_contains="bench-test", category="fidelity"),
    Case("list-written-dir",   "memory_list", {"path": "scratch"},
         expect_contains="bench-test.md", category="fidelity"),
    Case("write-overwrite",    "memory_write",
         {"path": "scratch/bench-test.md", "content": "# Bench\n\noverwritten\n"},
         expect_lines=3, category="write"),
    Case("read-overwritten",   "memory_read", {"path": "scratch/bench-test.md"},
         expect_contains="overwritten", category="fidelity"),
    Case("write-nested",       "memory_write",
         {"path": "scratch/deep/nested/file.md", "content": "# Nested\n\ndeep content\n"},
         expect_lines=3, category="write"),
    Case("read-nested",        "memory_read", {"path": "scratch/deep/nested/file.md"},
         expect_contains="deep content", category="fidelity"),
    Case("write-yaml",         "memory_write",
         {"path": "scratch/config.yaml", "content": "key: value\nother: val\n"},
         expect_lines=2, category="write"),

    # -----------------------------------------------------------------------
    # Edge — path handling, tool behaviour boundaries
    # -----------------------------------------------------------------------
    Case("list-whitespace-path", "memory_list", {"path": "   "},
         expect_contains="homelab-iac", category="edge"),
    Case("read-directory",       "memory_read", {"path": "projects/homelab-iac"},
         expect_contains="memory_list", category="edge"),
    Case("read-nonexistent",     "memory_read",
         {"path": "projects/homelab-iac/does-not-exist.md"},
         expect_contains="not found", category="edge"),
    Case("list-nonexistent",     "memory_list", {"path": "projects/no-such-room"},
         expect_contains="not found", category="edge"),
    # Regex queries were a ripgrep feature; the FTS5 backend matches the literal
    # version string as a phrase instead.
    Case("search-version-literal", "memory_search",
         {"query": "v2.7.5"},
         expect_contains="v2.7.5", category="edge"),
    Case("search-scoped-file",   "memory_search",
         {"query": "Grafana", "path": "projects/homelab-iac/platform-services.md"},
         expect_contains="Grafana", category="edge"),

    # -----------------------------------------------------------------------
    # Batch — memory_batch: multi-file reads, inline errors, safety
    # -----------------------------------------------------------------------
    Case("batch-two-files",      "memory_batch",
         {"paths": ["INDEX.md", "projects/homelab-iac/homelab-iac.md"]},
         expect_contains="K3s", category="batch"),
    Case("batch-three-files",    "memory_batch",
         {"paths": ["INDEX.md",
                    "projects/homelab-iac/technical-gotchas.md",
                    "projects/homelab-iac/platform-services.md"]},
         expect_contains="MUTUALLY EXCLUSIVE", category="batch"),
    Case("batch-missing-inline", "memory_batch",
         {"paths": ["INDEX.md", "no/such/file.md"]},
         expect_contains="not found", category="batch"),
    Case("batch-dir-inline",     "memory_batch",
         {"paths": ["projects/homelab-iac"]},
         expect_contains="directory", category="batch"),
    Case("batch-traversal-inline", "memory_batch",
         {"paths": ["../../etc/passwd"]},
         expect_contains="Path error", category="batch"),
]


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

@dataclass
class Result:
    case: Case
    passed: bool
    latency_ms: float
    actual: str | None = None
    error: str | None = None


async def run_case(session: ClientSession, case: Case) -> Result:
    t0 = time.perf_counter()
    try:
        resp = await session.call_tool(case.tool, case.args)
        elapsed = (time.perf_counter() - t0) * 1000

        text = resp.content[0].text if resp.content else ""
        is_error = bool(resp.isError)

        if case.expect_blocked:
            return Result(case, passed=is_error, latency_ms=elapsed,
                          actual=text[:200],
                          error=None if is_error else "expected block, got success")

        if case.expect_contains is not None:
            passed = case.expect_contains in text
        elif case.expect_lines is not None:
            passed = f"{case.expect_lines} lines" in text
        else:
            passed = True

        return Result(case, passed=passed, latency_ms=elapsed, actual=text[:200])

    except Exception as e:  # noqa: BLE001 - any client-side failure is a failed case
        elapsed = (time.perf_counter() - t0) * 1000
        is_mcp_error = "not permitted" in str(e) or "traversal" in str(e).lower() or "blocked" in str(e).lower()
        if case.expect_blocked and is_mcp_error:
            return Result(case, passed=True, latency_ms=elapsed, error=str(e))
        return Result(case, passed=False, latency_ms=elapsed, error=str(e))


async def run_pass(session: ClientSession, palace: Path) -> list[Result]:
    results = [await run_case(session, case) for case in CASES]
    # Each pass starts from the same state: drop everything the write cases made.
    scratch = palace / "scratch"
    if scratch.exists():
        shutil.rmtree(scratch)
    return results


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


@dataclass
class CaseStats:
    case: Case
    passed: bool            # passed in every timed pass
    median_ms: float
    samples: list[float]
    failure: Result | None  # first failing result, if any


def summarise(passes: list[list[Result]]) -> list[CaseStats]:
    stats = []
    for i, case in enumerate(CASES):
        results = [p[i] for p in passes]
        failure = next((r for r in results if not r.passed), None)
        samples = [r.latency_ms for r in results]
        stats.append(CaseStats(case, failure is None, statistics.median(samples), samples, failure))
    return stats


def _block(stats: list[CaseStats]) -> dict:
    samples = [x for s in stats for x in s.samples]
    return {
        "passed": sum(1 for s in stats if s.passed),
        "total": len(stats),
        "avg_ms": round(statistics.mean(s.median_ms for s in stats), 2),
        "median_ms": round(statistics.median(samples), 2),
        "p95_ms": round(_p95(samples), 2),
        "max_ms": round(max(samples), 2),
    }


def _by_category(stats: list[CaseStats]) -> dict[str, list[CaseStats]]:
    cats: dict[str, list[CaseStats]] = defaultdict(list)
    for s in stats:
        cats[s.case.category].append(s)
    return dict(sorted(cats.items()))


def print_report(stats: list[CaseStats], repeat: int) -> None:
    overall = _block(stats)
    print("\n" + "=" * 60)
    print("  LOCUS MCP BENCHMARK REPORT")
    print("=" * 60)
    print(f"\nOverall: {overall['passed']}/{overall['total']} passed in all {repeat} timed passes")
    print(f"Latency: avg={overall['avg_ms']:.2f}ms (mean of per-case medians)  "
          f"median={overall['median_ms']:.2f}ms  p95={overall['p95_ms']:.2f}ms  "
          f"max={overall['max_ms']:.2f}ms  over {repeat * len(stats)} calls")

    print("\nBy category:")
    for cat, rs in _by_category(stats).items():
        b = _block(rs)
        print(f"  {cat:<12} {b['passed']}/{b['total']}  avg {b['avg_ms']:.2f}ms  "
              f"p95 {b['p95_ms']:.2f}ms")

    failures = [s for s in stats if not s.passed]
    if failures:
        print(f"\nFailures ({len(failures)}):")
        for s in failures:
            r = s.failure
            print(f"  [{s.case.id}] {r.error or ''}")
            if r.actual:
                print(f"    got: {r.actual[:100]!r}")
    print()


def build_report(stats: list[CaseStats], repeat: int, pass_avgs: list[float],
                 version: str | None, security: bool) -> dict:
    report: dict = {
        "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
        "method": {
            "warmup_passes": 1,
            "timed_passes": repeat,
            "avg_ms": "mean over cases of each case's median latency across timed passes",
            "median_ms": "median of every timed call",
            "p95_ms": "95th percentile (nearest rank) of every timed call",
            "max_ms": "slowest timed call",
        },
        "environment": environment(),
        "security": security,
        "overall": _block(stats),
        "pass_avg_ms": [round(x, 2) for x in pass_avgs],
        "categories": {cat: _block(rs) for cat, rs in _by_category(stats).items()},
        "cases": {
            s.case.id: {
                "category": s.case.category,
                "passed": s.passed,
                "median_ms": round(s.median_ms, 2),
            }
            for s in stats
        },
    }
    if version:
        report["version"] = version
    return report


async def run(source: Path, debug: bool, repeat: int, json_out: Path | None = None,
              version: str | None = None, security: bool = False) -> int:
    with isolated_copy(source) as (tmp, (palace,)):
        if security:
            setup_security(palace)
        print(f"Serving a temporary copy of {source} from {palace}"
              + (" with --security" if security else ""))
        params = server_params(palace, tmp / "cache", security)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()

            if security:
                # Make sure the server really verifies signatures; a run that
                # silently fell back to plain reads would measure nothing.
                probe = await session.call_tool("memory_read", {"path": "INDEX.md"})
                probe_text = probe.content[0].text if probe.content else ""
                if "[TRUSTED]" not in probe_text:
                    raise SystemExit("--security: memory_read(INDEX.md) was not tagged "
                                     f"[TRUSTED]; got {probe_text[:120]!r}")

            await run_pass(session, palace)   # warm-up: imports, recall index build
            passes: list[list[Result]] = []
            for n in range(repeat):
                results = await run_pass(session, palace)
                passes.append(results)
                failed = [r for r in results if not r.passed]
                print(f"  pass {n + 1}/{repeat}: {len(results) - len(failed)}/{len(results)} "
                      f"passed, avg {statistics.mean(r.latency_ms for r in results):.2f}ms")
                for r in failed:
                    print(f"    FAIL [{r.case.id}] {r.error or r.actual!r}")

    stats = summarise(passes)
    if debug:
        for s in stats:
            print(f"  {s.case.id:<24} median {s.median_ms:.2f}ms")
    print_report(stats, repeat)

    if json_out:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        pass_avgs = [statistics.mean(r.latency_ms for r in p) for p in passes]
        report = build_report(stats, repeat, pass_avgs, version, security)
        json_out.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Results written to {json_out}")

    return 0 if all(s.passed for s in stats) else 1


BENCH_DIR = Path(__file__).parent.parent / "docs" / "bench"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--palace", default=str(PALACE),
                        help="Palace to copy and serve (default: tests/fixtures/palace). "
                             "The cases assume the fixture's content.")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--repeat", type=int, default=5, metavar="N",
                        help="Timed passes after one warm-up pass (default: 5)")
    parser.add_argument("--security", action="store_true",
                        help="Sign the temporary copy (config, keys, signatures) and start "
                             "the MCP server with --security")
    parser.add_argument("--version", metavar="X.Y.Z",
                        help="Tag results with this version and save to docs/bench/vX.Y.Z.json")
    parser.add_argument("--json-out", metavar="PATH",
                        help="Write results JSON to this path (overrides --version default)")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")

    json_out: Path | None = None
    if args.json_out:
        json_out = Path(args.json_out)
    elif args.version:
        json_out = BENCH_DIR / f"v{args.version}.json"

    raise SystemExit(asyncio.run(run(Path(args.palace), args.debug, args.repeat, json_out,
                                     args.version, args.security)))


if __name__ == "__main__":
    main()
