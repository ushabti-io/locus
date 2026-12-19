"""
bench-compare.py — Palace vs flat context-load comparison via live MCP.

Runs the same 9 questions against two fixture palaces:
  - palace:      tests/fixtures/palace       (INDEX.md, one room, two specialty
                                              files, one session log)
  - flat-palace: tests/fixtures/flat-palace  (INDEX.md + one 184-line MEMORY.md)

For each question there are four arms:
  - palace         a scripted navigation path (memory_list, then memory_read of
                   the file known to hold the answer)
  - flat           memory_list, then memory_read of MEMORY.md
  - palace+search  memory_search with the question text, then memory_read of
                   the top hit
  - flat+search    the same two calls against the flat palace

"Lines" and "chars" count everything the tool calls returned. "Found" is a
substring check for a known answer string anywhere in those responses. The
scripted paths were written by someone who knew where each answer lives, so no
navigation decision is being tested; see docs/benchmarks.md, "What this does
and doesn't show".

Both palaces are copied to a temporary directory before the servers start.

Usage:
    uv run scripts/bench-compare.py [--json-out PATH]
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from bench_common import environment, isolated_copy, server_params
from mcp import ClientSession
from mcp.client.stdio import stdio_client

PALACE = Path(__file__).parent.parent / "tests" / "fixtures" / "palace"
FLAT = Path(__file__).parent.parent / "tests" / "fixtures" / "flat-palace"


# ---------------------------------------------------------------------------
# Scenario definition
# ---------------------------------------------------------------------------

Step = tuple[str, dict]  # (tool_name, args)


@dataclass
class Scenario:
    """A recall question with pre-defined navigation paths for each palace."""
    id: str
    question: str
    answer: str                 # string that must appear in responses to count as found
    palace_steps: list[Step]
    flat_steps: list[Step]
    note: str = ""              # optional annotation for the report
    kind: str = "specific"      # specific | session | broad


# Shared preamble: both palaces start with discovery
_PALACE_ROOM = [
    ("memory_list", {}),
    ("memory_list", {"path": "projects/homelab-iac"}),
]
_FLAT_ROOT = [
    ("memory_list", {}),
]


SCENARIOS: list[Scenario] = [
    # --- Specific queries: palace reads one targeted file ---

    Scenario(
        id="k3s-postgres",
        question="How do you configure K3s with external PostgreSQL?",
        answer="--datastore-endpoint",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/technical-gotchas.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),
    Scenario(
        id="grafana-version",
        question="What version of Grafana is deployed?",
        answer="12.3.3",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/platform-services.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),
    Scenario(
        id="1password-vip",
        question="What is the 1Password Connect VIP address?",
        answer="192.168.2.72",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/homelab-iac.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),
    Scenario(
        id="metallb-pool",
        question="What IP pool does MetalLB use?",
        answer="192.168.2.201-250",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/platform-services.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),
    Scenario(
        id="pg-checkpoint",
        question="How do you speed up pg_basebackup?",
        answer="--checkpoint=fast",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/technical-gotchas.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),
    Scenario(
        id="flux-bootstrap",
        question="How do you rotate the Flux bootstrap secret?",
        answer="kubectl patch",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/homelab-iac.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),
    Scenario(
        id="keycloak-realm",
        question="What is the Keycloak realm name and PostgreSQL VIP?",
        answer="homelab",
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/platform-services.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
    ),

    # --- Session query: the flat fixture deliberately omits the session log ---

    Scenario(
        id="session-n8n",
        question="What work was done in the most recent session?",
        answer="n8n",
        palace_steps=_PALACE_ROOM + [
            ("memory_list", {"path": "projects/homelab-iac/sessions"}),
            ("memory_read", {"path": "projects/homelab-iac/sessions/2026-02-25.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
        note="session-only: the session log was deliberately left out of the flat MEMORY.md",
        kind="session",
    ),

    # --- Broad query: needs two specialty files (palace's weak case) ---

    Scenario(
        id="broad-infra",
        question="List K3s gotchas AND all deployed service versions.",
        answer="--cluster-init",   # in gotchas; full answer spans both files
        palace_steps=_PALACE_ROOM + [
            ("memory_read", {"path": "projects/homelab-iac/technical-gotchas.md"}),
            ("memory_read", {"path": "projects/homelab-iac/platform-services.md"}),
        ],
        flat_steps=_FLAT_ROOT + [
            ("memory_read", {"path": "MEMORY.md"}),
        ],
        note="broad: palace loads two specialty files",
        kind="broad",
    ),
]


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

ARMS = ("palace", "flat", "palace_search", "flat_search")
ARM_LABELS = {
    "palace": "Palace",
    "flat": "Flat",
    "palace_search": "Palace+search",
    "flat_search": "Flat+search",
}


@dataclass
class RunResult:
    found: bool
    lines_loaded: int
    chars_loaded: int
    tool_calls: int
    latency_ms: float
    files_read: list[str]
    found_in_search: bool | None = None   # search arms: answer already in the search output


def _count_lines(text: str) -> int:
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


_HIT = re.compile(r"^1\. (?:\[[A-Z]+\] )?(\S+)  \[", re.MULTILINE)


async def _call(session: ClientSession, tool: str, args: dict) -> str:
    resp = await session.call_tool(tool, args)
    return resp.content[0].text if resp.content else ""


async def run_steps(session: ClientSession, steps: list[Step], answer: str,
                    log: dict[tuple, int]) -> RunResult:
    lines = chars = 0
    found = False
    files: list[str] = []
    t0 = time.perf_counter()
    for tool, args in steps:
        text = await _call(session, tool, args)
        n = _count_lines(text)
        log[(tool, json.dumps(args, sort_keys=True))] = n
        lines += n
        chars += len(text)
        found = found or answer in text
        if tool == "memory_read":
            files.append(args["path"])
    return RunResult(found, lines, chars, len(steps),
                     (time.perf_counter() - t0) * 1000, files)


async def run_search_first(session: ClientSession, question: str, answer: str) -> RunResult:
    """memory_search with the question verbatim, then memory_read of the top hit."""
    t0 = time.perf_counter()
    text = await _call(session, "memory_search", {"query": question})
    lines, chars, calls = _count_lines(text), len(text), 1
    in_search = answer in text
    files: list[str] = []
    m = _HIT.search(text)
    found = in_search
    if m:
        body = await _call(session, "memory_read", {"path": m.group(1)})
        lines += _count_lines(body)
        chars += len(body)
        calls += 1
        files.append(m.group(1))
        found = found or answer in body
    return RunResult(found, lines, chars, calls,
                     (time.perf_counter() - t0) * 1000, files, in_search)


@asynccontextmanager
async def mcp_session(palace: Path, cache: Path) -> AsyncIterator[ClientSession]:
    async with stdio_client(server_params(palace, cache)) as (read, write), \
            ClientSession(read, write) as session:
        await session.initialize()
        yield session


def _pct_saved(palace: float, flat: float) -> float:
    return 100 * (flat - palace) / flat if flat else 0.0


def _arm_summary(results: list[RunResult]) -> dict:
    n = len(results)
    return {
        "lines_total": sum(r.lines_loaded for r in results),
        "lines_avg": round(sum(r.lines_loaded for r in results) / n, 1),
        "chars_total": sum(r.chars_loaded for r in results),
        "calls_avg": round(sum(r.tool_calls for r in results) / n, 2),
        "found": sum(r.found for r in results),
        "count": n,
    }


def summarise(scenarios: list[Scenario], results: dict[str, list[RunResult]],
              logs: dict[str, dict[tuple, int]]) -> dict:
    summary: dict = {"all": {arm: _arm_summary(rs) for arm, rs in results.items()}}
    for kind in ("specific", "session", "broad"):
        idx = [i for i, s in enumerate(scenarios) if s.kind == kind]
        summary[kind] = {arm: _arm_summary([rs[i] for i in idx]) for arm, rs in results.items()}
    for key in ("all", "specific", "session", "broad"):
        block = summary[key]
        block["lines_saved_pct"] = round(
            _pct_saved(block["palace"]["lines_total"], block["flat"]["lines_total"]), 1)
        block["chars_saved_pct"] = round(
            _pct_saved(block["palace"]["chars_total"], block["flat"]["chars_total"]), 1)
    # If all nine questions came up in one session and every distinct call
    # were made only once (nothing re-read), how much would each side load?
    summary["one_session_distinct_calls"] = {
        arm: {"lines": sum(log.values()), "calls": len(log)} for arm, log in logs.items()
    }
    return summary


def print_report(scenarios: list[Scenario], results: dict[str, list[RunResult]],
                 summary: dict) -> None:
    W = 16
    print("\n" + "=" * 96)
    print("  CONTEXT LOAD: Palace vs Flat   (lines / calls / found)")
    print("=" * 96)
    print(f"{'Scenario':<{W}}" + "".join(f"{ARM_LABELS[a]:>20}" for a in ARMS))
    for i, s in enumerate(scenarios):
        cells = []
        for arm in ARMS:
            r = results[arm][i]
            cells.append(f"{r.lines_loaded:>5} / {r.tool_calls} / {'Y' if r.found else 'n'}")
        print(f"{s.id:<{W}}" + "".join(f"{c:>20}" for c in cells))
    print("-" * 96)
    for key in ("all", "specific", "session", "broad"):
        b = summary[key]
        n = b["palace"]["count"]
        print(f"{key + f' ({n})':<{W}}" + "".join(
            f"{b[a]['lines_avg']:>9.1f} avg, {b[a]['found']}/{n} found".rjust(20) for a in ARMS))
        print(f"{'':<{W}}  palace vs flat: {b['lines_saved_pct']:.1f}% fewer lines, "
              f"{b['chars_saved_pct']:.1f}% fewer chars")
    one = summary["one_session_distinct_calls"]
    print(f"\nOne session, each distinct call once: palace {one['palace']['lines']} lines "
          f"({one['palace']['calls']} calls), flat {one['flat']['lines']} lines "
          f"({one['flat']['calls']} calls)")
    print()


def build_report(scenarios: list[Scenario], results: dict[str, list[RunResult]],
                 summary: dict) -> dict:
    def arm(r: RunResult) -> dict:
        d = {
            "lines": r.lines_loaded,
            "chars": r.chars_loaded,
            "calls": r.tool_calls,
            "found": r.found,
            "files_read": r.files_read,
            "latency_ms": round(r.latency_ms, 1),
        }
        if r.found_in_search is not None:
            d["found_in_search_output"] = r.found_in_search
        return d

    return {
        "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
        "environment": environment(),
        "method": {
            "lines": "newline count of every tool response in the path",
            "found": "known answer string appears in any response (substring check)",
            "palace/flat": "scripted paths written with knowledge of where the answer is",
            "*_search": "memory_search(question verbatim), then memory_read of the top hit",
            "latency_ms": "single pass, includes MCP stdio round trips; not a latency benchmark",
        },
        "summary": summary,
        "scenarios": [
            {
                "id": s.id,
                "kind": s.kind,
                "question": s.question,
                "answer": s.answer,
                **{a: arm(results[a][i]) for a in ARMS},
            }
            for i, s in enumerate(scenarios)
        ],
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--palace", default=str(PALACE))
    parser.add_argument("--flat",   default=str(FLAT))
    parser.add_argument("--json-out", metavar="PATH",
                        help="Write results JSON to this file (read by generate-charts.py)")
    args = parser.parse_args()

    results: dict[str, list[RunResult]] = {a: [] for a in ARMS}
    logs: dict[str, dict[tuple, int]] = {"palace": {}, "flat": {}}
    with isolated_copy(Path(args.palace), Path(args.flat)) as (tmp, (palace, flat)):
        async with mcp_session(palace, tmp / "cache") as ps, mcp_session(flat, tmp / "cache") as fs:
            for s in SCENARIOS:
                results["palace"].append(await run_steps(ps, s.palace_steps, s.answer, logs["palace"]))
                results["flat"].append(await run_steps(fs, s.flat_steps, s.answer, logs["flat"]))
                results["palace_search"].append(await run_search_first(ps, s.question, s.answer))
                results["flat_search"].append(await run_search_first(fs, s.question, s.answer))

    summary = summarise(SCENARIOS, results, logs)
    print_report(SCENARIOS, results, summary)

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(build_report(SCENARIOS, results, summary), indent=2) + "\n")
        print(f"Results written to {out}")


if __name__ == "__main__":
    asyncio.run(main())
