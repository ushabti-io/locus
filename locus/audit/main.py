"""locus-audit CLI entrypoint."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .model import AuditResult, AuditSummary, RoomResult
from .scanner import (
    collect_room_signals,
    compute_global_feedback,
    count_feedback,
    discover_rooms,
    enrich_with_metrics,
    is_within,
    load_metrics,
    room_parts,
    score_room,
)
from .report import render_markdown, write_reports


def _matches_room_filter(room_dir: Path, palace_path: Path, room_filter: str) -> bool:
    """Segment-based --room match on the palace-relative room path.

    ``projects/api`` matches that room and rooms nested under it; a trailing
    segment such as ``api`` matches any room whose path ends in ``api``.
    ``projects/ap`` matches nothing (no partial segments).
    """
    want = room_parts(room_filter)
    if not want:
        return True
    have = room_parts(room_dir.relative_to(palace_path).as_posix())
    return is_within(have, want) or have[-len(want):] == want


def run_audit(palace_path: Path, room_filter: str | None = None) -> AuditResult:
    palace_path = palace_path.resolve()
    # Seconds precision, Z suffix (spec/health-report-format.md).
    audited_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    index = palace_path / "INDEX.md"
    index_lines = sum(1 for _ in index.open("r", errors="replace")) if index.exists() else 0

    runs = load_metrics(palace_path)

    room_dirs, unstructured = discover_rooms(palace_path)
    if room_filter:
        room_dirs = [r for r in room_dirs if _matches_room_filter(r, palace_path, room_filter)]

    rooms: list[RoomResult] = []
    for room_dir in sorted(room_dirs):
        signals = collect_room_signals(room_dir)
        enrich_with_metrics(room_dir, palace_path, signals, runs)
        rel_path = room_dir.relative_to(palace_path).as_posix()
        status, actions = score_room(signals, rel_path)
        rooms.append(RoomResult(
            path=rel_path,
            status=status,
            signals=signals,
            actions=actions,
        ))

    summary = AuditSummary(
        total_rooms=len(rooms),
        critical=sum(1 for r in rooms if r.status == "critical"),
        degraded=sum(1 for r in rooms if r.status == "degraded"),
        stale=sum(1 for r in rooms if r.status == "stale"),
        healthy=sum(1 for r in rooms if r.status == "healthy"),
        unstructured_dirs=unstructured,
        metrics_runs_analysed=len(runs),
    )
    summary.global_pass_rate, summary.global_fail_rate = compute_global_feedback(runs)
    summary.rated_runs, summary.pass_runs, _ = count_feedback(runs)

    # Build prioritised action items (critical first, then degraded)
    action_items = []
    priority = 1
    for status in ("critical", "degraded", "stale"):
        for room in rooms:
            if room.status == status:
                for action in room.actions:
                    action_items.append({
                        "priority": priority,
                        "status": status,
                        "room": room.path,
                        "action": action,
                    })
                    priority += 1

    # INDEX.md oversize action
    if index_lines > 50:
        action_items.append({
            "priority": priority,
            "status": "warning",
            "room": "INDEX.md",
            "action": (
                f"INDEX.md {index_lines} lines (limit: 50). "
                "Trim it or split it into sub-indices."
            ),
        })
        priority += 1

    # Unstructured directories action (spec/audit-algorithm.md:127)
    if unstructured > 0:
        action_items.append({
            "priority": priority,
            "status": "warning",
            "room": "(unstructured)",
            "action": (
                f"{unstructured} director{'y contains' if unstructured == 1 else 'ies contain'} "
                f".md files but {'lacks' if unstructured == 1 else 'lack'} a <dirname>.md main "
                "file. Add a main file or restructure into a proper room."
            ),
        })

    return AuditResult(
        audited_at=audited_at,
        palace_path=str(palace_path),
        index_lines=index_lines,
        rooms=rooms,
        summary=summary,
        action_items=action_items,
        has_metrics=bool(runs),
    )


def cli() -> None:
    parser = argparse.ArgumentParser(
        prog="locus-audit",
        description="Audit a Locus memory palace and generate a health report.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {importlib.metadata.version('locus-mcp')}",
    )
    parser.add_argument(
        "--palace",
        required=True,
        type=Path,
        help="Path to the palace root directory.",
    )
    parser.add_argument(
        "--room",
        default=None,
        help=(
            "Scope audit to a room path relative to the palace root "
            "(matches whole path segments; nested rooms are included)."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="output_json",
        help="Print JSON report to stdout instead of markdown.",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Print report without writing to _metrics/.",
    )

    args = parser.parse_args()

    result = run_audit(args.palace, room_filter=args.room)

    if args.output_json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(render_markdown(result))

    if not args.no_write:
        md_path, json_path = write_reports(result, args.palace.resolve())
        # Keep stdout pure JSON under --json so it can be piped to a parser.
        out = sys.stderr if args.output_json else sys.stdout
        print("\nReports written:", file=out)
        print(f"  {md_path}", file=out)
        print(f"  {json_path}", file=out)


if __name__ == "__main__":
    cli()
