"""Disagreement signal classifier for inferred feedback.

Spec: spec/inferred-feedback.md
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class SignalResult:
    quality: str        # "fail" | "partial"
    confidence: float   # 0.0–1.0
    matched_pattern: str


# Patterns are matched against normalised text: lowercased, stripped, curly
# apostrophes folded to ', and trailing . ! ? removed (see _normalise).
# Order matters within each group — more specific patterns first.

_FAIL_PATTERNS: list[str] = [
    "that's wrong",
    "that is wrong",
    "that's incorrect",
    "that is incorrect",
    "that's not right",
    "that is not right",
    "you got that wrong",
    "wrong answer",
    "not correct",
    "incorrect",
]

# Anchored: only count when the message starts with them (spec: "no, that"
# followed by a contradiction). A start match counts as an exact match.
_FAIL_PREFIX: list[str] = [
    "no, that",
]

_PARTIAL_PATTERNS: list[str] = [
    "not quite",
    "almost, but",
    "close, but",
    "almost right",
    "you missed",
    "you're missing",
    "that's not complete",
    "that is not complete",
    "incomplete",
    "that didn't answer",
    "doesn't answer my question",
    "not what i",
    "try again",
    "that's only part",
    "that is only part",
]

# Anchored partial patterns (spec: "starts with actually", "starts with not quite").
_PARTIAL_PREFIX: list[str] = [
    "actually",
    "not quite",
]

# "no, that's right" is agreement, not a contradiction.
_AFFIRM_AFTER_NO_THAT = re.compile(
    r"^no, that(?:'s| is| was)? (?:right|correct|fine|perfect|great|it|works|helps)\b"
)

# Words that, within the two words before a match, negate it
# ("that's not incorrect", "I don't think that's wrong").
_NEGATORS = frozenset({
    "not", "never", "hardly", "isn't", "wasn't", "aren't", "ain't",
    "don't", "doesn't", "didn't", "wouldn't", "won't", "nothing",
})
_NEGATION_WINDOW = 2

_FALSE_POSITIVE_PATTERNS = [
    r"https?://",                         # URL
    r"```",                               # code block
    r"`[^`]+`",                           # inline code
    r"(?:^|[\s(\"'])\.{1,2}/",            # relative path: ./x, ../x
    r"(?:^|[\s(\"'])~/",                  # home path: ~/x
    r"(?:^|[\s(\"'])/[\w.-]+/",           # absolute path: /etc/hosts, /a/b
    r"\b[a-z]:\\",                       # Windows drive path: C:\\x
    r"\b[\w-]+(?:/[\w.-]+)+\.[a-z0-9]{1,5}\b",  # relative path with extension: src/x.py
    r"^/[a-z]",                           # slash command
]
_FALSE_POSITIVE_RE = re.compile("|".join(_FALSE_POSITIVE_PATTERNS), re.IGNORECASE)

MAX_INFER_LENGTH = 300


def _is_false_positive(text: str) -> bool:
    if len(text) > MAX_INFER_LENGTH:
        return True
    return bool(_FALSE_POSITIVE_RE.search(text))


def _normalise(text: str) -> str:
    t = text.strip().lower().replace("\u2019", "'").replace("\u2018", "'")
    return t.rstrip(".!? \t\n")


def _negated(text: str, start: int) -> bool:
    """True if one of the _NEGATION_WINDOW words before position start is a negator."""
    before = re.findall(r"[a-z']+", text[:start])
    return any(w in _NEGATORS for w in before[-_NEGATION_WINDOW:])


def _find(text: str, pattern: str) -> bool:
    """True if pattern occurs in text at least once without a preceding negator."""
    idx = text.find(pattern)
    while idx != -1:
        if not _negated(text, idx):
            return True
        idx = text.find(pattern, idx + 1)
    return False


def _starts_with_word(text: str, prefix: str) -> bool:
    if not text.startswith(prefix):
        return False
    rest = text[len(prefix):]
    return rest == "" or not (rest[0].isalnum() or rest[0] == "'")


def classify_message(text: str) -> SignalResult | None:
    """Classify a user message for disagreement signals.

    Returns a SignalResult if a signal is detected with confidence >= 0.6,
    or None if no disagreement is found.

    Confidence levels (spec/inferred-feedback.md):
    - 1.0: the whole message is a fail pattern, or starts with ``no, that``
    - 0.8: the whole message is a partial pattern, or starts with
      ``actually`` / ``not quite``
    - 0.6: a pattern found within a longer message

    A match preceded (within two words) by a negator such as ``not`` or
    ``don't`` is ignored, so "that's not incorrect" is not a fail signal.
    """
    if not text or not text.strip():
        return None

    if _is_false_positive(text):
        return None

    lowered = _normalise(text)

    # --- Fail checks (all tiers) before any partial checks ---

    for pattern in _FAIL_PATTERNS:
        if lowered == pattern:
            return SignalResult("fail", 1.0, pattern)

    for pattern in _FAIL_PREFIX:
        if lowered.startswith(pattern) and not _AFFIRM_AFTER_NO_THAT.match(lowered):
            return SignalResult("fail", 1.0, pattern)

    for pattern in _FAIL_PATTERNS:
        if _find(lowered, pattern):
            return SignalResult("fail", 0.6, pattern)

    # --- Partial checks only if no fail signal found ---

    for pattern in _PARTIAL_PATTERNS:
        if lowered == pattern:
            return SignalResult("partial", 0.8, pattern)

    for pattern in _PARTIAL_PREFIX:
        if _starts_with_word(lowered, pattern):
            return SignalResult("partial", 0.8, pattern)

    for pattern in _PARTIAL_PATTERNS:
        if _find(lowered, pattern):
            return SignalResult("partial", 0.6, pattern)

    return None


def format_inferred_note(result: SignalResult, original: str) -> str:
    """Format the feedback note for an inferred signal."""
    short = original[:100] + "…" if len(original) > 100 else original
    return f'inferred (confidence: {result.confidence:.1f}) — "{short}"'
