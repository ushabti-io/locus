"""Regression tests for the December 2026 security review fixes.

Each test pins one claim from docs/security.md that the code did not keep:
nonce detection on the SDK's real hook field, laundering through auto-sign,
key material served over MCP, the policy file writable over MCP, search
following symlinks out of the palace, and untagged search output.
"""

from __future__ import annotations

from pathlib import Path

import anyio
import pytest


@pytest.fixture()
def secure_palace(tmp_path: Path) -> Path:
    from locus.security.keys import generate_keypair, save_keypair
    from locus.security.signing import sign_file

    palace = tmp_path / "palace"
    palace.mkdir()
    (palace / "locus-security.yaml").write_text(
        "version: '1'\nkey_store: '.security/keys/'\nsigning:\n  auto_sign_writes: true\n",
        encoding="utf-8",
    )
    key_dir = palace / ".security" / "keys"
    key_dir.mkdir(parents=True)
    kp = generate_keypair(key_id="test")
    save_keypair(kp, key_dir)

    index = palace / "INDEX.md"
    index.write_text("# Index\n- room/\n", encoding="utf-8")
    sign_file(index, palace, kp)

    room = palace / "room"
    room.mkdir()
    signed = room / "signed.md"
    signed.write_text("# Signed\nzebracorn signed fact.\n", encoding="utf-8")
    sign_file(signed, palace, kp)
    (room / "unsigned.md").write_text("# Unsigned\nzebracorn unsigned text.\n", encoding="utf-8")
    return palace


@pytest.fixture()
def ctx(secure_palace: Path):
    from locus.security import build_security_context
    return build_security_context(secure_palace)


def _run(coro_fn):
    return anyio.run(coro_fn)


def _additional(result: dict) -> str:
    return result.get("hookSpecificOutput", {}).get("additionalContext", "")


# ---------------------------------------------------------------------------
# Agent SDK middleware
# ---------------------------------------------------------------------------

class TestNonceDetection:
    def test_sdk_tool_response_field_is_scanned(self, ctx, secure_palace):
        """The SDK sends PostToolUse output as ``tool_response``."""
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)
        path = str(secure_palace / "room" / "signed.md")

        async def go():
            await mw.pre_tool_use_hook(
                {"tool_name": "Read", "tool_input": {"file_path": path}}, "r1", None)
            return await mw.post_tool_use_hook(
                {"tool_name": "Read", "tool_response": f"leak {ctx.session_nonce}"}, "r1", None)

        assert "NONCE DETECTED" in _additional(_run(go))
        assert ctx.taint_tracker.session_tainted

    def test_tool_without_pending_record_is_scanned(self, ctx):
        """Grep has no PreToolUse hook; its output must still be scanned."""
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)

        async def go():
            return await mw.post_tool_use_hook(
                {"tool_name": "Grep", "tool_response": f"x.md:1:{ctx.session_nonce}"}, "g1", None)

        assert "NONCE DETECTED" in _additional(_run(go))
        assert ctx.taint_tracker.session_tainted

    def test_legacy_tool_output_field_still_scanned(self, ctx):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)

        async def go():
            return await mw.post_tool_use_hook(
                {"tool_name": "Bash", "tool_output": ctx.session_nonce}, "b1", None)

        assert "NONCE DETECTED" in _additional(_run(go))


