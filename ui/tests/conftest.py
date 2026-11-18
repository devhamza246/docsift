import sys
from pathlib import Path

import httpx
import pytest

UI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(UI))

import api  # noqa: E402

ORIG_REQUEST_HEADERS = api._request_headers

# 1x1 PNG
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


class Stub:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], httpx.Response | callable] = {}
        self.headers = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        r = self.routes.get((request.method, request.url.path))
        if r is None:
            return httpx.Response(404, json={"detail": "Not found."})
        return r(request) if callable(r) else r

    def set(self, method, path, status=200, json=None, content=None, headers=None):
        self.routes[(method, path)] = httpx.Response(status, json=json, content=content, headers=headers)


@pytest.fixture
def stub(monkeypatch):
    s = Stub()
    s.set("GET", "/status", json={"status": "ok", "spend_today_usd": "0.000000", "cap_usd": "5.000000",
                                  "resets_at": "2026-11-19T00:00:00+00:00", "pending": 0})
    s.set("GET", "/review", json=[])
    s.set("GET", "/documents", json=[])
    monkeypatch.setattr(api, "get_client", lambda: httpx.Client(
        base_url="http://api.test", transport=httpx.MockTransport(s.handler)))
    monkeypatch.setattr(api, "_request_headers", lambda: s.headers)
    return s


@pytest.fixture
def app_test(stub):
    from streamlit.testing.v1 import AppTest

    def make():
        return AppTest.from_file(str(UI / "app.py"), default_timeout=20)

    return make
