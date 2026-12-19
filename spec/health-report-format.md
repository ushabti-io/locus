# Palace Health Report Format

Defines the output of `locus-audit`. The report is written to
`_metrics/audit-YYYY-MM-DDTHHMMSSZ.md` within the palace and also
printed to stdout when run interactively.

---

## File Location

```
palace/
  _metrics/
    audit-2026-03-02T143012Z.md   ← human-readable report
    _last-audit.txt               ← single ISO 8601 line (last audit timestamp)
```

`_last-audit.txt` is updated on every successful audit completion (not with
`--no-write`). It holds the same `audited_at` value as the report. The locus
skill reads it at the end of a run (Step 10 of `skills/claude/locus/SKILL.md`)
to decide whether to suggest an audit; see `spec/audit-algorithm.md`,
"Audit Trigger Conditions".

Under `--json`, stdout carries only the JSON document; the "Reports written"
lines go to stderr.

---

## Report Structure

```markdown
# Palace Health Report

Audited: 2026-03-02T14:30:12Z
Palace: /path/to/palace
Rooms: 5 total — 1 critical, 1 degraded, 0 stale, 3 healthy

---

## Summary

| Metric | Value |
|---|---|
| INDEX.md lines | 21 / 50 (✅ healthy) |
| Total rooms | 5 |
| Critical | 1 |
| Degraded | 1 |
| Stale | 0 |
| Healthy | 3 |
| Unstructured dirs | 0 |
| Metrics runs analysed | 12 |
| Global pass rate | 87% (13/15 rated runs) |
| Global fail rate | 0% |

---

## Action Items

Priority-ordered. Address critical items before degraded.

1. 🔴 **[critical]** `projects/api-platform` — main file 215 lines (limit: 200). Run `/locus-consolidate projects/api-platform`.
2. 🟡 **[degraded]** `projects/data-pipeline` — 7 unprocessed session logs (threshold: 5). Run `/locus-consolidate projects/data-pipeline`.
3. 🟡 **[degraded]** `projects/data-pipeline` — avg retrieval depth 4.2 for Type A queries (threshold: 3.5). Improve the INDEX.md description for this room.

---

## Per-Room Detail

### `projects/api-platform` 🔴 critical

| Signal | Value | Status |
|---|---|---|
| main_lines | 215 | ❌ over limit (200) |
| specialty_files | 3 | ✅ |
| max_specialty_lines | 180 | ✅ |
| session_log_count | 2 | ✅ |
| oldest_session_days | 5 | ✅ |
| retrieval_depth_avg | 2.8 | ✅ |
| feedback_pass_rate | 100% | ✅ |
| feedback_fail_rate | 0% | ✅ |

**Actions:**
- main file 215 lines (limit: 200). Run `/locus-consolidate projects/api-platform`.

---

### `projects/data-pipeline` 🟡 degraded

| Signal | Value | Status |
|---|---|---|
| main_lines | 88 | ✅ |
| specialty_files | 2 | ✅ |
| max_specialty_lines | 95 | ✅ |
| session_log_count | 7 | ⚠️ over threshold (5) |
| oldest_session_days | 22 | ✅ |
| retrieval_depth_avg | 4.2 | ⚠️ over threshold (3.5) |
| feedback_pass_rate | 75% | ✅ |
| feedback_fail_rate | 8% | ✅ |

**Actions:**
- 7 unprocessed session logs (threshold: 5). Run `/locus-consolidate projects/data-pipeline`.
- avg retrieval depth 4.2 for Type A queries (threshold: 3.5). Improve the INDEX.md description for this room.

---

### `global/toolchain` ✅ healthy

| Signal | Value | Status |
|---|---|---|
| main_lines | 45 | ✅ |
| specialty_files | 0 | ✅ |
| max_specialty_lines | 0 | ✅ |
| session_log_count | 1 | ✅ |
| oldest_session_days | 3 | ✅ |
| retrieval_depth_avg | 2.1 | ✅ |
| feedback_pass_rate | 100% | ✅ |
| feedback_fail_rate | 0% | ✅ |

---

<!-- repeat for each room -->
```

