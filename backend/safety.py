"""PII masking, promise guardrails, and STOP opt-out detection (M6)."""

from __future__ import annotations

import re
from typing import Iterable

_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{9}\b|\b\d{10}\b")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_ADDRESS_FRAGMENT_RE = re.compile(
    r"(?:flat|house|plot|b-\d+|sector|apartment|apartments|cross|lane|colony|nagar|road|street|gali|makan)"
    r"[^,\n।]{0,60}",
    re.IGNORECASE,
)

_FORBIDDEN_PROMISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:we\s+(?:will|can|offer)|get|here\s+is|enjoy|avail|approve[d]?)\b[^.!\n]{0,40}"
        r"\b(?:refund|discount|cashback|free\s+delivery|waive[d]?|%\s*off)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:10|15|20|25|50)\s*%\s*(?:off|discount)\b", re.IGNORECASE),
)

_STOP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*stop\s*[.!।]*\s*$", re.IGNORECASE),
    re.compile(r"\bstop\b.*(?:message|messaging|bhejna|band|karo|sms|whatsapp)", re.IGNORECASE),
    re.compile(r"^\s*(?:unsubscribe|opt\s*out)\s*[.!]*\s*$", re.IGNORECASE),
)


def mask_pii(
    text: str,
    known_phones: Iterable[str] = (),
    known_addresses: Iterable[str] = (),
) -> str:
    """Redact phone numbers, emails, and street/house address fragments before LLM/logging."""
    if not text:
        return text
    masked = text
    for phone in known_phones:
        clean = (phone or "").strip()
        if clean and len(clean) >= 6:
            masked = masked.replace(clean, "[PHONE_REDACTED]")
    for addr in known_addresses:
        clean = (addr or "").strip()
        if clean and len(clean) >= 6:
            masked = masked.replace(clean, "[ADDRESS_REDACTED]")
    masked = _EMAIL_RE.sub("[EMAIL_REDACTED]", masked)
    masked = _PHONE_RE.sub("[PHONE_REDACTED]", masked)
    masked = _ADDRESS_FRAGMENT_RE.sub("[ADDRESS_REDACTED]", masked)
    return masked


def is_opt_out_message(text: str) -> bool:
    """Return True if the customer explicitly requests opt-out / STOP."""
    return any(p.search(text or "") for p in _STOP_PATTERNS)


def contains_forbidden_promise(text: str) -> bool:
    """Check whether an outbound reply promises a refund, discount, or free delivery."""
    return any(p.search(text or "") for p in _FORBIDDEN_PROMISE_PATTERNS)


def sanitize_outbound_reply(text: str, fallback: str) -> str:
    """Ensure no forbidden discount/refund promise ever leaves the system."""
    if contains_forbidden_promise(text):
        return fallback
    return text
