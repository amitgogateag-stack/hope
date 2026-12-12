"""Authenticate the clean loopback dashboard before systemd reports it ready."""
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operational_health import MAX_PUBLICATION_AGE_SECONDS, publication_status
from runtime import LIMIT, trusted_file

BASE = "http://127.0.0.1:8798"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def read(o, route):
    with o.open(BASE + route, timeout=1) as response:
        payload = response.read(LIMIT + 1)
    if len(payload) > LIMIT:
        raise ValueError("clean dashboard response too large")
    return payload


def wait_until_ready(expected_assets, timeout=30, *, opener=None,
                     clock=time.monotonic, epoch=time.time, sleep=time.sleep):
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    deadline = clock() + timeout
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
            error.close()
            sleep(min(0.1, remaining))
            continue
        except URLError as error:
            if not isinstance(error.reason, ConnectionRefusedError):
                raise
            sleep(min(0.1, remaining))
            continue
        if (publication["state"] != "CURRENT" or publication["integrity_valid"] is not True
                or not 0 <= publication["age_seconds"] <= MAX_PUBLICATION_AGE_SECONDS):
            raise ValueError("clean dashboard publication is invalid or stale")
        return publication["slot"]
    raise TimeoutError("clean dashboard did not reach readiness")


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
