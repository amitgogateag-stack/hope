"""Authenticate the clean loopback dashboard before systemd reports it ready."""
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operational_health import MAX_PUBLICATION_AGE_SECONDS, publication_status
from runtime import LIMIT, trusted_file

BASE = "http://127.0.0.1:8798"
CSP = (
    "default-src 'none'; script-src 'self'; connect-src 'self'; "
    "style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
)
COMMON_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": CSP,
}
EXPECTED_RESPONSE_HEADERS = {
    "/": {**COMMON_HEADERS, "Content-Type": "text/html; charset=utf-8"},
    "/runtime.js": {
        **COMMON_HEADERS, "Content-Type": "text/javascript; charset=utf-8",
    },
    "/synthetic.js": {
        **COMMON_HEADERS, "Content-Type": "text/javascript; charset=utf-8",
    },
    "/current.json": {**COMMON_HEADERS, "Content-Type": "application/json"},
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def read(o, route):
    with o.open(BASE + route, timeout=1) as response:
        if response.status != 200:
            raise ValueError(f"unexpected clean dashboard status: {route}")
        for name, expected in EXPECTED_RESPONSE_HEADERS[route].items():
            if response.getheader(name) != expected:
                raise ValueError(f"unexpected clean dashboard header: {route} {name}")
        payload = response.read(LIMIT + 1)
    if len(payload) > LIMIT:
        raise ValueError("clean dashboard response too large")
    return payload


def wait_until_ready(expected_assets, timeout=30, *, opener=None,
                     clock=time.monotonic, epoch=time.time, sleep=time.sleep):
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    deadline = clock() + timeout
    last_retryable_failure = None
    while (remaining := deadline - clock()) > 0:
        try:
            page = read(opener, "/")
            for route, expected in expected_assets.items():
                asset = page if route == "/" else read(opener, route)
                if hashlib.sha256(asset).digest() != expected:
                    raise ValueError(f"unexpected clean dashboard asset: {route}")
            publication = publication_status(
                json.loads(read(opener, "/current.json")), epoch()
            )
        except HTTPError as error:
            if error.code != 503:
                raise
            requested = error.geturl()
            route = urlsplit(requested).path if isinstance(requested, str) else "<unknown>"
            last_retryable_failure = f"HTTP 503 {route}"
            error.close()
            sleep(min(0.1, remaining))
            continue
        except URLError as error:
            if not isinstance(error.reason, ConnectionRefusedError):
                raise
            last_retryable_failure = "connection refused"
            sleep(min(0.1, remaining))
            continue
        if (publication["state"] != "CURRENT" or publication["integrity_valid"] is not True
                or not 0 <= publication["age_seconds"] <= MAX_PUBLICATION_AGE_SECONDS):
            raise ValueError("clean dashboard publication is invalid or stale")
        return publication["slot"]
    detail = (
        f"; last retryable failure: {last_retryable_failure}"
        if last_retryable_failure else ""
    )
    raise TimeoutError(f"clean dashboard did not reach readiness{detail}")


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent
    assets = {
        route: hashlib.sha256(trusted_file(directory / name, LIMIT)).digest()
        for route, name in (
            ("/", "index.html"),
            ("/runtime.js", "runtime.js"),
            ("/synthetic.js", "verified_renderer.js"),
        )
    }
    wait_until_ready(assets)
