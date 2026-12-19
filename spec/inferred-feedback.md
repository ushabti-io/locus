# Inferred Feedback

Defines how the Locus skill detects implicit disagreement signals from user
messages and automatically records feedback without requiring `/locus-feedback`.

Explicit feedback (`/locus-feedback pass|partial|fail`) always takes
precedence over inferred feedback. Inference only fires when no explicit
feedback has been recorded for the most recent run.

---

## When Inference Runs

After giving a Locus-sourced answer, the skill watches the **immediate
follow-up user message** (the next message in the conversation) for
disagreement signals. If a signal is found before the user starts a new
unrelated task, the skill auto-records feedback on the most recent run-metrics file in `_metrics/`
(`YYYY-MM-DDTHHMMSSZ.json`; audit reports named `audit-*.json` are not run
metrics).

Inference is scoped to the first follow-up only — it does not scan
earlier messages or multi-turn exchanges.

---

## Signal Classification

Messages are classified into three outcomes:

| Class | Quality recorded | Description |
|---|---|---|
| `fail` | `"fail"` | Strong disagreement — user asserts the answer was wrong |
| `partial` | `"partial"` | Mild correction — answer was incomplete or slightly off |
| `none` | (no feedback) | No disagreement detected |

### Normalisation

Before matching, the message is lowercased and stripped, curly apostrophes
(`’`) are folded to `'`, and trailing `.`, `!` and `?` are removed.

### `fail` patterns

The message contains any of:

- `that's wrong` / `that is wrong`
- `that's incorrect` / `that is incorrect`
- `that's not right` / `that is not right`
- `you got that wrong`
- `incorrect`
- `wrong answer`
- starts with `no, that` (followed by a contradiction; `no, that's right`,
  `no, that's fine` and similar agreement are not a signal)
- `not correct`

### `partial` patterns

The message contains any of:

- starts with `actually` (as a whole word)
- starts with `not quite`
- `almost, but` / `close, but` / `almost right`
- `you missed` / `you're missing`
- `that's not complete` / `that is not complete` / `incomplete` (anywhere)
- `that didn't answer` / `doesn't answer my question`
- `not what i` (anywhere; matching is case-insensitive)
- `try again`
- `that's only part` / `that is only part`

Fail patterns are checked before partial patterns, so a message that contains
both is recorded as `fail`.

### Negation

A pattern occurrence is ignored when one of the two words before it is a
negator: `not`, `never`, `hardly`, `nothing`, `isn't`, `wasn't`, `aren't`,
`ain't`, `don't`, `doesn't`, `didn't`, `wouldn't`, `won't`. So "that's not
incorrect" and "I don't think that's wrong" are not signals. This is a simple
window check, not a parser; sarcasm and longer-range negation are not
detected.

### False-positive guards

Do **not** record inferred feedback if:

- The follow-up message is longer than 300 characters (likely a new task,
  not a correction)
- The follow-up contains a URL, a code block or inline code span, or a file
  path (new content, not feedback). A file path is any of: `./` or `../`
  relative paths, `~/` paths, absolute paths with at least two segments
  (`/etc/hosts`), Windows drive paths (`C:\`), and relative paths ending in
  a file extension (`src/config.py`)
- The follow-up starts with a slash command (`/locus-feedback ...`)
- A `/locus-feedback` command was already run for this run
- The `feedback` field in the most recent metrics file is already non-null

---

## Confidence Scoring

The classifier returns a confidence value (0.0–1.0) alongside the class.

| Confidence | Meaning |
|---|---|
| 1.0 | The whole normalised message is a `fail` pattern, or it starts with `no, that` |
| 0.8 | The whole normalised message is a `partial` pattern, or it starts with `actually` or `not quite` |
| 0.6 | A pattern found within a longer message (≤ 300 chars), including at its start |

Only results with confidence ≥ 0.6 are recorded. The confidence value is
stored in the feedback note, formatted by `format_inferred_note()` in
`locus/feedback/signals.py`:

```
inferred (confidence: 0.8) — "<original message>"
```

The confidence has one decimal place. The original message is quoted and cut
to its first 100 characters followed by `…` when longer.

---

## Integration Points

1. **`locus` skill (Step 9)** — after giving an answer, the skill applies
   the rules in this document to the next user message, in prose. The skill
   has no way to call `classify_message()` (there is no CLI for it);
   `locus/feedback/signals.py` is the reference implementation of the same
   rules and is what the unit tests check. On a signal, the skill records
   feedback with the same logic as `locus-feedback`.

2. **`locus-audit`** — when computing `feedback_fail_rate` and
   `feedback_pass_rate`, inferred feedback entries are counted identically
   to explicit ones (same schema, `feedback.quality` field).

3. **`locus-feedback` skill** — explicit feedback always overwrites
   an inferred entry (last-write wins on the `feedback` key).
