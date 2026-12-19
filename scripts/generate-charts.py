"""
generate-charts.py — Regenerate the benchmark charts in docs/img/ from saved runs.

Every number drawn comes from a JSON file; there is no built-in fallback data.

Inputs (defaults pick the newest files in docs/bench/):
  --compare-run       bench-compare.py --json-out file (default: newest compare-*.json)
  --mcp-run           bench-mcp.py JSON for a base run (default: newest v*.json
                      without "security": true)
  --mcp-security-run  matching --security run (default: the --security run with
                      the same version prefix, e.g. v0.11.0-dev-security.json)
  --bench-dir         directory of v*.json files for the trend chart

Outputs:
  lines-comparison.svg     lines loaded per question, every bench-compare arm
  latency-by-category.svg  bench-mcp latency per category, base vs --security
  latency-trend.svg        overall avg / p95 across the versioned runs

Usage:
    uv run scripts/generate-charts.py
    uv run scripts/generate-charts.py --out-dir /tmp/charts
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "docs" / "img"
BENCH_DIR = REPO / "docs" / "bench"

# Categorical slots 1-4 of the dataviz reference palette (validated, light mode).
# Fixed order: palace, flat, palace+search, flat+search / base, --security.
SLOT = ["#257de0", "#f47230", "#00b894", "#f2a600"]
MISS_COLOR = "#c62828"
TEXT = "#191919"
TEXT_2 = "#666666"

plt.rcParams.update({
    "font.family":       "sans-serif",
    "font.size":         11,
    "axes.titlesize":    13,
    "axes.titleweight":  "bold",
    "axes.edgecolor":    "#CBD5E1",
    "axes.linewidth":    0.8,
    "text.color":        TEXT,
    "axes.labelcolor":   TEXT,
    "xtick.color":       TEXT,
    "ytick.color":       TEXT,
    "figure.facecolor":  "white",
    "axes.facecolor":    "white",
    "grid.color":        "#EEF2F6",
    "grid.linewidth":    1.0,
    "axes.spines.top":   False,
    "axes.spines.right": False,
    "svg.hashsalt":      "locus-bench",   # stable element ids between runs
})


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def version_key(version: str) -> tuple:
    """Sort '0.9.0-base' < '0.11.0-dev-base' < '0.11.0-base' numerically."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)(.*)", version)
    if not m:
        return (999, 999, 999, 1, version)
    rest = m[4]
    return (int(m[1]), int(m[2]), int(m[3]), 0 if rest.startswith("-dev") else 1, rest)


def release_label(version: str) -> str:
    """'0.9.0-base' -> '0.9.0', '0.11.0-dev-security' -> '0.11.0-dev'."""
    return re.sub(r"-(base|security)$", "", version)


def _load(path: Path) -> dict:
    data = json.loads(path.read_text())
    data.setdefault("version", path.stem.removeprefix("v"))
    data["_path"] = path
    return data


def load_runs(bench_dir: Path) -> list[dict]:
    runs = [_load(f) for f in bench_dir.glob("v*.json")]
    return sorted(runs, key=lambda r: version_key(r["version"]))


def pick_mcp_runs(runs: list[dict], base_path: str | None,
                  sec_path: str | None) -> tuple[dict, dict | None]:
    base = _load(Path(base_path)) if base_path else next(
        (r for r in reversed(runs) if not r.get("security")), None)
    if base is None:
        raise SystemExit("no base bench-mcp run found; pass --mcp-run")
    if sec_path:
        return base, _load(Path(sec_path))
    label = release_label(base["version"])
    sec = next((r for r in runs if r.get("security")
                and release_label(r["version"]) == label), None)
    return base, sec


def newest_compare(bench_dir: Path) -> Path:
    files = sorted(bench_dir.glob("compare-*.json"),
                   key=lambda f: version_key(f.stem.removeprefix("compare-v")))
    if not files:
        raise SystemExit(f"no compare-*.json in {bench_dir}; pass --compare-run")
    return files[-1]


