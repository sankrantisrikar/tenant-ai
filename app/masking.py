"""Mask sensitive values before text is sent to a model, and restore them after.

Pattern based. It catches common formats only. See README "Known limitations".
"""
from __future__ import annotations

import re

# Order matters: more specific patterns run first so a card number is not read as a phone.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\b")),
    ("CARD", re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")),
    # Government-ID-like: US SSN shape (3-2-4) and a 12 digit id in 4-4-4 groups.
    ("GOVID", re.compile(r"(?<![\w-])(?:\d{3}-\d{2}-\d{4}|\d{4}[ -]\d{4}[ -]\d{4})(?![\w-])")),
    ("PHONE", re.compile(
        r"(?<![\w-])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)[ .-]?|\d{2,4}[ .-])\d{3,4}[ .-]?\d{3,4}(?![\w-])")),
]
PLACEHOLDER = re.compile(r"\[(?:EMAIL|CARD|GOVID|PHONE)_\d+\]")


class Masker:
    """One instance per request so the same value always maps to the same placeholder."""

    def __init__(self) -> None:
        self.mapping: dict[str, str] = {}  # placeholder -> raw value
        self._by_value: dict[str, str] = {}
        self._counts: dict[str, int] = {}

    def mask(self, text: str) -> str:
        for kind, pattern in PATTERNS:
            text = pattern.sub(lambda m, kind=kind: self._placeholder(kind, m.group(0)), text)
        return text

    def _placeholder(self, kind: str, raw: str) -> str:
        if raw not in self._by_value:
            self._counts[kind] = self._counts.get(kind, 0) + 1
            placeholder = f"[{kind}_{self._counts[kind]}]"
            self._by_value[raw] = placeholder
            self.mapping[placeholder] = raw
        return self._by_value[raw]

    def unmask(self, text: str) -> str:
        """Restore known placeholders. Unknown placeholders are left as they are."""
        return PLACEHOLDER.sub(lambda m: self.mapping.get(m.group(0), m.group(0)), text)

    @property
    def counts(self) -> dict[str, int]:
        return dict(self._counts)


def find_sensitive(text: str) -> list[str]:
    """Raw sensitive-looking values in text, ignoring placeholders."""
    found: list[str] = []
    for _, pattern in PATTERNS:
        found += pattern.findall(text)
        text = pattern.sub(" ", text)
    return found
