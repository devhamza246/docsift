"""Public-demo guards: upload validation, per-visitor rate limit, daily spend cap."""

import hashlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import SpendDay
from app.pipeline.text import UnreadableDocument, page_count

_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"
_PDF = b"%PDF-"


def detect_mime(data: bytes) -> str | None:
    """Content type from magic bytes only; the filename and client header are never trusted."""
    if data.startswith(_PDF):
        return "application/pdf"
    if data.startswith(_PNG):
        return "image/png"
    if data.startswith(_JPEG):
        return "image/jpeg"
    return None


def inspect_upload(data: bytes) -> tuple[str, int]:
    """Validate an upload; return (mime, pages). Raises HTTPException 413/415/422."""
    s = get_settings()
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"File is larger than {s.max_upload_mb} MB.")
    mime = detect_mime(data)
    if mime is None:
        raise HTTPException(415, "Unsupported file type; upload a PDF, PNG or JPEG.")
    try:
        pages = page_count(data)
    except UnreadableDocument as e:
        raise HTTPException(422, str(e.reason)) from None
    if pages > s.max_pages:
        raise HTTPException(422, "Too many pages.")
    return mime, pages


def check_upload(data: bytes, filename: str) -> str:
    """Return the detected mime type or raise. `filename` is accepted for API symmetry and ignored."""
    return inspect_upload(data)[0]


class RateLimiter:
    """In-memory sliding window of `per_min` hits per key per 60 s (single API process)."""

    WINDOW = 60.0
    MAX_KEYS = 10_000

    def __init__(self, per_min: int, clock: Callable[[], float] = time.monotonic):
        self.per_min = per_min
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _evict(self, now: float) -> None:
        """Hard cap on tracked keys: drop expired entries first, then the least recently used."""
        self._hits = {k: q for k, q in self._hits.items() if q and now - q[-1] < self.WINDOW}
        excess = len(self._hits) - (self.MAX_KEYS - 1)
        if excess > 0:
            oldest = sorted(self._hits, key=lambda k: self._hits[k][-1])[:excess]
            for k in oldest:
                del self._hits[k]

    def hit(self, key: str) -> int | None:
        """Record a hit. Returns None if allowed, else the Retry-After seconds."""
        now = self._clock()
        with self._lock:
            if len(self._hits) >= self.MAX_KEYS and key not in self._hits:
                self._evict(now)
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= self.WINDOW:
                q.popleft()
            if len(q) >= self.per_min:
                return max(1, math.ceil(self.WINDOW - (now - q[0])))
            q.append(now)
            return None


def client_ip(request: Request, trust_proxy_headers: bool) -> str:
    # The first X-Forwarded-For entry is client-controlled unless the proxy that calls us
    # (the Streamlit UI) OVERWRITES the header with the visitor IP instead of appending to it.
    if trust_proxy_headers:
        cf = request.headers.get("cf-connecting-ip", "").strip()
        if cf:
            return cf
        xff = request.headers.get("x-forwarded-for", "")
        first = xff.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def ip_key(ip: str) -> str:
    """Rate-limit key: raw IPs are never stored or logged."""
    return hashlib.sha256(ip.encode()).hexdigest()


def today_utc():
    return datetime.now(UTC).date()


def spend_today(session: Session):
    row = session.get(SpendDay, today_utc())
    return row.usd if row else 0


def spend_ok(session: Session) -> bool:
    return float(spend_today(session)) < get_settings().daily_spend_cap_usd
