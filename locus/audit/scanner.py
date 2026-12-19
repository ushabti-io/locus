"""Palace scanner — collects per-room signals from files and _metrics/.

Algorithm defined in spec/audit-algorithm.md.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from .model import RoomSignals, RoomResult, AuditSummary


def _count_lines(path: Path) -> int:
    try:
        return sum(1 for _ in path.open("r", errors="replace"))
    except OSError:
        return 0


_STALE_DAYS = 90


def _is_recent(ts_str: str | None) -> bool:
    """Return True if ts_str is an ISO 8601 timestamp within the last _STALE_DAYS days."""
    if not ts_str:
        return False
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        cutoff = datetime.now(timezone.utc) - timedelta(days=_STALE_DAYS)
        return dt >= cutoff
    except (ValueError, AttributeError):
        return False


_SESSION_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def _days_ago(path: Path) -> float:
    """Age in days of a session log.

    Uses the date in the filename (``YYYY-MM-DD.md``, optionally followed by a
    suffix such as ``YYYY-MM-DD-topic.md``) when it parses, because mtime is
    reset by git checkouts, copies and editors. Falls back to file mtime.
    """
    m = _SESSION_DATE_RE.match(path.name)
    if m:
        try:
            d = date.fromisoformat(m.group(1))
            start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
            return max(0.0, (datetime.now(timezone.utc) - start).total_seconds() / 86400)
        except ValueError:
            pass
    try:
        mtime = path.stat().st_mtime
        age = datetime.now(timezone.utc).timestamp() - mtime
        return age / 86400
    except OSError:
        return 0.0


def room_parts(path: str | Path) -> tuple[str, ...]:
    """Split a palace-relative path into its segments (POSIX or native separators)."""
    text = str(path).replace("\\", "/").strip("/")
    return tuple(p for p in PurePosixPath(text).parts if p not in ("", "."))


def is_within(path_parts: tuple[str, ...], room: tuple[str, ...]) -> bool:
    """True if path_parts is room itself or lies under it (segment match, not prefix)."""
    return bool(room) and path_parts[: len(room)] == room


def discover_rooms(palace_root: Path) -> tuple[list[Path], int]:
    """Return (room_dirs, unstructured_count).

    A room dir contains a <dirname>.md main file.
    _metrics/ and sessions/ are excluded from discovery.
    """
    rooms: list[Path] = []
    unstructured = 0

    skip = {"_metrics", "sessions", "archived"}

    for d in palace_root.rglob("*/"):
        if d == palace_root:
            continue
        # Use palace-relative parts so a palace stored under e.g. ~/sessions/
        # or /archived/ still discovers its rooms.
        if any(part in skip for part in d.relative_to(palace_root).parts):
            continue
        main = d / f"{d.name}.md"
        if main.exists():
            rooms.append(d)
        elif any(d.glob("*.md")):
            unstructured += 1

    return rooms, unstructured


def collect_room_signals(room_dir: Path) -> RoomSignals:
    sig = RoomSignals()
    main = room_dir / f"{room_dir.name}.md"

    sig.main_lines = _count_lines(main) if main.exists() else 0

    specialty = [
        f for f in room_dir.glob("*.md")
        if f != main and f.name != "sessions"
    ]
    sig.specialty_files = len(specialty)
    sig.max_specialty_lines = max((_count_lines(f) for f in specialty), default=0)

    sessions_dir = room_dir / "sessions"
    if sessions_dir.exists():
        archived = sessions_dir / "archived"
        logs = [f for f in sessions_dir.glob("*.md")
                if not (archived.exists() and f.is_relative_to(archived))]
        sig.session_log_count = len(logs)
        if logs:
            sig.oldest_session_days = max(_days_ago(f) for f in logs)

    return sig


def load_metrics(palace_root: Path) -> list[dict]:
    metrics_dir = palace_root / "_metrics"
    if not metrics_dir.exists():
        return []
    runs = []
    for f in metrics_dir.glob("*.json"):
        if f.name.startswith("audit-"):
            continue
        try:
            data = json.loads(f.read_text())
            if isinstance(data, dict):
                runs.append(data)
        except (json.JSONDecodeError, OSError):
            pass
    return runs


def _read_path_parts(fr: dict, run: dict, palace_root: Path) -> tuple[str, ...] | None:
    """Return the palace-relative segments of a files_read entry, or None.

    Accepts both record shapes: palace-relative ``path`` (0.11.0+) and the
    older absolute ``path``. Absolute paths are made relative to the audited
    palace root, or to the run's own ``palace_path`` (the palace may have
    moved since the run).
    """
    raw = fr.get("path")
    if not isinstance(raw, str) or not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        return room_parts(raw)
    roots = [palace_root]
    rp = run.get("palace_path")
    if isinstance(rp, str) and rp:
        roots.append(Path(rp))
    for root in roots:
        for candidate_root in (root, root.resolve()):
            try:
                return room_parts(p.relative_to(candidate_root).as_posix())
            except ValueError:
                continue
    return None


def _run_touches(run: dict, room: tuple[str, ...], palace_root: Path) -> bool:
    for fr in run.get("files_read", []) or []:
        if not isinstance(fr, dict):
            continue
        parts = _read_path_parts(fr, run, palace_root)
        if parts is not None and is_within(parts, room):
            return True
    return False


def enrich_with_metrics(
    room_dir: Path,
    palace_root: Path,
    signals: RoomSignals,
    runs: list[dict],
) -> None:
    """Populate retrieval/feedback signals from metrics runs."""
    room = room_parts(room_dir.relative_to(palace_root).as_posix())

    touching = [r for r in runs if _run_touches(r, room, palace_root)]
    if not touching:
        return

    # retrieval_depth_avg: Type A runs only (per spec/audit-algorithm.md)
    type_a = [r for r in touching if r.get("query_type") == "A"]
    if type_a:
        depths = [r["retrieval_depth"] for r in type_a if "retrieval_depth" in r]
        if depths:
            signals.retrieval_depth_avg = sum(depths) / len(depths)

    lines = [r["total_lines"] for r in touching if "total_lines" in r]
    if lines:
        signals.lines_loaded_avg = sum(lines) / len(lines)

    signals.has_recent_metrics = any(_is_recent(r.get("started_at")) for r in touching)

    feedback = [
        r["feedback"] for r in touching
        if r.get("feedback") is not None
    ]
    if feedback:
        total = len(feedback)
        signals.feedback_pass_rate = sum(1 for f in feedback if f.get("quality") == "pass") / total
        signals.feedback_fail_rate = sum(1 for f in feedback if f.get("quality") == "fail") / total


def score_room(signals: RoomSignals, room: str = "this room") -> tuple[str, list[str]]:
    """Return (status, actions) for a room given its signals.

    ``room`` is the palace-relative room path, used in the action text.
    Action wording follows spec/health-report-format.md: the observed value,
    the limit or threshold, then what to do.
    """
    actions: list[str] = []
    consolidate = f"Run `/locus-consolidate {room}`"

    # Critical conditions
    if signals.main_lines > 200:
        actions.append(
            f"main file {signals.main_lines} lines (limit: 200). {consolidate}."
        )
    if signals.max_specialty_lines > 300:
        actions.append(
            f"largest specialty file {signals.max_specialty_lines} lines (limit: 300). "
            "Split it into smaller specialty files."
        )
    if signals.feedback_fail_rate is not None and signals.feedback_fail_rate > 0.3:
        actions.append(
            f"feedback fail rate {signals.feedback_fail_rate:.0%} (limit: 30%). "
            "Review room structure and its INDEX.md description."
        )

    if actions:
        return "critical", actions

    # Degraded conditions
    if signals.main_lines > 150:
        actions.append(
            f"main file {signals.main_lines} lines (threshold: 150). "
            f"{consolidate} before it reaches the 200-line limit."
        )
    if signals.session_log_count > 5:
        actions.append(
            f"{signals.session_log_count} unprocessed session logs (threshold: 5). {consolidate}."
        )
    if signals.oldest_session_days is not None and signals.oldest_session_days > 30:
        actions.append(
            f"oldest session log {signals.oldest_session_days:.0f} days old (threshold: 30). "
            "Archive or consolidate stale session logs."
        )
    if signals.retrieval_depth_avg is not None and signals.retrieval_depth_avg > 3.5:
        actions.append(
            f"avg retrieval depth {signals.retrieval_depth_avg:.1f} for Type A queries "
            "(threshold: 3.5). Improve the INDEX.md description for this room."
        )
    if signals.feedback_fail_rate is not None and signals.feedback_fail_rate > 0.15:
        actions.append(
            f"feedback fail rate {signals.feedback_fail_rate:.0%} (threshold: 15%). "
            "Review room structure and its INDEX.md description."
        )

    if actions:
        return "degraded", actions

    # Stale: no sessions, no metrics in last 90 days, tiny main file
    if signals.session_log_count == 0 and not signals.has_recent_metrics and signals.main_lines < 10:
        return "stale", [(
            f"no session logs, no metrics in {_STALE_DAYS} days, main file "
            f"{signals.main_lines} lines. Consider archiving or deleting this room."
        )]

    return "healthy", []


def count_feedback(runs: list[dict]) -> tuple[int, int, int]:
    """Return (rated_runs, pass_count, fail_count) across all runs."""
    feedback = [r["feedback"] for r in runs if isinstance(r.get("feedback"), dict)]
    return (
        len(feedback),
        sum(1 for f in feedback if f.get("quality") == "pass"),
        sum(1 for f in feedback if f.get("quality") == "fail"),
    )


def compute_global_feedback(runs: list[dict]) -> tuple[float | None, float | None]:
    feedback = [r["feedback"] for r in runs if r.get("feedback") is not None]
    if not feedback:
        return None, None
    total = len(feedback)
    pass_rate = sum(1 for f in feedback if f.get("quality") == "pass") / total
    fail_rate = sum(1 for f in feedback if f.get("quality") == "fail") / total
    return pass_rate, fail_rate
