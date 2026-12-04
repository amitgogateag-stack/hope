"""Build an operator-pinned positive-proof request without generating custody data."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from typing import Sequence

from hope.security.positive_proof_cli import _FailClosedParser, _read_regular
from hope.security.positive_proof_matrix import PositiveProofError, build_proof_request

_FAILURE = b"POSITIVE_PROOF_REQUEST_FAILED\n"
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _parser() -> _FailClosedParser:
    parser = _FailClosedParser(
        description="Build a non-authorizing operator positive-proof request"
    )
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--signer", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--tested-commit", required=True)
    parser.add_argument("--harness-sha256", required=True)
    parser.add_argument("--policy-generation", required=True, type=int)
    parser.add_argument("--observer-host-sha256", required=True)
    parser.add_argument("--pg16-cluster-sha256", required=True)
    parser.add_argument("--pg17-cluster-sha256", required=True)
    parser.add_argument("--pg16-challenge-sha256", required=True)
    parser.add_argument("--pg17-challenge-sha256", required=True)
    parser.add_argument("--requested-at", required=True)
    parser.add_argument("--not-after", required=True)
    return parser


def _timestamp(value: str) -> datetime:
    return datetime.strptime(value, _TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)


def run(argv: Sequence[str]) -> bytes:
    if os.name != "posix":
        raise PositiveProofError("request builder requires POSIX no-follow semantics")
    if not getattr(os, "O_NOFOLLOW", 0) or not getattr(os, "O_DIRECTORY", 0):
        raise PositiveProofError("request builder requires no-follow directory opens")
    args = _parser().parse_args(argv)
    public_key = _read_regular(args.public_key, 32)
    return build_proof_request(
        pinned_public_key=public_key,
        signer=args.signer,
        source_commit=args.source_commit,
        tested_commit=args.tested_commit,
        harness_sha256=args.harness_sha256,
        policy_generation=args.policy_generation,
        observer_host_sha256=args.observer_host_sha256,
        database_cluster_sha256s={
            16: args.pg16_cluster_sha256,
            17: args.pg17_cluster_sha256,
        },
        challenges={
            16: args.pg16_challenge_sha256,
            17: args.pg17_challenge_sha256,
        },
        requested_at=_timestamp(args.requested_at),
        not_after=_timestamp(args.not_after),
    )


def main(argv: Sequence[str] | None = None) -> int:
    try:
        request = run(sys.argv[1:] if argv is None else argv)
    except (OSError, PositiveProofError, UnicodeError, ValueError):
        sys.stderr.buffer.write(_FAILURE)
        return 65
    sys.stdout.buffer.write(request)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
