"""The clean web gate authenticates every executable dashboard asset."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit

import pytest


SOURCE = (
    Path(__file__).parents[2]
    / "deploy/synthetic_research/clean_target/wait_for_web.py"
)
sys.path.insert(0, str(SOURCE.parent.parent))
SPEC = importlib.util.spec_from_file_location("synthetic_web_readiness", SOURCE)
readiness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(readiness)


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, _limit):
        return self.payload


class Opener:
    def __init__(self, payloads, failures=0):
        self.payloads = payloads
        self.failures = failures
        self.routes = []

    def open(self, url, timeout):
        assert timeout == 1
        route = urlsplit(url).path
        self.routes.append(route)
        if self.failures:
            self.failures -= 1
            raise URLError(ConnectionRefusedError())
        return Response(self.payloads[route])


ASSETS = {
    "/": b"index",
    "/runtime.js": b"runtime",
    "/synthetic.js": b"renderer",
}
EXPECTED = {
    route: hashlib.sha256(payload).digest()
    for route, payload in ASSETS.items()
}
PUBLICATION = json.dumps({"state": "CURRENT"}).encode()


def verified(_document, _now):
    return {"state": "CURRENT", "integrity_valid": True, "age_seconds": 1, "slot": 17}


def test_delayed_server_authenticates_page_scripts_and_publication(monkeypatch):
    monkeypatch.setattr(readiness, "publication_status", verified)
    opener = Opener({**ASSETS, "/current.json": PUBLICATION}, failures=1)
    ticks = iter((0, 0, 0, 0))

    assert readiness.wait_until_ready(
        EXPECTED, opener=opener, clock=lambda: next(ticks), epoch=lambda: 1,
        sleep=lambda _seconds: None,
    ) == 17
    assert opener.routes == ["/", "/", "/runtime.js", "/synthetic.js", "/current.json"]


@pytest.mark.parametrize("route", ("/", "/runtime.js", "/synthetic.js"))
def test_any_mismatched_dashboard_asset_fails_closed(monkeypatch, route):
    monkeypatch.setattr(readiness, "publication_status", verified)
    payloads = {**ASSETS, route: b"wrong", "/current.json": PUBLICATION}

    with pytest.raises(ValueError, match="unexpected clean dashboard asset"):
        readiness.wait_until_ready(
            EXPECTED, opener=Opener(payloads), clock=lambda: 0,
            epoch=lambda: 1, sleep=lambda _seconds: None,
        )
