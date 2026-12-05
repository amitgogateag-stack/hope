#!/usr/bin/env python3
"""Fail-closed eligibility check for native independent-authority tests.

This does not grant authority or relax runtime-integrity ownership checks.  It
only explains whether the current host can exercise the same trusted OpenSSL
boundary that production verification requires.
"""
from __future__ import annotations

import argparse
import hmac
import json
from pathlib import Path
import re
import stat
import time

from hope.api import runtime_integrity


OPENSSL = Path("/usr/bin/openssl")
SHA256 = re.compile(r"[0-9a-f]{64}")
FINGERPRINT_SECONDS = 3.0


def assess(expected_sha256: str, path: Path = OPENSSL) -> dict[str, object]:
    result: dict[str, object] = {
        "schema": "hope.cloud-authority-host-check.v2",
        "state": "INELIGIBLE",
        "code": "AUTHORITY_VERIFIER_DIGEST_INVALID",
        "verifier": str(path),
    }
    if not isinstance(expected_sha256, str) or SHA256.fullmatch(expected_sha256) is None:
        return result
    result.update(
        code="AUTHORITY_VERIFIER_UNTRUSTED",
        expected_verifier_sha256=expected_sha256,
    )
    try:
        resolved = path.resolve(strict=True)
        identity = runtime_integrity._trusted(resolved, system=True)
        runtime_integrity._require(bool(identity[2] & stat.S_IXUSR), "INTERPRETER_NOT_EXECUTABLE")
        observed_sha256, _ = runtime_integrity._fingerprint(
            resolved,
            time.monotonic() + FINGERPRINT_SECONDS,
            system=True,
        )
    except (OSError, RuntimeError):
        return result
    if not hmac.compare_digest(observed_sha256, expected_sha256):
        result.update(
            code="AUTHORITY_VERIFIER_DIGEST_MISMATCH",
            verifier=str(resolved),
            observed_verifier_sha256=observed_sha256,
        )
        return result
    result.update(
        state="ELIGIBLE",
        code="AUTHORITY_VERIFIER_TRUSTED",
        verifier=str(resolved),
        observed_verifier_sha256=observed_sha256,
        identity_sha256=runtime_integrity._digest(runtime_integrity._canonical(identity)),
    )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the native authority verifier against an operator-approved SHA-256."
    )
    parser.add_argument("expected_verifier_sha256")
    arguments = parser.parse_args(argv)
    result = assess(arguments.expected_verifier_sha256)
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["state"] == "ELIGIBLE" else 3


if __name__ == "__main__":
    raise SystemExit(main())