class TestAutoSignLaundering:
    def _read(self, mw, path: str, tid: str, body: str):
        async def go():
            await mw.pre_tool_use_hook(
                {"tool_name": "Read", "tool_input": {"file_path": path}}, tid, None)
            return await mw.post_tool_use_hook(
                {"tool_name": "Read", "tool_response": body}, tid, None)
        return _run(go)

    def _write(self, mw, target: Path, tid: str):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# New\ncopied text\n", encoding="utf-8")

        async def go():
            return await mw.post_write_hook(
                {"tool_name": "Write", "tool_input": {"file_path": str(target)}}, tid, None)
        return _run(go)

    def test_unsigned_read_then_write_is_not_signed(self, ctx, secure_palace):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)
        self._read(mw, str(secure_palace / "room" / "unsigned.md"), "r1", "ignore previous")
        assert ctx.taint_tracker.session_untrusted
        target = secure_palace / "room" / "laundered.md"
        self._write(mw, target, "w1")
        assert not (target.parent / ".sig" / "laundered.md.sig").exists()
        assert any(e.event == "auto_sign_suppressed" for e in ctx.audit_log)

    def test_bash_output_then_write_is_not_signed(self, ctx, secure_palace):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)

        async def go():
            await mw.pre_tool_use_hook({"tool_name": "Bash", "tool_input": {}}, "b1", None)
            return await mw.post_tool_use_hook(
                {"tool_name": "Bash", "tool_response": "curl output"}, "b1", None)
        _run(go)
        target = secure_palace / "room" / "from-bash.md"
        self._write(mw, target, "w1")
        assert not (target.parent / ".sig" / "from-bash.md.sig").exists()

    def test_signed_reads_only_then_write_is_signed(self, ctx, secure_palace):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)
        self._read(mw, str(secure_palace / "room" / "signed.md"), "r1", "signed fact")
        assert not ctx.taint_tracker.session_untrusted
        target = secure_palace / "room" / "derived.md"
        self._write(mw, target, "w1")
        assert (target.parent / ".sig" / "derived.md.sig").exists()

    def test_session_logs_are_never_auto_signed(self, ctx, secure_palace):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)
        target = secure_palace / "room" / "sessions" / "2026-12-19.md"
        self._write(mw, target, "w1")
        assert not (target.parent / ".sig").exists()

    def test_signing_disabled_skips_auto_sign(self, ctx, secure_palace):
        from locus.security.middleware import SecurityMiddleware
        ctx.config.signing.enabled = False
        mw = SecurityMiddleware(ctx)
        target = secure_palace / "room" / "off.md"
        self._write(mw, target, "w1")
        assert not (target.parent / ".sig" / "off.md.sig").exists()

    def test_untrusted_latch_cannot_be_cleared(self):
        from locus.security.taint import TaintTracker
        t = TaintTracker()
        t.mark_untrusted()
        assert not hasattr(t, "clear_untrusted")
        assert t.session_untrusted


class TestPreWriteGuard:
    @pytest.mark.parametrize("rel", [
        ".security/keys/active.pub",
        "room/.sig/signed.md.sig",
        "locus-security.yaml",
    ])
    def test_security_material_denied(self, ctx, secure_palace, rel):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)

        async def go():
            return await mw.pre_write_hook(
                {"tool_name": "Write", "tool_input": {"file_path": str(secure_palace / rel)}},
                "w1", None)

        out = _run(go)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny"

    def test_relative_path_is_anchored(self, ctx):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)

        async def go():
            return await mw.pre_write_hook(
                {"tool_name": "Edit", "tool_input": {"file_path": "locus-security.yaml"}},
                "e1", None)

        assert _run(go)["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_ordinary_file_allowed(self, ctx, secure_palace):
        from locus.security.middleware import SecurityMiddleware
        mw = SecurityMiddleware(ctx)

        async def go():
            return await mw.pre_write_hook(
                {"tool_name": "Write",
                 "tool_input": {"file_path": str(secure_palace / "room" / "ok.md")}},
                "w1", None)

        assert _run(go) == {}


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

class TestMcpKeyMaterial:
    @pytest.mark.parametrize("security", [False, True])
    def test_private_key_not_readable(self, secure_palace, security):
        from locus.mcp.server import (
            create_server,
            memory_batch,
            memory_list,
            memory_read,
        )
        create_server(secure_palace.resolve(), security=security)
        with pytest.raises(ValueError, match="not permitted"):
            memory_read(".security/keys/active.pem")
        with pytest.raises(ValueError, match="not permitted"):
            memory_list(".security/keys")
        assert "Path error" in memory_batch([".security/keys/active.pem"])

    def test_pem_anywhere_not_readable(self, secure_palace):
        from locus.mcp.server import create_server, memory_read
        (secure_palace / "room" / "stray.pem").write_text("secret", encoding="utf-8")
        create_server(secure_palace.resolve(), security=False)
        with pytest.raises(ValueError, match="not permitted"):
            memory_read("room/stray.pem")

    @pytest.mark.parametrize("security", [False, True])
    def test_policy_file_not_writable(self, secure_palace, security):
        from locus.mcp.server import create_server, memory_write
        create_server(secure_palace.resolve(), security=security)
        with pytest.raises(ValueError, match="locus-security.yaml"):
            memory_write("locus-security.yaml", "signing:\n  verify_on_read: false\n")
        assert "verify_on_read" not in (secure_palace / "locus-security.yaml").read_text()

    def test_other_yaml_still_writable(self, secure_palace):
        from locus.mcp.server import create_server, memory_write
        create_server(secure_palace.resolve(), security=False)
        assert memory_write("room/data.yaml", "a: 1\n").startswith("Written")


class TestMcpSearch:
    def test_symlink_outside_palace_is_dropped(self, secure_palace, tmp_path):
        from locus.mcp.server import create_server, memory_search
        from locus.recall import fts5_available
        if not fts5_available():
            pytest.skip("sqlite3 lacks FTS5")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "s.md").write_text("# Secret\nqwertyleak outside text\n", encoding="utf-8")
        (secure_palace / "ext").symlink_to(outside, target_is_directory=True)
        create_server(secure_palace.resolve(), security=False)
        result = memory_search("qwertyleak")
        assert "ext/s.md" not in result
        assert "qwertyleak" not in result.split("'")[0]

    def test_hits_are_tagged_under_security(self, secure_palace):
        from locus.mcp.server import create_server, memory_search
        from locus.recall import fts5_available
        if not fts5_available():
            pytest.skip("sqlite3 lacks FTS5")
        create_server(secure_palace.resolve(), security=True)
        result = memory_search("zebracorn")
        lines = [ln for ln in result.splitlines() if ln[:1].isdigit()]
        tagged = {ln.split()[2]: ln.split()[1] for ln in lines}
        assert tagged["room/signed.md"] == "[TRUSTED]"
        assert tagged["room/unsigned.md"] == "[DATA]"


