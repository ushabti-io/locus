"""
bench_common.py — helpers shared by bench-mcp.py and bench-compare.py.

- ``isolated_copy``: copy a fixture palace into a temporary directory so a
  benchmark never writes into ``tests/fixtures/`` (bench-mcp writes and then
  deletes ``scratch/``; the recall index and security keys would otherwise land
  next to the fixture or in the user's cache).
- ``setup_security``: give a temporary palace a ``locus-security.yaml``, an
  Ed25519 keypair and signatures for every markdown file, using the
  ``locus-security`` CLI from the same interpreter.
- ``server_params``: the stdio parameters for a ``locus-mcp`` subprocess run
  by this interpreter, with ``XDG_CACHE_HOME`` pointed at the temp directory
  so the recall index is built fresh and thrown away afterwards.
- ``environment``: OS, Python, SQLite, FTS5 and CPU details recorded in every
  JSON report so numbers from different hosts are not compared blindly.
"""

from __future__ import annotations

import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from mcp import StdioServerParameters

REPO = Path(__file__).resolve().parent.parent


@contextmanager
def isolated_copy(*sources: Path) -> Iterator[tuple[Path, list[Path]]]:
    """Copy each source palace into one fresh temp dir; yield (tmp_root, copies)."""
    tmp = Path(tempfile.mkdtemp(prefix="locus-bench-"))
    try:
        copies = []
        for i, src in enumerate(sources):
            dst = tmp / f"{i}-{src.resolve().name}"
            shutil.copytree(src, dst, symlinks=True)
            copies.append(dst)
        (tmp / "cache").mkdir()
        yield tmp, copies
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _security_cli(*args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "locus.security.main", *args],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def setup_security(palace: Path) -> None:
    """Write config, generate keys and sign every file in a *temporary* palace."""
    _security_cli("init-config", "--palace", str(palace), "--force")
    _security_cli("init-keys", "--palace", str(palace), "--force")
    _security_cli("sign-all", "--palace", str(palace))


def server_params(palace: Path, cache_dir: Path, security: bool = False) -> StdioServerParameters:
    args = ["-m", "locus.mcp.main", "--palace", str(palace)]
    if security:
        args.append("--security")
    env = dict(os.environ)
    env["XDG_CACHE_HOME"] = str(cache_dir)
    return StdioServerParameters(command=sys.executable, args=args, env=env)


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return platform.processor() or platform.machine()


def _git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    dirty = subprocess.run(
        ["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True, text=True, timeout=2, check=False,
    ).stdout.strip()
    return out.stdout.strip() + ("-dirty" if dirty else "")


def environment() -> dict:
    from importlib.metadata import PackageNotFoundError, version

    from locus.recall import fts5_available

    try:
        locus_version = version("locus-mcp")
    except PackageNotFoundError:
        locus_version = None
    return {
        "os": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "fts5": fts5_available(),
        "ripgrep": shutil.which("rg") is not None,
        "cpu": _cpu_model(),
        "cpu_count": os.cpu_count(),
        "locus_version": locus_version,
        "git_commit": _git_commit(),
    }
