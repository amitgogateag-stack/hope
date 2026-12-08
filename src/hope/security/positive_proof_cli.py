"""Read-only CLI for validating an independently produced positive-proof archive.

Exit zero means only that the signed evidence contract is complete and valid.  This
executable has no database credential, approval write, private key, or admission path.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Never, Sequence

from hope.security.positive_proof_matrix import (
    MAX_BUNDLE_BYTES,
    MAX_CASE_EVIDENCE_BYTES,
    REQUIREMENTS,
    PositiveProofError,
    verify_matrices_from_request,
)

_DIGEST_FILE = re.compile(r"[0-9a-f]{64}\.json\Z")
_FAILURE = b"POSITIVE_PROOF_VALIDATION_FAILED\n"
_EVIDENCE_FILE_COUNT = len(REQUIREMENTS)


class _FailClosedParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise PositiveProofError("invalid command arguments")


def _read_fd(fd: int, maximum: int) -> bytes:
    chunks: list[bytes] = []
    remaining = maximum + 1
    while remaining:
        chunk = os.read(fd, min(remaining, 65536))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    value = b"".join(chunks)
    if not value or len(value) > maximum:
        raise PositiveProofError("invalid evidence file size")
    return value


def _open_no_symlink_components(path: Path, final_flags: int) -> int:
    """Open a path through pinned descriptors without following any component."""
    parts = path.parts
    if not parts or any(part in {".", ".."} for part in parts):
        raise PositiveProofError("invalid evidence path")
    absolute = path.is_absolute()
    components = parts[1:] if absolute else parts
    if not components:
        raise PositiveProofError("invalid evidence path")
    directory_flags = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW
    directory_fd = os.open(os.sep if absolute else ".", directory_flags)
    try:
        for component in components[:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=directory_fd)
            previous_fd = directory_fd
            directory_fd = next_fd
            os.close(previous_fd)
        return os.open(
            components[-1], final_flags | os.O_NOFOLLOW, dir_fd=directory_fd,
        )
    finally:
        os.close(directory_fd)


def _read_regular(path: Path, maximum: int) -> bytes:
    flags = os.O_RDONLY | os.O_CLOEXEC
    fd = _open_no_symlink_components(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PositiveProofError("evidence path is not a regular file")
        return _read_fd(fd, maximum)
    finally:
        os.close(fd)


def _bounded_directory_names(directory_fd: int) -> list[str]:
    """Inspect at most one entry beyond the exact evidence inventory."""
    with os.scandir(directory_fd) as entries:
        return [entry.name for entry in islice(entries, _EVIDENCE_FILE_COUNT + 1)]


def _read_evidence_directory(path: Path) -> dict[str, bytes]:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY
    directory_fd = _open_no_symlink_components(path, flags)
    try:
        if not stat.S_ISDIR(os.fstat(directory_fd).st_mode):
            raise PositiveProofError("evidence path is not a directory")
        names = _bounded_directory_names(directory_fd)
        if len(names) != _EVIDENCE_FILE_COUNT:
            raise PositiveProofError("evidence directory must contain exactly 20 files")
        result: dict[str, bytes] = {}
        for name in names:
            if _DIGEST_FILE.fullmatch(name) is None:
                raise PositiveProofError("invalid evidence artifact filename")
            fd = os.open(
                name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW,
                dir_fd=directory_fd,
            )
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise PositiveProofError("evidence artifact is not a regular file")
                result[name[:-5]] = _read_fd(fd, MAX_CASE_EVIDENCE_BYTES)
            finally:
                os.close(fd)
        if sorted(_bounded_directory_names(directory_fd)) != sorted(names):
            raise PositiveProofError("evidence directory changed during validation")
        return result
    finally:
        os.close(directory_fd)


def _parser() -> argparse.ArgumentParser:
    parser = _FailClosedParser(
        description="Validate signed HOPE positive-proof evidence; never issue admission"
    )
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--request-sha256", required=True)
    parser.add_argument("--public-key", required=True, type=Path,
                        help="raw pinned Ed25519 public key (32 bytes)")
    for major in (16, 17):
        parser.add_argument(f"--pg{major}-matrix", required=True, type=Path)
        parser.add_argument(f"--pg{major}-evidence", required=True, type=Path)
    return parser


def run(argv: Sequence[str]) -> dict[str, object]:
    if os.name != "posix":
        raise PositiveProofError("independent verifier requires POSIX no-follow semantics")
    if not getattr(os, "O_NOFOLLOW", 0) or not getattr(os, "O_DIRECTORY", 0):
        raise PositiveProofError("independent verifier requires no-follow directory opens")
    args = _parser().parse_args(argv)
    public_key = _read_regular(args.public_key, 32)
    request = _read_regular(args.request, MAX_BUNDLE_BYTES)
    bundles = {
        16: _read_regular(args.pg16_matrix, MAX_BUNDLE_BYTES),
        17: _read_regular(args.pg17_matrix, MAX_BUNDLE_BYTES),
    }
    evidence = {
        16: _read_evidence_directory(args.pg16_evidence),
        17: _read_evidence_directory(args.pg17_evidence),
    }
    return verify_matrices_from_request(
        bundles, request, expected_request_sha256=args.request_sha256,
        pinned_public_key=public_key, case_evidence_by_major=evidence,
        now=datetime.now(timezone.utc),
    )


def main(argv: Sequence[str] | None = None) -> int:
    try:
        result = run(sys.argv[1:] if argv is None else argv)
    except (OSError, PositiveProofError, UnicodeError, ValueError):
        sys.stderr.buffer.write(_FAILURE)
        return 65
    sys.stdout.buffer.write(
        (json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
