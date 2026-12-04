#!/usr/bin/env python3
"""Fail-closed eligibility check for native independent-authority tests.

This does not grant authority or relax runtime-integrity ownership checks.  It
only explains whether the current host can exercise the same trusted OpenSSL
boundary that production verification requires.
"""
from __future__ import annotations

import json
from pathlib import Path
import stat

from hope.api import runtime_integrity


OPENSSL = Path("/usr/bin/openssl")


def assess(path: Path = OPENSSL) -> dict[str, object]:
    result: dict[str, object] = {
        "schema": "hope.cloud-authority-host-check.v1",
        "state": "INELIGIBLE",
        "code": "AUTHORITY_VERIFIER_UNTRUSTED",
        "verifier": str(path),
    }
    try:
        resolved = path.resolve(strict=True)
        identity = runtime_integrity._trusted(resolved, system=True)
        runtime_integrity._require(bool(identity[2] & stat.S_IXUSR), "INTERPRETER_NOT_EXECUTABLE")
    except (OSError, RuntimeError):
        return result
    result.update(
        state="ELIGIBLE",
        code="AUTHORITY_VERIFIER_TRUSTED",
        verifier=str(resolved),
        identity_sha256=runtime_integrity._digest(runtime_integrity._canonical(identity)),
    )
    return result


def main() -> int:
    result = assess()
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["state"] == "ELIGIBLE" else 3


if __name__ == "__main__":
    raise SystemExit(main())
