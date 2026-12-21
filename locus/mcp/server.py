"""Locus MCP server — exposes the memory palace via the Model Context Protocol.

Tools
-----
memory_list   List the palace index or a room's files.
memory_read   Read any file within the palace.
memory_write  Atomically write a file within the palace (guarded).
memory_search Ranked full-text search across the palace or a sub-path.
memory_batch  Read several palace files in one call.
"""

from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from locus.mcp.palace import assert_readable, assert_writable, safe_resolve
from locus.recall import RecallError, fts5_available
from locus.recall import recall as _recall
from locus.recall.index import _SKIP_DIR_NAMES, iter_markdown
from locus.utils import has_exact_file

log = logging.getLogger("locus.mcp.server")

# The palace root is injected at server startup via `create_server()`.
_palace_root: Path | None = None

# Optional security verifier — injected via create_server(security=True).
_security_verifier: "_SecurityVerifier | None" = None

mcp = FastMCP("locus")


def _root() -> Path:
    if _palace_root is None:
        raise RuntimeError("Palace root not initialised — call create_server() first.")
    return _palace_root


def _key_store() -> Path | None:
    """The configured key store when security is on, else None."""
    if _security_verifier is None:
        return None
    return _security_verifier.config.key_store_path


def _readable(rel_path: str) -> Path:
    """Resolve ``rel_path`` inside the palace and refuse key material."""
    root = _root()
    target = safe_resolve(root, rel_path)
    assert_readable(root, target, _key_store())
    return target


# ---------------------------------------------------------------------------
# memory_list
# ---------------------------------------------------------------------------

@mcp.tool()
def memory_list(path: str = "") -> str:
    """List the palace index or the files within a room.

    Call without ``path`` (or with an empty string) to retrieve ``INDEX.md``,
    the top-level routing table for the palace.  Pass a relative room path
    (e.g. ``"global/networking"``) to list the markdown files in that room.
    """
    root = _root()
    log.debug("memory_list path=%r", path or "(index)")

    if not path or path.strip() == "":
        index = root / "INDEX.md"
        # Exact-name check: on a case-insensitive filesystem is_file() would
        # also accept an OKF index.md and serve it as the palace index.
        if has_exact_file(root, "INDEX.md"):
            log.debug("returning INDEX.md (%d bytes)", index.stat().st_size)
            content = _read_bounded(index, "INDEX.md")
            if _security_verifier is not None:
                content = _security_verifier.tag_content(index, "INDEX.md", content)
            return content
        log.warning("INDEX.md not found at palace root: %s", root)
        return f"No INDEX.md found at palace root: {root}"

    target = _readable(path)

    if target.is_file():
        log.debug("memory_list returning file contents: %s", target)
        content = _read_bounded(target, path)
        if _security_verifier is not None:
            content = _security_verifier.tag_content(target, path, content)
        return content

    if not target.is_dir():
        log.info("memory_list: path not found: %s", path)
        return f"Path not found: {path}"

    entries = sorted(target.iterdir())
    log.debug("memory_list listing %d entries in %s", len(entries), target)
    lines = [f"# {target.relative_to(root)}\n"]
    for entry in entries:
        rel = entry.relative_to(root)
        kind = "/" if entry.is_dir() else ""
        lines.append(f"- {rel}{kind}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# memory_read
# ---------------------------------------------------------------------------

@mcp.tool()
def memory_read(path: str) -> str:
    """Read a file from the palace.

    ``path`` is relative to the palace root (e.g. ``"global/networking/networking.md"``).
    Returns the full file contents as a string, prefixed with [TRUSTED] or [DATA]
    when the security system is active.
    """
    _root()  # fail fast if the server was not initialised
    log.debug("memory_read path=%r", path)
    target = _readable(path)

    if not target.exists():
        log.info("memory_read: file not found: %s", path)
        return f"File not found: {path}"
    if target.is_dir():
        log.info("memory_read: path is a directory: %s", path)
        return f"'{path}' is a directory — use memory_list to browse it."

    content = _read_bounded(target, path)

    if _security_verifier is not None:
        content = _security_verifier.tag_content(target, path, content)

    return content


# ---------------------------------------------------------------------------
# memory_write
# ---------------------------------------------------------------------------

@mcp.tool()
def memory_write(path: str, content: str) -> str:
    """Write content to a file within the palace.

    ``path`` is relative to the palace root.  The write is atomic (write to a
    temp file, then rename).  Writes to ``_metrics/``, ``sessions/``,
    ``archived/``, ``.sig/``, ``.security/`` and ``locus-security.yaml`` are
    rejected, as are non-text file extensions.

    Creates parent directories as needed.
    """
    root = _root()
    log.debug("memory_write path=%r len=%d", path, len(content))
    target = safe_resolve(root, path)
    assert_writable(root, target, _key_store())  # raises ValueError (logged by FastMCP) if blocked

    byte_len = len(content.encode("utf-8"))
    if byte_len > _MAX_WRITE_BYTES:
        raise ValueError(
            f"Content too large ({byte_len:,} bytes, limit {_MAX_WRITE_BYTES:,} bytes)"
        )

    target.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write via temp file in same directory (same filesystem).
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            delete=False,
            suffix=".tmp",
        ) as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        tmp_path.replace(target)
    except Exception as exc:
        log.error("memory_write failed for %s: %s", path, exc)
        if tmp is not None:
            try:
                Path(tmp.name).unlink(missing_ok=True)
            except Exception:
                pass
        raise

    lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    log.info("memory_write: wrote %d lines to %s", lines, path)

    note = ""
    if _security_verifier is not None:
        note = _security_verifier.maybe_sign_write(target, path)

    return f"Written {lines} lines to {path}{note}"


