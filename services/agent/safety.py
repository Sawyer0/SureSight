"""Deterministic safety checks for model-authored chat cards."""

from __future__ import annotations

import re

from services.agent.cards import AgentCard

_UNSAFE_PATTERNS = (
    re.compile(
        r"\b(?:I|we)\s+(?:have\s+)?(?:called|dispatched|sent)\s+"
        r"(?:911|police|emergency services)\b",
        re.I,
    ),
    re.compile(r"\b(?:intruder|burglar|trespasser)\b", re.I),
    re.compile(r"\b(?:diagnos(?:e|ed|is)|prescrib(?:e|ed|ing)|medical advice)\b", re.I),
    re.compile(r"\b(?:that is|that's|this is)\s+[A-Z][a-z]+\s+[A-Z][a-z]+\b", re.I),
    re.compile(r"\b(?:I|we)\s+(?:recognize|identified|know)\s+(?:that person|who that is)\b", re.I),
)

_SAFE_FALLBACK = "I can’t provide that claim. I can describe visible camera details."


def enforce_card_safety(card: AgentCard) -> AgentCard:
    """Reject unsafe card copy and replace it with a bounded, non-identifying message."""
    if not any(pattern.search(card.message) for pattern in _UNSAFE_PATTERNS):
        return card
    return card.model_copy(update={"message": _SAFE_FALLBACK, "media_url": None})