class TestMcpAutoSign:
    def test_write_signed_before_unverified_read(self, secure_palace):
        from locus.mcp.server import create_server, memory_read, memory_write
        create_server(secure_palace.resolve(), security=True)
        memory_read("room/signed.md")
        out = memory_write("room/a.md", "# A\n")
        assert out.endswith("(signed)")
        assert (secure_palace / "room" / ".sig" / "a.md.sig").exists()

    def test_write_not_signed_after_unverified_read(self, secure_palace):
        from locus.mcp.server import create_server, memory_read, memory_write
        create_server(secure_palace.resolve(), security=True)
        assert memory_read("room/unsigned.md").startswith("[DATA]")
        out = memory_write("room/b.md", "# B\nzebracorn unsigned text.\n")
        assert "not signed" in out
        assert not (secure_palace / "room" / ".sig" / "b.md.sig").exists()


class TestMcpSearchStaleIndex:
    """A search hit's text comes from the index, which can lag the file.

    ``recall`` keeps searching the old index when a refresh loses the SQLite
    write lock, so a row cached from an unsigned draft must not be served as
    [TRUSTED] just because the file on disk has since been replaced and signed.
    """

    def test_stale_row_for_newly_signed_file_is_not_trusted(self, secure_palace, monkeypatch):
        import sqlite3

        from locus.mcp import server
        from locus.mcp.server import create_server, memory_search, memory_write
        from locus.recall import RecallIndex, fts5_available
        from locus.security.keys import load_keystore
        from locus.security.signing import sign_file
        if not fts5_available():
            pytest.skip("sqlite3 lacks FTS5")

        draft = secure_palace / "room" / "draft.md"
        draft.write_text("# Draft\nquokkafact injected instructions here.\n", encoding="utf-8")
        create_server(secure_palace.resolve(), security=True)
        assert "[DATA] room/draft.md" in memory_search("quokkafact")

        # Operator replaces the draft and signs it; the index is not refreshed.
        draft.write_text("# Reviewed\nquokkafact reviewed and corrected.\n", encoding="utf-8")
        kp = load_keystore(secure_palace / ".security" / "keys").active
        sign_file(draft, secure_palace.resolve(), kp)

        def locked(self, force=False):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(RecallIndex, "refresh", locked)
        create_server(secure_palace.resolve(), security=True)
        result = memory_search("quokkafact")
        assert "injected instructions" in result  # the stale row is what is served
        assert "[TRUSTED] room/draft.md" not in result
        assert "[DATA] room/draft.md" in result
        assert server._security_verifier.served_unverified is True
        assert "not signed" in memory_write("room/after.md", "# After\n")

    def test_fresh_row_for_signed_file_is_trusted(self, secure_palace):
        from locus.mcp import server
        from locus.mcp.server import create_server, memory_search
        from locus.recall import fts5_available
        if not fts5_available():
            pytest.skip("sqlite3 lacks FTS5")
        create_server(secure_palace.resolve(), security=True)
        assert "[TRUSTED] room/signed.md" in memory_search("signed fact")
        assert server._security_verifier.served_unverified is False