# ---------------------------------------------------------------------------
# memory_search
# ---------------------------------------------------------------------------

@mcp.tool()
def memory_search(query: str, path: str = "") -> str:
    """Ranked full-text search across the palace (or a sub-path).

    Backed by the same SQLite FTS5 index as ``locus recall``: bm25 with the
    title and description weighted above the body, ties broken by trust tier
    (human-reviewed first) and then by ``modified`` (newest first).  The
    query is treated as a bag of words.  Returns up to 20 hits, each with the
    relative path, title, trust tier, a ``STALE`` flag when ``stale_after``
    has passed or ``status`` is ``deprecated``, the modified date, and the
    body line that matches the most query terms.  Session logs and
    ``type: Journal`` files are included.

    ``path`` narrows the search to a specific room, subdirectory, or file.
    When this Python's sqlite3 lacks FTS5, or the index cannot be opened or
    queried, the tool falls back to a literal, case-insensitive line search
    with ripgrep (or Python when ``rg`` is not installed) over the same files
    the index covers; those matches come back in file order.
    Queries over 200 characters are rejected by every backend.
    """
    root = _root()
    log.debug("memory_search query=%r path=%r", query, path or "(palace root)")
    if len(query) > _MAX_QUERY_LEN:
        return f"Query too long ({len(query)} chars, max {_MAX_QUERY_LEN})"
    search_root = _readable(path) if path and path.strip() else root

    if not search_root.exists():
        log.info("memory_search: search path not found: %s", path)
        return f"Search path not found: {path}"

    if fts5_available():
        try:
            result = _search_index(query, search_root, root)
            log.debug("memory_search: fts5 backend, %d result lines", result.count("\n"))
            return result
        except RecallError as exc:
            log.warning("memory_search: index unavailable (%s); falling back", exc)

    try:
        result = _search_rg(query, search_root, root)
        log.debug("memory_search: rg backend, %d result lines", result.count("\n"))
    except FileNotFoundError:
        log.info("memory_search: rg not found, falling back to Python re")
        result = _search_python(query, search_root, root)
        log.debug("memory_search: python backend, %d result lines", result.count("\n"))
    if _security_verifier is not None and not result.startswith("No matches"):
        # Fallback output mixes lines from many files without per-file
        # verification, so the whole result is unverified.
        result = _security_verifier.tag_unverified(result)
    return result


def _inside_palace(palace_root: Path, rel: str) -> Path | None:
    """Return the resolved file for ``rel`` if it stays inside the palace.

    The recall index follows symlinked directories, so a hit can name a file
    whose real location is outside the palace.  Such hits are dropped, and so
    is key material, matching what ``memory_read`` would refuse.
    """
    try:
        target = safe_resolve(palace_root, rel)
        assert_readable(palace_root, target, _key_store())
    except ValueError:
        return None
    return target


