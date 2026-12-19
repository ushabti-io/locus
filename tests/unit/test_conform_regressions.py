"""Regression tests for ``locus lint`` / ``locus index`` bugs found in review.

Each class pins one bug: the test fails on the code before its fix.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest

from locus.conform import ConformConfig, fix_text, generate_root, lint_root, load_doc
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

    CASES: ClassVar[list[tuple[str, bool, str]]] = [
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


def _palace(tmp_path: Path) -> Path:
    root = tmp_path / "palace"
    (root / "global" / "toolchain").mkdir(parents=True)
    (root / "projects" / "app").mkdir(parents=True)
    (root / "global" / "toolchain" / "toolchain.md").write_text("# Toolchain\n\nTools.\n")
    (root / "projects" / "app" / "app.md").write_text("# App\n\nThe app.\n")
    return root


class TestSubIndexedPalace:
    def test_index_refuses_and_leaves_root_untouched(self, tmp_path: Path, capsys) -> None:
        from locus.conform.main import index_main

        root = _palace(tmp_path)
        pointer = (
            "# Palace\n\nScope.\n\n| Index | Path |\n|---|---|\n"
            "| Global | `global/INDEX.md` |\n"
        )
        (root / "INDEX.md").write_text(pointer)
        (root / "global" / "INDEX.md").write_text("# Global\n")

        assert index_main(["--root", str(root)]) == 1
        assert "sub-indices" in capsys.readouterr().err
        assert (root / "INDEX.md").read_text() == pointer
        assert index_main(["--root", str(root), "--check"]) == 1

    def test_project_sub_index_is_detected(self, tmp_path: Path) -> None:
        from locus.conform.generate import IndexError_

        root = _palace(tmp_path)
        (root / "INDEX.md").write_text("# Palace\n")
        (root / "projects" / "app" / "INDEX.md").write_text("# App rooms\n")
        with pytest.raises(IndexError_, match="projects/app/INDEX.md"):
            generate_root(root)

    def test_okf_index_in_a_room_is_not_a_sub_index(self, tmp_path: Path) -> None:
        from locus.conform.generate import palace_sub_indices

        root = _palace(tmp_path)
        (root / "global" / "index.md").write_text("# Global\n")
        assert palace_sub_indices(root) == []


class TestRoomDescriptions:
    def test_frontmatter_description_is_used_whole(self, tmp_path: Path) -> None:
        from locus.conform.generate import render_palace_index

        root = _palace(tmp_path)
        long = (
            "Node IPs. K3s versions | ports, and every deployed service endpoint "
            "across the cluster, listed with the namespace that owns it and the "
            "date it was last checked."
        )
        (root / "global" / "toolchain" / "toolchain.md").write_text(
            f"---\ndescription: {long}\n---\n# Toolchain\n\nOther text.\n"
        )
        row = next(
            line
            for line in render_palace_index(root).splitlines()
            if line.startswith("| `toolchain`")
        )
        assert row == f"| `toolchain` | {long.replace('|', chr(92) + '|')} | `global/toolchain/` |"

    @pytest.mark.parametrize(
        ("paragraph", "expected"),
        [
            ("Build tools, e.g. uv and ruff. Also more.", "Build tools, e.g. uv and ruff."),
            ("Config, i.e. the toml files. More.", "Config, i.e. the toml files."),
            ("Logs, caches, etc. live here. More.", "Logs, caches, etc. live here."),
            ("Postgres vs. SQLite trade-offs. More.", "Postgres vs. SQLite trade-offs."),
        ],
    )
    def test_first_sentence_skips_abbreviations(
        self, tmp_path: Path, paragraph: str, expected: str
    ) -> None:
        from locus.conform.generate import render_palace_index

        root = _palace(tmp_path)
        (root / "global" / "toolchain" / "toolchain.md").write_text(
            f"# Toolchain\n\n{paragraph}\n"
        )
        assert f"| `toolchain` | {expected} |" in render_palace_index(root)


class TestPalaceIndexReadIsCaseExact:
    def test_existing_index_is_read_through_has_file(self, tmp_path: Path, monkeypatch) -> None:
        # Stand-in for a case-insensitive filesystem where root/"INDEX.md"
        # would open an OKF index.md: if has_file says no, nothing is read.
        from locus.conform import generate

        root = _palace(tmp_path)
        (root / "INDEX.md").write_text("# Borrowed Title\n\nBorrowed scope.\n")
        monkeypatch.setattr(generate, "has_file", lambda directory, name: False)
        content = generate.render_palace_index(root)
        assert "Borrowed" not in content
        assert content.startswith("# Palace\n")


class TestScaffoldIndexIsCurrent:
    def test_locus_init_palace_passes_index_check(self, tmp_path: Path) -> None:
        from locus.conform.main import index_main
        from locus.scaffold import init_main

        palace = tmp_path / "palace"
        assert init_main([str(palace)]) == 0
        assert index_main(["--root", str(palace), "--check"]) == 0

    def test_shipped_example_palace_passes_index_check(self) -> None:
        from locus.conform.main import index_main
        from locus.scaffold import template_path

        assert index_main(["--root", str(template_path("example-palace")), "--check"]) == 0


class TestLintKindOverride:
    def test_kind_palace_downgrades_missing_type(self, tmp_path: Path) -> None:
        from locus.conform.main import lint_main

        (tmp_path / "note.md").write_text("# Note\n\nBody.\n")
        assert lint_main(["--root", str(tmp_path), "--check"]) == 1
        assert lint_main(["--root", str(tmp_path), "--check", "--kind", "palace"]) == 0

    def test_lint_root_accepts_kind(self, tmp_path: Path) -> None:
        (tmp_path / "note.md").write_text("# Note\n\nBody.\n")
        (violation,) = lint_root(tmp_path, ConformConfig(), "palace")
        assert violation.severity == "warning"
