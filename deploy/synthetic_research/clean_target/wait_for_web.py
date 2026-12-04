"""Authenticate the clean loopback dashboard before systemd reports it ready."""
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.error import URLError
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


def wait_until_ready(expected_index, timeout=30, *, opener=None,
                     clock=time.monotonic, epoch=time.time, sleep=time.sleep):
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    deadline = clock() + timeout
    while (remaining := deadline - clock()) > 0:
        try:
            page = read(opener, "/")
        except URLError as error:
            if not isinstance(error.reason, ConnectionRefusedError):
                raise
            sleep(min(0.1, remaining))
            continue
        if hashlib.sha256(page).digest() != expected_index:
            raise ValueError("unexpected clean dashboard page")
        publication = publication_status(json.loads(read(opener, "/current.json")), epoch())
        if (publication["state"] != "CURRENT" or publication["integrity_valid"] is not True
                or not 0 <= publication["age_seconds"] <= MAX_PUBLICATION_AGE_SECONDS):
            raise ValueError("clean dashboard publication is invalid or stale")
        return publication["slot"]
    raise TimeoutError("clean dashboard did not reach readiness")


if __name__ == "__main__":
    index = trusted_file(Path(__file__).resolve().with_name("index.html"), LIMIT)
    wait_until_ready(hashlib.sha256(index).digest())