def _search_index(query: str, search_root: Path, palace_root: Path) -> str:
    """FTS5-backed ranked search over the palace, scoped to ``search_root``."""
    if len(query) > _MAX_QUERY_LEN:
        return f"Query too long ({len(query)} chars, max {_MAX_QUERY_LEN})"
    scope = search_root.relative_to(palace_root).as_posix() if search_root != palace_root else None
    hits = _recall(query, [palace_root], k=_MAX_SEARCH_HITS, include_journal=True, scope=scope)
    if not hits:
        return f"No matches for '{query}'"

    lines: list[str] = []
    number = 0
    for hit in hits:
        target = _inside_palace(palace_root, hit.path)
        if target is None:
            log.warning("memory_search: dropping hit outside the palace: %s", hit.path)
            continue
        tag = ""
        show_text = True
        if _security_verifier is not None:
            tag, show_text = _security_verifier.hit_tag(target, hit.path, hit.content_hash)
            tag += " "
        number += 1
        flags = hit.tier + (", STALE" if hit.stale else "")
        lines.append(
            f"{number}. {tag}{hit.path}  [{flags}]  {hit.title}  (modified {hit.modified[:10]})"
        )
        if not show_text:
            continue
        if hit.description:
            lines.append(f"   {hit.description}")
        if hit.snippet:
            lines.append(f"   {hit.snippet}")
    if not lines:
        return f"No matches for '{query}'"
    return "\n".join(lines)


