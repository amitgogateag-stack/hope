"""Validate an external positive-proof work plan without executing it."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Sequence

from hope.security.positive_proof_cli import _FailClosedParser, _read_regular
from hope.security.positive_proof_matrix import (
    MAX_BUNDLE_BYTES,
    PositiveProofError,
    verify_execution_plan,
)

_FAILURE = b"POSITIVE_PROOF_PLAN_VALIDATION_FAILED\n"


def _parser() -> _FailClosedParser:
    parser = _FailClosedParser(
        description="Validate a non-authorizing external PG16/17 positive-proof plan"
    )
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--request-sha256", required=True)
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    return parser


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def run(argv: Sequence[str]) -> bytes:
    if os.name != "posix":
        raise PositiveProofError("independent verifier requires POSIX no-follow semantics")
    if not getattr(os, "O_NOFOLLOW", 0) or not getattr(os, "O_DIRECTORY", 0):
        raise PositiveProofError("independent verifier requires no-follow directory opens")
    args = _parser().parse_args(argv)
    public_key = _read_regular(args.public_key, 32)
    request = _read_regular(args.request, MAX_BUNDLE_BYTES)
    plan = _read_regular(args.plan, MAX_BUNDLE_BYTES)
    return _canonical(verify_execution_plan(
        plan,
        request,
        expected_request_sha256=args.request_sha256,
        pinned_public_key=public_key,
        now=datetime.now(timezone.utc),
    ))


def main(argv: Sequence[str] | None = None) -> int:
    try:
        result = run(sys.argv[1:] if argv is None else argv)
    except (OSError, PositiveProofError, UnicodeError, ValueError):
        sys.stderr.buffer.write(_FAILURE)
        return 65
    sys.stdout.buffer.write(result + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
