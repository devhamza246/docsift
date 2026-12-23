"""Thin httpx wrapper around the Docsift API. All business rules stay in the API."""

import os
from typing import Any

import httpx
import streamlit as st

DEFAULT_URL = "http://127.0.0.1:8790"


class ApiError(Exception):
    """Base for errors raised by the client wrapper."""

    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.message = message
        self.status = status


class Unavailable(ApiError):
    """API unreachable or 5xx without a known detail."""


class DemoPaused(ApiError):
    pass


class QueueFull(ApiError):
    pass


class RateLimited(ApiError):
    def __init__(self, message: str = "", retry_after: int | None = None):
        super().__init__(message, 429)
        self.retry_after = retry_after


class Rejected(ApiError):
    """413/415/422: the request was refused; message is the API's detail."""


class AlreadyReviewed(ApiError):
    pass


class NotFound(ApiError):
    pass


def _request_headers() -> dict[str, str]:
    try:
        return {k.lower(): v for k, v in st.context.headers.items()}
    except Exception:
        return {}


def visitor_ip(headers: dict[str, str]) -> str | None:
    h = {k.lower(): v for k, v in headers.items()}
    cf = (h.get("cf-connecting-ip") or "").strip()
    if cf:
        return cf
    first = (h.get("x-forwarded-for") or "").split(",")[0].strip()
    return first or None


def api_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Headers for every API call. X-Forwarded-For is overwritten, never appended."""
    out = dict(extra or {})
    ip = visitor_ip(_request_headers())
    if ip:
        out["X-Forwarded-For"] = ip
    return out


def get_client() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ.get("API_URL", DEFAULT_URL),
        timeout=httpx.Timeout(10.0, connect=3.0),
    )


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
        return d if isinstance(d, str) else "Request failed."
    except Exception:
        return "Request failed."


def _raise(r: httpx.Response) -> None:
    if r.is_success:
        return
    detail = _detail(r)
    if r.status_code == 503:
        if detail == "demo_paused":
            raise DemoPaused(detail, 503)
        if detail == "queue_full":
            raise QueueFull(detail, 503)
        raise Unavailable(detail, 503)
    if r.status_code == 429:
        ra = r.headers.get("Retry-After", "")
        raise RateLimited(detail, int(ra) if ra.isdigit() else None)
    if r.status_code == 409:
        raise AlreadyReviewed(detail, 409)
    if r.status_code == 404:
        raise NotFound(detail, 404)
    if r.status_code in (413, 415, 422):
        raise Rejected(detail, r.status_code)
    raise Unavailable(detail, r.status_code)


def _call(method: str, path: str, **kw: Any) -> httpx.Response:
    kw["headers"] = api_headers(kw.pop("headers", None))
    try:
        with get_client() as c:
            r = c.request(method, path, **kw)
    except httpx.HTTPError:
        raise Unavailable("The API is not reachable.") from None
    _raise(r)
    return r


def get_status() -> dict:
    return _call("GET", "/status").json()


def upload(name: str, data: bytes, mime: str | None, visitor: str) -> dict:
    files = {"file": (name, data, mime or "application/octet-stream")}
    return _call("POST", "/documents", files=files, headers={"X-Visitor": visitor}).json()


def get_document(doc_id: str) -> dict:
    return _call("GET", f"/documents/{doc_id}").json()


def get_file(doc_id: str) -> bytes:
    return _call("GET", f"/documents/{doc_id}/file").content


def list_review(doc_ids: list[str]) -> list[dict]:
    """Open review items of these documents (the API takes at most 100 ids; the newest win)."""
    if not doc_ids:
        return []
    return _call("GET", "/review", params={"document_id": doc_ids[-100:]}).json()


def submit_review(item_id: str, value: Any, reviewer: str | None = None) -> dict:
    headers = {"X-Reviewer": reviewer} if reviewer else None
    return _call("POST", f"/review/{item_id}", json={"value": value}, headers=headers).json()