def _search_rg(query: str, search_root: Path, palace_root: Path) -> str:
    """Ripgrep-backed search (JSON output for unambiguous path parsing)."""
    import json as _json

    if len(query) > _MAX_QUERY_LEN:
        return f"Query too long ({len(query)} chars, max {_MAX_QUERY_LEN})"
    # --fixed-strings: the query is natural language, not a pattern, and a
    # regex from an MCP client is a ReDoS and error-message vector.
    # --ignore-case matches the Python fallback.  rg
    # already skips hidden directories (.sig/, .security/); the globs skip
    # the tooling and pipeline directories the recall index skips too.
    excludes = [f"--glob=!{name}" for name in sorted(_SKIP_DIR_NAMES)]
    result = subprocess.run(
        [
            "rg",
            "--type", "md",
            "--json",
            "--fixed-strings",
            "--ignore-case",
            "--context", "1",
            "--max-count", "5",
            "--max-filesize", "500K",
            *excludes,
            "--", query,
            str(search_root),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if not result.stdout.strip():
        return f"No matches for '{query}'"

    lines: list[str] = []
    prev_path: str | None = None

    for raw_line in result.stdout.splitlines():
        try:
            obj = _json.loads(raw_line)
        except _json.JSONDecodeError:
            continue

        kind = obj.get("type")
        if kind == "begin":
            path = obj["data"]["path"]["text"]
            try:
                rel = str(Path(path).relative_to(palace_root))
            except ValueError:
                rel = path
            if prev_path and prev_path != rel:
                lines.append("--")
            prev_path = rel

        elif kind in ("match", "context"):
            data = obj["data"]
            path = data["path"]["text"]
            try:
                rel = str(Path(path).relative_to(palace_root))
            except ValueError:
                rel = path
            lineno = data["line_number"]
            text = data["lines"]["text"].rstrip("\n")
            sep = ":" if kind == "match" else "-"
            lines.append(f"{rel}{sep}{lineno}{sep}{text}")

        if len(lines) >= 200:
            break

    return "\n".join(lines) if lines else f"No matches for '{query}'"


_MAX_READ_BYTES = 500_000   # 500 KB — palace files should be tiny
_MAX_WRITE_BYTES = 500_000  # 500 KB — guards against runaway writes
_MAX_QUERY_LEN = 200
_MAX_SEARCH_HITS = 20
_MAX_BATCH_PATHS = 20


def _read_bounded(path: Path, rel: str) -> str:
    """Read ``path`` and return its text, or an error if it exceeds _MAX_READ_BYTES."""
    size = path.stat().st_size
    if size > _MAX_READ_BYTES:
        log.warning("file too large (%d bytes): %s", size, rel)
        return f"File too large to read ({size:,} bytes, limit {_MAX_READ_BYTES:,} bytes): {rel}"
    return path.read_text(encoding="utf-8")


def _search_python(query: str, search_root: Path, palace_root: Path) -> str:
    """Python re fallback search.

    Queries are treated as literals (not regexes) to prevent ReDoS — MCP
    clients send natural language, not patterns.  Query length is capped to
    bound worst-case scanning time.
    """
    if len(query) > _MAX_QUERY_LEN:
        return f"Query too long ({len(query)} chars, max {_MAX_QUERY_LEN})"
    pattern = re.compile(re.escape(query), re.IGNORECASE)

    results: list[str] = []
    # The same walk the recall index uses: no dot-directories (.sig/,
    # .security/) and none of the tooling or pipeline directories (_metrics/).
    if search_root.is_file():
        md_files = [search_root] if search_root.suffix == ".md" else []
    else:
        md_files = list(iter_markdown(search_root))

    for md_file in md_files:
        if len(results) >= 20:
            break
        if _inside_palace(palace_root, md_file.relative_to(palace_root).as_posix()) is None:
            continue
        try:
            text_lines = md_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        for i, line in enumerate(text_lines):
            if pattern.search(line):
                rel = md_file.relative_to(palace_root)
                context_before = text_lines[i - 1] if i > 0 else ""
                context_after = text_lines[i + 1] if i < len(text_lines) - 1 else ""
                if context_before:
                    results.append(f"{rel}:{i}:{context_before}")
                results.append(f"{rel}:{i + 1}:{line}")
                if context_after:
                    results.append(f"{rel}:{i + 2}:{context_after}")
                results.append("--")
                if len(results) >= 20:
                    break

    if not results:
        return f"No matches for '{query}'"
    return "\n".join(results[:200])


# ---------------------------------------------------------------------------
# memory_batch
# ---------------------------------------------------------------------------

@mcp.tool()
def memory_batch(paths: list[str]) -> str:
    """Read multiple palace files in a single call.

    ``paths`` is a list of paths relative to the palace root (maximum
    ``_MAX_BATCH_PATHS`` entries).  Returns all files joined by ``\\n---\\n``,
    each section headed by ``## <path>``.

    Missing files, directories, and path-traversal violations are noted
    inline and do not raise exceptions, so partial results are always
    returned for valid calls.  Raises ``ValueError`` only for invalid
    arguments (e.g. more than ``_MAX_BATCH_PATHS`` paths).

    Returns an empty string for an empty ``paths`` list.
    """
    if len(paths) > _MAX_BATCH_PATHS:
        raise ValueError(
            f"Too many paths ({len(paths)}); limit is {_MAX_BATCH_PATHS}"
        )

    _root()  # fail fast if the server was not initialised
    log.debug("memory_batch: %d paths", len(paths))

    def _process_one(path: str) -> str:
        # Sanitize path for display — strip newlines to prevent Markdown injection.
        display = path.replace("\n", " ").replace("\r", " ")
        header = f"## {display}"
        try:
            target = _readable(path)
        except ValueError as exc:
            return f"{header}\n\n_Path error: {exc}_"

        if not target.exists():
            log.debug("memory_batch: not found: %s", path)
            return f"{header}\n\n_File not found: {display}_"
        if target.is_dir():
            log.debug("memory_batch: path is directory: %s", path)
            return f"{header}\n\n_'{display}' is a directory — use memory_list to browse it._"
        content = _read_bounded(target, path)
        if _security_verifier is not None:
            content = _security_verifier.tag_content(target, path, content)
        return f"{header}\n\n{content}"

    return "\n\n---\n\n".join(_process_one(p) for p in paths)


# ---------------------------------------------------------------------------
# Security verifier (MCP path — stateless per-request verification)
# ---------------------------------------------------------------------------

class _SecurityVerifier:
    """Thin wrapper around the security layer for use in the MCP server."""

    def __init__(self, palace_root: Path) -> None:
        from locus.security.config import CriticalityLevel, load_security_config
        from locus.security.keys import load_keystore

        config = load_security_config(palace_root)
        if config is None:
            raise FileNotFoundError(f"No locus-security.yaml found in {palace_root}")
        self.config = config
        self._keystore = load_keystore(config.key_store_path)
        self._palace_root = palace_root
        self._CRITICAL = CriticalityLevel.CRITICAL
        # One-way latch: set once this server process has returned any content
        # that is not operator-verified.  The MCP server cannot see what the
        # client does with what it reads, so after that point it stops
        # auto-signing writes: a client that read unsigned text could be
        # writing it straight back, and signing it would launder it into
        # [TRUSTED].  Restart the server to reset.
        self.served_unverified = False

    def _verify(self, target: Path):
        from locus.security.signing import verify_file
        return verify_file(target, self._palace_root, self._keystore)

    def tag_unverified(self, content: str) -> str:
        """Tag content that was not verified file by file."""
        self.served_unverified = True
        tag = self.config.rule_for(self.config.boundaries.memory_read).tag or "[DATA]"
        return f"{tag}\n{content}"

    def hit_tag(self, target: Path, rel_path: str, indexed_hash: str = "") -> tuple[str, bool]:
        """Trust tag for one search hit, and whether its text may be shown.

        The hit's title, description and snippet come from the recall index,
        not from the file, and the index can lag the file (``recall`` keeps
        searching the old index when a refresh loses the SQLite write lock).
        A valid signature on the current file therefore only vouches for the
        hit when the indexed row was built from exactly the signed content:
        ``indexed_hash`` must equal the hash of the file as it is now, and
        that same text must be what the signature covers.  Anything else is
        served as unverified.
        """
        if not self.config.signing.verify_on_read:
            self.served_unverified = True
            return "[DATA]", True
        result = self._verify(target)
        if result.trusted:
            if self._index_matches(target, indexed_hash, result.content_sha256):
                return "[TRUSTED]", True
            log.warning(
                "memory_search: index row for %s does not match the signed file; "
                "serving the hit as unverified",
                rel_path,
            )
        self.served_unverified = True
        rule = self.config.rule_for(self.config.boundaries.memory_read)
        if rule.block and not self.config.signing.allow_unsigned_reads:
            return "[SECURITY ERROR: unverified, text withheld]", False
        return rule.tag or "[DATA]", True

    @staticmethod
    def _index_matches(target: Path, indexed_hash: str, signed_sha256: str | None) -> bool:
        """True if the index row and the signature both describe the file as it is now.

        Reads the file once and checks that text against both hashes, so a
        file swapped after the signature check cannot pair a verified
        signature with an index row built from other content.
        """
        from locus.recall.index import text_hash
        from locus.security.signing import _content_sha256

        if not indexed_hash:
            return False
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        if text_hash(text) != indexed_hash:
            return False
        return signed_sha256 is not None and signed_sha256 == _content_sha256(text)

    def maybe_sign_write(self, target: Path, rel_path: str) -> str:
        """Auto-sign a written file when policy allows; return a note for the caller."""
        signing = self.config.signing
        if not (signing.enabled and signing.auto_sign_writes):
            return ""
        if self.served_unverified:
            log.warning(
                "auto-sign suppressed for %s: this server has served unverified content",
                rel_path,
            )
            return " (not signed: this session has read unverified content)"
        try:
            self.sign(target)
            log.debug("auto-signed %s after write", rel_path)
            return " (signed)"
        except Exception as exc:
            log.warning("auto-sign failed for %s: %s", rel_path, exc)
            return " (signing failed)"

    def tag_content(self, target: Path, rel_path: str, content: str) -> str:
        """Verify file and prepend trust tag."""
        if not self.config.signing.verify_on_read:
            self.served_unverified = True
            return content

        result = self._verify(target)

        if result.trusted:
            return f"[TRUSTED]\n{content}"

        self.served_unverified = True

        boundary = self.config.boundaries.memory_read
        rule = self.config.rule_for(boundary)

        if rule.block and not self.config.signing.allow_unsigned_reads:
            log.warning("memory_read blocked (security): %s — %s", rel_path, result.reason)
            return (
                f"[SECURITY ERROR] File signature verification failed for {rel_path}. "
                f"Reason: {result.reason}. This file may have been tampered with."
            )

        tag = rule.tag or "[DATA]"
        return f"{tag}\n{content}"

    def sign(self, target: Path) -> None:
        from locus.security.signing import sign_file
        sign_file(target, self._palace_root, self._keystore.active)


# ---------------------------------------------------------------------------
# Server factory
# ---------------------------------------------------------------------------

def create_server(palace_root: Path, security: bool = False) -> FastMCP:
    """Initialise the server with a palace root and return it.

    Pass ``security=True`` to enable signature verification on reads and
    auto-signing on writes (requires locus-security.yaml + initialized keys).
    """
    global _palace_root, _security_verifier
    _palace_root = palace_root

    if security:
        # Fail-closed: if config or keys are missing, raise rather than silently
        # running without security despite --security being explicitly requested.
        # FileNotFoundError propagates to the CLI and is reported as a startup error.
        _security_verifier = _SecurityVerifier(palace_root)
        log.info("security verifier enabled for %s", palace_root)
    else:
        _security_verifier = None

    log.info("server initialised with palace: %s", palace_root)
    return mcp
