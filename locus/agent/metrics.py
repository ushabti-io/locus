"""Metrics collection for Locus runs.

Tracks file reads via a PreToolUse hook — zero impact on agent output.
Schema defined in spec/metrics-schema.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any


def _sdk_version() -> str | None:
    try:
        return pkg_version("claude-agent-sdk")
    except Exception:
        return None


@dataclass
class FileRead:
    path: str          # palace-relative POSIX path when inside the palace, else as given
    lines: int | None  # None if line count unavailable (missing, unreadable, or not UTF-8 text)
    abs_path: str | None = None  # absolute path as passed to the Read tool


def _count_text_lines(p: Path) -> int | None:
    """Return the line count of a UTF-8 text file, or None if it is not valid UTF-8."""
    try:
        with p.open("r", encoding="utf-8", errors="strict") as fh:
            return sum(1 for _ in fh)
    except (OSError, UnicodeDecodeError):
        return None


def _palace_relative(file_path: str, palace_path: str) -> str:
    """Return file_path relative to palace_path (POSIX separators) if inside it."""
    try:
        p = Path(file_path)
        root = Path(palace_path)
        if not p.is_absolute():
            return p.as_posix()
        try:
            return p.relative_to(root).as_posix()
        except ValueError:
            return p.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return file_path


@dataclass
class RunMetrics:
    palace_path: str
    task: str
    model: str | None = None
    query_type: str | None = None  # "A" | "B" | "C" | "D" | None
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    finished_at: str | None = None
    files_read: list[FileRead] = field(default_factory=list)
    total_cost_usd: float | None = None
    suggestions: list[str] = field(default_factory=list)

    @property
    def retrieval_depth(self) -> int:
        return len(self.files_read)

    @property
    def total_lines(self) -> int:
        return sum(r.lines for r in self.files_read if r.lines is not None)

    @property
    def estimated_tokens(self) -> int:
        return self.total_lines * 15  # ~15 tokens/line heuristic (see spec/size-limits.md)

    def finish(self, cost_usd: float | None = None, model: str | None = None) -> None:
        self.finished_at = datetime.now(timezone.utc).isoformat()
        self.total_cost_usd = cost_usd
        if model:
            self.model = model
        self.suggestions = self.generate_suggestions()

    def generate_suggestions(self) -> list[str]:
        """Return structural suggestions based on retrieval health thresholds.

        Thresholds are defined in spec/metrics-schema.md.
        Returns an empty list when everything looks healthy.
        """
        suggestions: list[str] = []
        depth = self.retrieval_depth
        lines = self.total_lines

        if self.query_type == "A":
            if depth > 3:
                suggestions.append(
                    f"Type A query read {depth} files (threshold: 3). "
                    "INDEX.md room description may be too vague — agent had to explore before finding the answer."
                )
            if lines > 184:  # flat baseline from benchmark fixtures
                suggestions.append(
                    f"Type A query loaded {lines} lines (flat baseline: 184). "
                    "Consider splitting specialty files or pruning the room main file."
                )
        elif self.query_type in ("B", "C", "D"):
            if depth > 5:
                suggestions.append(
                    f"Query read {depth} files (threshold: 5). "
                    "Deep navigation detected — consider adding a sub-index or flattening nested rooms."
                )
        else:
            # No query type — apply conservative generic threshold
            if depth > 4:
                suggestions.append(
                    f"Agent read {depth} files. If this was a specific fact lookup, "
                    "INDEX.md descriptions may need more detail to guide navigation."
                )

        return suggestions

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1",
            "palace_path": self.palace_path,
            "task": self.task,
            "query_type": self.query_type,
            "agent": {
                "model": self.model,
                "sdk_version": _sdk_version(),
            },
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "retrieval_depth": self.retrieval_depth,
            "total_lines": self.total_lines,
            "estimated_tokens": self.estimated_tokens,
            "total_cost_usd": self.total_cost_usd,
            "files_read": [
                {"path": r.path, "abs_path": r.abs_path, "lines": r.lines}
                for r in self.files_read
            ],
            "feedback": None,
            "suggestions": self.suggestions,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def summary(self) -> str:
        lines = [
            "── Locus Run Metrics ──────────────────────────",
            f"  Palace:          {self.palace_path}",
            f"  Retrieval depth: {self.retrieval_depth} files",
            f"  Total lines:     {self.total_lines}",
            f"  Est. tokens:     {self.estimated_tokens}",
        ]
        if self.total_cost_usd is not None:
            lines.append(f"  Cost:            ${self.total_cost_usd:.4f}")
        lines.append("  Files read:")
        for r in self.files_read:
            line_str = f"{r.lines} lines" if r.lines is not None else "unknown"
            lines.append(f"    {r.path} ({line_str})")
        if self.suggestions:
            lines.append("  Suggestions:")
            for s in self.suggestions:
                lines.append(f"    · {s}")
        lines.append("────────────────────────────────────────────────")
        return "\n".join(lines)

    def default_output_path(self) -> Path:
        """Returns the default _metrics/ path within the palace."""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
        return Path(self.palace_path) / "_metrics" / f"{ts}.json"


class MetricsCollector:
    """Collects file-read metrics via a PreToolUse hook."""

    def __init__(self, metrics: RunMetrics) -> None:
        self._metrics = metrics

    async def hook(self, input_data: dict, tool_use_id: str, context: Any) -> dict:
        """PreToolUse hook — records Read tool calls, allows all tools to proceed."""
        if input_data.get("tool_name") != "Read":
            return {}

        tool_input = input_data.get("tool_input", {})
        file_path = tool_input.get("file_path", "")

        lines = None
        if file_path:
            try:
                p = Path(file_path)
                if p.is_file():
                    lines = _count_text_lines(p)
            except OSError:
                pass

        rel = _palace_relative(file_path, self._metrics.palace_path) if file_path else file_path
        self._metrics.files_read.append(
            FileRead(path=rel, lines=lines, abs_path=file_path or None)
        )
        return {}  # allow the tool to proceed
