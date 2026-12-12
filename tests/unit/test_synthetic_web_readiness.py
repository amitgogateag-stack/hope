"""The clean web gate authenticates every executable dashboard asset."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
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
    def __init__(self, payload, headers, status=200):
        self.payload = payload
        self.headers = headers
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, _limit):
        return self.payload

    def getheader(self, name):
        return self.headers.get(name)


class Opener:
    def __init__(self, payloads, failures=0, errors=(), headers=None, statuses=None):
        self.payloads = payloads
        self.failures = failures
        self.errors = list(errors)
        self.headers = headers or {}
        self.statuses = statuses or {}
        self.routes = []

    def open(self, url, timeout):
        assert timeout == 1
        route = urlsplit(url).path
        self.routes.append(route)
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        if self.failures:
            self.failures -= 1
            raise URLError(ConnectionRefusedError())
        headers = self.headers.get(route, readiness.EXPECTED_RESPONSE_HEADERS[route])
        return Response(self.payloads[route], headers, self.statuses.get(route, 200))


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


def test_transient_service_unavailable_is_retried_within_deadline(monkeypatch):
    monkeypatch.setattr(readiness, "publication_status", verified)
    unavailable = HTTPError(readiness.BASE + "/", 503, "unavailable", {}, None)
    opener = Opener(
        {**ASSETS, "/current.json": PUBLICATION}, errors=(unavailable,),
    )
    ticks = iter((0, 0, 0, 0))

    assert readiness.wait_until_ready(
        EXPECTED, opener=opener, clock=lambda: next(ticks), epoch=lambda: 1,
        sleep=lambda _seconds: None,
    ) == 17
    assert opener.routes == ["/", "/", "/runtime.js", "/synthetic.js", "/current.json"]


def test_transient_publication_unavailable_retries_complete_authentication(monkeypatch):
    monkeypatch.setattr(readiness, "publication_status", verified)
    unavailable = HTTPError(
        readiness.BASE + "/current.json", 503, "unavailable", {}, None,
    )
    opener = Opener(
        {**ASSETS, "/current.json": PUBLICATION},
        errors=(None, None, None, unavailable),
    )
    ticks = iter((0, 0, 0, 0))

    assert readiness.wait_until_ready(
        EXPECTED, opener=opener, clock=lambda: next(ticks), epoch=lambda: 1,
        sleep=lambda _seconds: None,
    ) == 17
    assert opener.routes == [
        "/", "/runtime.js", "/synthetic.js", "/current.json",
        "/", "/runtime.js", "/synthetic.js", "/current.json",
    ]


def test_service_unavailable_retry_remains_bounded():
    unavailable = HTTPError(readiness.BASE + "/", 503, "unavailable", {}, None)
    opener = Opener({**ASSETS, "/current.json": PUBLICATION}, errors=(unavailable,))
    ticks = iter((0, 0.5, 1))
    sleeps = []

    with pytest.raises(TimeoutError, match=(
        "did not reach readiness; last retryable failure: HTTP 503 /$"
    )):
        readiness.wait_until_ready(
            EXPECTED, timeout=1, opener=opener, clock=lambda: next(ticks),
            epoch=lambda: 1, sleep=sleeps.append,
        )

    assert opener.routes == ["/"]
    assert sleeps == [0.1]


def test_terminal_retry_diagnostic_identifies_publication_route():
    unavailable = HTTPError(
        readiness.BASE + "/current.json", 503, "unavailable", {}, None,
    )
    opener = Opener(
        {**ASSETS, "/current.json": PUBLICATION},
        errors=(None, None, None, unavailable),
    )
    ticks = iter((0, 0.5, 1))

    with pytest.raises(TimeoutError, match=(
        "last retryable failure: HTTP 503 /current.json$"
    )):
        readiness.wait_until_ready(
            EXPECTED, timeout=1, opener=opener, clock=lambda: next(ticks),
            epoch=lambda: 1, sleep=lambda _seconds: None,
        )


def test_terminal_retry_diagnostic_identifies_connection_refusal():
    opener = Opener({**ASSETS, "/current.json": PUBLICATION}, failures=1)
    ticks = iter((0, 0.5, 1))

    with pytest.raises(TimeoutError, match=(
        "last retryable failure: connection refused$"
    )):
        readiness.wait_until_ready(
            EXPECTED, timeout=1, opener=opener, clock=lambda: next(ticks),
            epoch=lambda: 1, sleep=lambda _seconds: None,
        )


@pytest.mark.parametrize("status", (400, 401, 403, 404, 500, 502, 504))
def test_non_503_http_failure_is_not_retried(status):
    error = HTTPError(readiness.BASE + "/", status, "failure", {}, None)
    opener = Opener({**ASSETS, "/current.json": PUBLICATION}, errors=(error,))

    with pytest.raises(HTTPError) as observed:
        readiness.wait_until_ready(
            EXPECTED, opener=opener, clock=lambda: 0,
            epoch=lambda: 1, sleep=lambda _seconds: None,
        )

    assert observed.value.code == status
    assert opener.routes == ["/"]


@pytest.mark.parametrize("route", ("/", "/runtime.js", "/synthetic.js", "/current.json"))
def test_any_wrong_content_type_fails_closed(monkeypatch, route):
    monkeypatch.setattr(readiness, "publication_status", verified)
    headers = dict(readiness.EXPECTED_RESPONSE_HEADERS[route])
    headers["Content-Type"] = "application/octet-stream"

    with pytest.raises(ValueError, match="unexpected clean dashboard header"):
        readiness.wait_until_ready(
            EXPECTED, opener=Opener(
                {**ASSETS, "/current.json": PUBLICATION}, headers={route: headers},
            ), clock=lambda: 0, epoch=lambda: 1, sleep=lambda _seconds: None,
        )


@pytest.mark.parametrize("name", tuple(readiness.COMMON_HEADERS))
def test_any_missing_security_header_fails_closed(name):
    headers = dict(readiness.EXPECTED_RESPONSE_HEADERS["/"])
    del headers[name]

    with pytest.raises(ValueError, match="unexpected clean dashboard header"):
        readiness.wait_until_ready(
            EXPECTED, opener=Opener(
                {**ASSETS, "/current.json": PUBLICATION}, headers={"/": headers},
            ), clock=lambda: 0, epoch=lambda: 1, sleep=lambda _seconds: None,
        )


def test_successful_non_200_response_fails_closed():
    with pytest.raises(ValueError, match="unexpected clean dashboard status"):
        readiness.wait_until_ready(
            EXPECTED, opener=Opener(
                {**ASSETS, "/current.json": PUBLICATION}, statuses={"/": 204},
            ), clock=lambda: 0, epoch=lambda: 1, sleep=lambda _seconds: None,
        )


@pytest.mark.parametrize("route", ("/", "/runtime.js", "/synthetic.js"))
def test_any_mismatched_dashboard_asset_fails_closed(monkeypatch, route):
    monkeypatch.setattr(readiness, "publication_status", verified)
    payloads = {**ASSETS, route: b"wrong", "/current.json": PUBLICATION}

    with pytest.raises(ValueError, match="unexpected clean dashboard asset"):
        readiness.wait_until_ready(
            EXPECTED, opener=Opener(payloads), clock=lambda: 0,
            epoch=lambda: 1, sleep=lambda _seconds: None,
        )