### Report conventions

- `Audited:` is UTC with seconds precision and a `Z` suffix.
- Global pass rate shows `(<pass>/<rated> rated runs)`, counting runs whose
  `feedback` is non-null. Global fail rate shows the percentage only.
- A signal over its critical limit shows `❌ over limit (<limit>)`; over its
  degraded threshold, `⚠️ over threshold (<threshold>)`. A signal with no
  data shows `—`.
- Every action item and per-room action has the form
  `<observed value> (limit|threshold: N). <What to do>.`; consolidation
  actions name the room path. The same text appears in the JSON `actions` and
  `action_items` entries.
- Per-room sections are ordered critical, degraded, stale, healthy, and
  separated by `---`.

---

## Status Icons

| Icon | Status | Meaning |
|---|---|---|
| 🔴 | `critical` | Immediate action required — size limit exceeded or high fail rate |
| 🟡 | `degraded` | Action recommended — approaching limits or slow navigation |
| ⚪ | `stale` | Room exists but shows no usage — consider archiving |
| ✅ | `healthy` | All signals within thresholds |

---

## Minimal Report (no metrics data)

When `_metrics/` has no run-metrics files, the report omits retrieval and
feedback signals (the per-room `retrieval_depth_avg`, `feedback_pass_rate`
and `feedback_fail_rate` rows, and the global pass/fail rows) and notes the
gap between the `Palace:` and `Rooms:` lines:

```markdown
# Palace Health Report

Audited: 2026-03-02T14:30:12Z
Palace: /path/to/palace
Note: no _metrics/ data found — retrieval and feedback signals skipped.
Run at least one `locus` query to enable full health analysis.

Rooms: 3 total — 0 critical, 0 degraded, 0 stale, 3 healthy
```

Structure-only signals (file sizes, session counts) are always evaluated and
the Summary, Action Items and Per-Room Detail sections still follow.

---

## Machine-Readable Sidecar

The audit also writes `_metrics/audit-YYYY-MM-DDTHHMMSSZ.json` alongside
the markdown report. Schema:

```json
{
  "schema_version": "1",
  "audited_at": "2026-03-02T14:30:12Z",
  "palace_path": "/path/to/palace",
  "index_lines": 21,
  "rooms": [
    {
      "path": "projects/api-platform",
      "status": "critical",
      "signals": {
        "main_lines": 215,
        "specialty_files": 3,
        "max_specialty_lines": 180,
        "session_log_count": 2,
        "oldest_session_days": 5,
        "retrieval_depth_avg": 2.8,
        "lines_loaded_avg": 140.5,
        "feedback_pass_rate": 1.0,
        "feedback_fail_rate": 0.0
      },
      "actions": [
        "main file 215 lines (limit: 200). Run `/locus-consolidate projects/api-platform`."
      ]
    }
  ],
  "summary": {
    "total_rooms": 5,
    "critical": 1,
    "degraded": 1,
    "stale": 0,
    "healthy": 3,
    "unstructured_dirs": 0,
    "metrics_runs_analysed": 12,
    "global_pass_rate": 0.87,
    "global_fail_rate": 0.0
  },
  "action_items": [
    {"priority": 1, "status": "critical", "room": "projects/api-platform", "action": "main file 215 lines (limit: 200). Run `/locus-consolidate projects/api-platform`."}
  ]
}
```

`signals.lines_loaded_avg` (mean `total_lines` of runs touching the room, see
`spec/audit-algorithm.md`) appears only in the JSON sidecar, not in the
markdown table. Signals without data are `null`. Palace-level `INDEX.md` and
unstructured-directory items appear in `action_items` with `status`
`"warning"` and `room` `"INDEX.md"` or `"(unstructured)"`.
