"""Shared utilities used across locus sub-packages."""

from __future__ import annotations

from pathlib import Path


def slug_from_path(p: Path) -> str:
    """Convert an absolute path to a Claude Code project slug.

    Claude Code derives project slugs by replacing every ``/`` with ``-``.
    The leading ``/`` becomes a leading ``-``.

    Example: ``/home/user/git/myproject`` → ``-home-user-git-myproject``
    """
    return str(p).replace("/", "-")


def has_exact_file(directory: Path, name: str) -> bool:
    """Case-sensitive test for a regular file named exactly ``name`` in ``directory``.

    macOS and Windows filesystems are case-insensitive, so
    ``(directory / "INDEX.md").is_file()`` is also True when only an OKF
    ``index.md`` exists.  This lists the directory and compares names
    exactly.  Same rule as ``locus.conform.model.has_file``, kept here so the
    MCP server can use it without importing the conform package.
    """
    try:
        return any(entry.name == name and entry.is_file() for entry in directory.iterdir())
    except OSError:
        return False


# Name of the security policy file at a palace root.
SECURITY_CONFIG_NAME = "locus-security.yaml"


def protected_path_reason(target: Path, palace_root: Path, key_store_path: Path | None) -> str | None:
    """Return why ``target`` is security material an agent may not write, or None.

    ``target`` must already be resolved. Protected: anything under a ``.sig``
    or ``.security`` directory inside the palace, the configured key store
    wherever it lives, and ``locus-security.yaml`` at the palace root.
    """
    root = palace_root.resolve()
    if key_store_path is not None:
        try:
            target.relative_to(key_store_path.resolve())
            return "writes to the key store are not permitted"
        except ValueError:
            pass
    try:
        rel = target.relative_to(root)
    except ValueError:
        return None
    if any(part in (".sig", ".security") for part in rel.parts[:-1]):
        return "writes to signature sidecars or key material are not permitted"
    if rel.parts == (SECURITY_CONFIG_NAME,):
        return f"writes to {SECURITY_CONFIG_NAME} (the security policy) are not permitted"
    return None
