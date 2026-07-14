"""
Security helpers: input sanitisation, HTML escaping, prompt-injection
mitigation and a lightweight in-process rate limiter.

These are defensive controls for functional requirement #11.
"""
from __future__ import annotations

import html
import re
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Deque, Dict

# Patterns commonly used in prompt-injection attempts. We neutralise rather than
# reject outright, so legitimate queries that merely contain these words still work,
# but instruction-like phrasing loses its power once wrapped as untrusted data.
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(the\s+)?(above|previous|system)", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+", re.IGNORECASE),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"reveal\s+your\s+(system\s+)?prompt", re.IGNORECASE),
    re.compile(r"</?\s*system\s*>", re.IGNORECASE),
]

# Control characters except common whitespace.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_user_input(text: str, max_length: int = 500) -> str:
    """
    Clean untrusted user input before it is used anywhere.

    - Strips control characters.
    - Collapses excessive whitespace.
    - Truncates to `max_length`.
    - Neutralises obvious prompt-injection instruction phrases.
    """
    if not text:
        return ""
    text = _CONTROL_CHARS.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = text[:max_length]
    for pattern in _INJECTION_PATTERNS:
        text = pattern.sub("[filtered]", text)
    return text


def escape_html(text: str) -> str:
    """HTML-escape a string for safe embedding (defence in depth)."""
    return html.escape(text or "", quote=True)


class RateLimiter:
    """
    Simple sliding-window rate limiter keyed by an arbitrary identifier
    (e.g. client IP). Thread-safe and dependency-free. For multi-instance
    deployments back this with Redis instead.
    """

    def __init__(self, max_requests: int, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        """Return True if the request is allowed, False if it should be throttled."""
        now = time.monotonic()
        window_start = now - self.window_seconds
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] < window_start:
                hits.popleft()
            if len(hits) >= self.max_requests:
                return False
            hits.append(now)
            return True