def _show(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def _save(fig, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, format="svg", bbox_inches="tight", metadata={"Date": None})
    plt.close(fig)
    print(f"  wrote {_show(out)}")


def _env_line(run: dict) -> str:
    env = run.get("environment") or {}
    method = run.get("method") or {}
    bits = [
        env.get("cpu"),
        env.get("os", "").split("-")[0] or None,
        f"Python {env['python']}" if env.get("python") else None,
        f"SQLite {env['sqlite']}" if env.get("sqlite") else None,
        f"1 warm-up + {method['timed_passes']} timed passes" if method.get("timed_passes") else None,
    ]
    return " · ".join(b for b in bits if b)


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

ARMS = [
    ("palace",        "Palace, scripted path"),
    ("flat",          "Flat MEMORY.md"),
    ("palace_search", "Palace, search then read top hit"),
    ("flat_search",   "Flat, search then read top hit"),
]


def chart_lines_comparison(compare: dict, source: Path, out: Path) -> None:
    scenarios = compare["scenarios"]
    arms = [(k, label) for k, label in ARMS if k in scenarios[0]]
    ids = [s["id"] for s in scenarios]
    x = np.arange(len(ids))
    width = 0.84 / len(arms)
    top = max(s[k]["lines"] for s in scenarios for k, _ in arms)

    fig, ax = plt.subplots(figsize=(13, 5.6))
    for j, (key, label) in enumerate(arms):
        vals = [s[key]["lines"] for s in scenarios]
        found = sum(s[key]["found"] for s in scenarios)
        xs = x - 0.42 + width * (j + 0.5)
        ax.bar(xs, vals, width * 0.9, color=SLOT[j], zorder=3, linewidth=0,
               label=f"{label}: avg {sum(vals) / len(vals):.1f} lines, "
                     f"{found}/{len(vals)} found")
        for xi, s in zip(xs, scenarios):
            v = s[key]["lines"]
            ax.text(xi, v + top * 0.01, f"{v}", ha="center", va="bottom",
                    fontsize=7, color=TEXT_2)
            if not s[key]["found"]:
                ax.text(xi, v + top * 0.06, "miss", ha="center", va="bottom",
                        fontsize=7.5, color=MISS_COLOR, fontweight="bold")

    ax.set_xticks(x)
    ax.set_xticklabels([i.replace("-", "\n", 1) for i in ids], fontsize=9)
    ax.set_ylabel("Lines returned by the tool calls")
    ax.set_ylim(0, top * 1.5)
    ax.set_title("Context load per question: palace vs flat (9 fixture questions)")
    ax.yaxis.grid(True, zorder=0)
    ax.set_axisbelow(True)
    ax.legend(loc="upper left", framealpha=0.95, fontsize=9, ncol=2)
    fig.text(0.01, -0.02,
             f"Source: docs/bench/{source.name}. Scripted paths were written knowing where "
             "each answer is; 'found' is a substring check. See docs/benchmarks.md.",
             fontsize=8, color=TEXT_2)
    _save(fig, out)


def chart_latency(base: dict, sec: dict | None, out: Path) -> None:
    cats = sorted(base["categories"], key=lambda c: base["categories"][c]["avg_ms"])
    series = [(f"v{base['version']}", base)]
    if sec:
        series.append((f"v{sec['version']}", sec))
    y = np.arange(len(cats))
    h = 0.8 / len(series)
    top = max(r["categories"][c]["avg_ms"] for _, r in series for c in cats)

    fig, ax = plt.subplots(figsize=(9, 5))
    for j, (label, run) in enumerate(series):
        vals = [run["categories"][c]["avg_ms"] for c in cats]
        ys = y + 0.4 - h * (j + 0.5)   # first series on top within each group
        ax.barh(ys, vals, h * 0.9, color=SLOT[j], zorder=3, linewidth=0,
                label=f"{label}: avg {run['overall']['avg_ms']} ms, "
                      f"p95 {run['overall']['p95_ms']} ms")
        for yi, v in zip(ys, vals):
            ax.text(v + top * 0.01, yi, f"{v:.2f}", va="center", fontsize=8.5, color=TEXT)

    counts = [base["categories"][c]["total"] for c in cats]
    ax.set_yticks(y)
    ax.set_yticklabels([f"{c} ({n})" for c, n in zip(cats, counts)], fontsize=10)
    ax.set_xlabel("Round-trip latency per call, ms")
    ax.set_xlim(0, top * 1.25)
    ax.set_title("bench-mcp latency by category (number of cases in parentheses)")
    ax.xaxis.grid(True, zorder=0)
    ax.set_axisbelow(True)
    ax.legend(loc="lower right", framealpha=0.95, fontsize=9)
    env = _env_line(base)
    if env:
        fig.text(0.01, -0.03, env, fontsize=8, color=TEXT_2)
    _save(fig, out)


def chart_latency_trend(runs: list[dict], out: Path) -> None:
    labels: list[str] = []
    for r in runs:
        if release_label(r["version"]) not in labels:
            labels.append(release_label(r["version"]))
    if len(labels) < 2:
        print(f"  skipping {out.name} (need >= 2 versions, have {len(labels)})")
        return
    pos = {lab: i for i, lab in enumerate(labels)}

    fig, ax = plt.subplots(figsize=(9, 4.6))
    for j, (is_sec, name) in enumerate([(False, "base"), (True, "--security")]):
        pts = [r for r in runs if bool(r.get("security")) == is_sec]
        if not pts:
            continue
        xs = [pos[release_label(r["version"])] for r in pts]
        avg = [r["overall"]["avg_ms"] for r in pts]
        ax.plot(xs, avg, color=SLOT[j], marker="o", linewidth=2, markersize=8,
                label=f"{name}: avg", zorder=3)
        ax.plot(xs, [r["overall"]["p95_ms"] for r in pts], color=SLOT[j], marker="s",
                linewidth=1.5, markersize=8, linestyle="--", label=f"{name}: p95", zorder=3)
        for xi, v in zip(xs, avg):
            ax.annotate(f"{v}", (xi, v), textcoords="offset points",
                        xytext=(14 if is_sec else -14, -14), ha="center",
                        fontsize=8, color=TEXT)

    ticks = []
    for lab in labels:
        r = next(r for r in runs if release_label(r["version"]) == lab)
        star = "*" if r.get("reconstructed") else ""
        ticks.append(f"v{lab}{star}\n{r['overall']['passed']}/{r['overall']['total']} pass")
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(ticks, fontsize=9)
    ax.set_ylabel("Round-trip latency (ms)")
    ax.set_title("bench-mcp overall latency by version")
    ax.yaxis.grid(True, zorder=0)
    ax.set_axisbelow(True)
    ax.set_ylim(0, max(r["overall"]["p95_ms"] for r in runs) * 1.3)
    ax.legend(loc="upper right", framealpha=0.95, fontsize=9, ncol=2)
    fig.text(0.01, -0.08,
             "* reconstructed, not a saved run. Runs up to v0.9.0 are single passes on an "
             "unrecorded host; later runs are\nmeans of per-case medians over repeated passes, "
             "on the host named in each JSON. Different hosts are not directly comparable.",
             fontsize=8, color=TEXT_2)
    _save(fig, out)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mcp-run", metavar="PATH",
                        help="bench-mcp.py JSON (base run) for the category chart")
    parser.add_argument("--mcp-security-run", metavar="PATH",
                        help="bench-mcp.py --security JSON to draw beside the base run")
    parser.add_argument("--compare-run", metavar="PATH",
                        help="bench-compare.py --json-out file for the lines chart")
    parser.add_argument("--bench-dir", metavar="DIR", default=str(BENCH_DIR),
                        help="Directory of versioned bench JSON files (default: docs/bench/)")
    parser.add_argument("--out-dir", metavar="DIR", default=str(OUT),
                        help="Output directory for SVG files (default: docs/img/)")
    args = parser.parse_args()

    bench_dir = Path(args.bench_dir)
    out_dir = Path(args.out_dir)
    runs = load_runs(bench_dir)
    compare_path = Path(args.compare_run) if args.compare_run else newest_compare(bench_dir)
    base, sec = pick_mcp_runs(runs, args.mcp_run, args.mcp_security_run)

    print(f"lines chart:    {_show(compare_path)}")
    print(f"category chart: {_show(base['_path'])}"
          + (f" + {_show(sec['_path'])}" if sec else ""))
    print(f"trend chart:    {len(runs)} runs from {_show(bench_dir)}")

    chart_lines_comparison(json.loads(compare_path.read_text()), compare_path,
                           out_dir / "lines-comparison.svg")
    chart_latency(base, sec, out_dir / "latency-by-category.svg")
    chart_latency_trend(runs, out_dir / "latency-trend.svg")
    print("Done.")


if __name__ == "__main__":
    main()
