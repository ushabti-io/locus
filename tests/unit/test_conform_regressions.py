"""Regression tests for ``locus lint`` / ``locus index`` bugs found in review.

Each class pins one bug: the test fails on the code before its fix.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from locus.conform import ConformConfig, fix_text, generate_root, lint_root, load_doc, write
from locus.conform.fix import GitDates, fix_root

TYPE_MAP = ConformConfig(types={".": "Reference"})


class _FixedDates(GitDates):
    def __init__(self, date: str | None = "2026-01-02T03:04:05+00:00") -> None:
        super().__init__()
        self.date = date

    def first_commit(self, file: Path) -> str | None:
        return self.date


def rules(violations) -> list[str]:
    return [violation.rule for violation in violations]


class TestCrlfSurvivesFix:
    def test_fix_root_keeps_crlf_bytes(self, tmp_path: Path) -> None:
        original = b"---\r\ntitle: Note\r\n---\r\n# Note\r\n\r\nBody line.\r\n"
        note = tmp_path / "note.md"
        note.write_bytes(original)

        changed = fix_root(tmp_path, TYPE_MAP, _FixedDates(None))

        assert changed == [note]
        assert note.read_bytes() == (
            b"---\r\ntitle: Note\r\ntype: Reference\r\n---\r\n# Note\r\n\r\nBody line.\r\n"
        )

    def test_new_block_on_crlf_file_is_crlf(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_bytes(b"# Note\r\n\r\nBody.\r\n")
        fix_root(tmp_path, TYPE_MAP, _FixedDates(None))
        data = note.read_bytes()
        assert data.startswith(b"---\r\ntype: Reference\r\n---\r\n")
        assert b"\n" not in data.replace(b"\r\n", b"")

    def test_second_fix_is_a_no_op(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_bytes(b"---\r\ntitle: Note\r\n---\r\nBody.\r\n")
        fix_root(tmp_path, TYPE_MAP, _FixedDates(None))
        first = note.read_bytes()
        assert fix_root(tmp_path, TYPE_MAP, _FixedDates(None)) == []
        assert note.read_bytes() == first
