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


class TestEmptyTypeKey:
    def test_fix_never_duplicates_an_empty_type(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_text("---\ntype:\ntitle: Note\n---\nBody.\n")
        assert fix_text(load_doc(tmp_path, note), TYPE_MAP, _FixedDates(None)) is None

    def test_empty_type_is_not_reported_fixable(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_text("---\ntype:\ntitle: Note\n---\nBody.\n")
        (violation,) = [v for v in lint_root(tmp_path, TYPE_MAP) if v.rule == "okf.type-missing"]
        assert not violation.fixable
        assert "present but empty" in violation.message

    def test_absent_type_is_still_fixable(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_text("---\ntitle: Note\n---\nBody.\n")
        (violation,) = [v for v in lint_root(tmp_path, TYPE_MAP) if v.rule == "okf.type-missing"]
        assert violation.fixable


class TestEmptyArchiveStatus:
    CONFIG = ConformConfig(types={".": "Reference"}, archive_globs=["archive/*"])

    def _note(self, tmp_path: Path, status_line: str) -> Path:
        (tmp_path / "archive").mkdir()
        note = tmp_path / "archive" / "old.md"
        note.write_text(f"---\ntype: Reference\n{status_line}---\nBody.\n")
        return note

    def test_empty_status_is_not_promised_a_fix(self, tmp_path: Path) -> None:
        note = self._note(tmp_path, "status:\n")
        (violation,) = [
            v for v in lint_root(tmp_path, self.CONFIG) if v.rule == "locus.archive-status"
        ]
        assert not violation.fixable
        assert fix_text(load_doc(tmp_path, note), self.CONFIG, _FixedDates(None)) is None

    def test_absent_status_is_fixable_and_fixed(self, tmp_path: Path) -> None:
        note = self._note(tmp_path, "")
        (violation,) = [
            v for v in lint_root(tmp_path, self.CONFIG) if v.rule == "locus.archive-status"
        ]
        assert violation.fixable
        fixed = fix_text(load_doc(tmp_path, note), self.CONFIG, _FixedDates(None))
        assert fixed is not None and "status: deprecated" in fixed


class TestFlowMappingGenerated:
    def test_flow_mapping_parses_to_a_dict(self) -> None:
        from locus.recall.frontmatter import parse_mapping

        assert parse_mapping("generated: { by: process:x/1 }") == {
            "generated": {"by": "process:x/1"}
        }
        assert parse_mapping("verified: [{by: human:a, at: 2026-01-01}]") == {
            "verified": [{"by": "human:a", "at": "2026-01-01"}]
        }

    def test_flow_list_keeps_quoted_commas_and_apostrophes(self) -> None:
        from locus.recall.frontmatter import parse_mapping

        assert parse_mapping('tags: ["a, b", don\'t]') == {"tags": ["a, b", "don't"]}

    def test_flow_generated_without_at_is_linted(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_text("---\ntype: Reference\ngenerated: { by: process:x/1 }\n---\nBody.\n")
        assert "okf.generated-at" in rules(lint_root(tmp_path, ConformConfig()))

    def test_flow_generated_without_by_is_linted(self, tmp_path: Path) -> None:
        note = tmp_path / "note.md"
        note.write_text("---\ntype: Reference\ngenerated: {at: 2026-01-01}\n---\nBody.\n")
        assert "okf.generated-by" in rules(lint_root(tmp_path, ConformConfig()))

    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("generated: { by: x }", "generated: { by: x, at: 2026-01-02 }"),
            ("generated: {by: x}", "generated: {by: x, at: 2026-01-02}"),
        ],
    )
    def test_fix_fills_flow_generated_at(self, tmp_path: Path, line: str, expected: str) -> None:
        note = tmp_path / "note.md"
        note.write_text(f"---\ntype: Reference\n{line}\n---\nBody.\n")
        fixed = fix_text(load_doc(tmp_path, note), ConformConfig(), _FixedDates("2026-01-02"))
        assert fixed == f"---\ntype: Reference\n{expected}\n---\nBody.\n"


class TestVerifiedShapesAgree:
    """lint and recall accept the same ``verified`` shapes."""

    CASES = [
        # (verified block, lint passes, recall tier)
        ("verified:\n  - by: human:alice\n", True, "human-reviewed"),
        ("verified:\n  by: human:alice\n", True, "human-reviewed"),
        ("verified: { by: human:alice }\n", True, "human-reviewed"),
        ("verified:\n  - by: process:x/1\n", True, "machine-confirmed"),
        ("verified: human:alice\n", False, "unverified"),
        ("verified: [human:alice]\n", False, "unverified"),
    ]

    @pytest.mark.parametrize(("block", "lint_ok", "tier"), CASES)
    def test_lint_and_recall_agree(
        self, tmp_path: Path, block: str, lint_ok: bool, tier: str
    ) -> None:
        from locus.recall.index import extract_document

        text = f"---\ntype: Reference\n{block}---\nBody.\n"
        note = tmp_path / "note.md"
        note.write_text(text)
        lint_rules = rules(lint_root(tmp_path, ConformConfig()))
        assert ("okf.verified-actor" not in lint_rules) is lint_ok
        assert extract_document(tmp_path, note, text, 0.0).tier == tier
