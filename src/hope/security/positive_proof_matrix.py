"""Strict offline validation for independently signed positive-proof matrices.

This module validates evidence produced by a separately managed observer.  It does
not issue a database approval, authorize PAPER, or make worker-supplied evidence
trusted.  The caller must pin the public key, signer identity, challenges, commits,
and harness digest out of band.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PROTOCOL = "hope-independent-positive-proof-matrix-v1"
DOMAIN = b"HOPE-INDEPENDENT-POSITIVE-PROOF-MATRIX-V1\x00"
MAX_BUNDLE_BYTES = 1_048_576
MAX_LIFETIME = timedelta(minutes=15)

REQUIREMENTS = (
    "forged_authority_signature",
    "wrong_key_or_scope",
    "borrowed_session_approval",
    "controller_replacement",
    "wrong_namespace_or_image",
    "expired_or_revoked_authority",
    "halt_concurrent_admission",
    "policy_generation_rollback",
    "duplicate_or_replayed_approval",
    "worker_privilege_escalation",
    "bootstrap_financial_write",
    "direct_sql_bypass",
    "commit_after_expiry",
    "unknown_commit_outcome",
    "restart_partial_admission",
    "concurrent_controllers",
    "missing_or_crashed_verifier",
    "revocation_running_transaction",
    "authorized_one_cycle_paper",
    "failed_reconciliation_or_missing_audit",
)

_HEX40 = re.compile(r"[0-9a-f]{40}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}\Z")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z\Z")
_PAYLOAD_KEYS = {
    "protocol", "signer", "public_key_sha256", "source_commit",
    "tested_commit", "postgres_major", "challenge_sha256", "harness_sha256",
    "observer_host_sha256", "database_cluster_sha256", "policy_generation",
    "observed_from", "observed_until", "issued_at", "expires_at", "cases",
}
_CASE_KEYS = {"requirement", "status", "evidence_sha256", "case_nonce_sha256"}


class PositiveProofError(ValueError):
    """The evidence is malformed, stale, untrusted, or incomplete."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PositiveProofError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise PositiveProofError("non-finite JSON value")


def _reject_float(_value: str) -> Any:
    raise PositiveProofError("floating-point JSON value")


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise PositiveProofError("non-canonical evidence value") from exc


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _require_hex(value: object, pattern: re.Pattern[str], field: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise PositiveProofError(f"invalid {field}")
    return value


def _timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str) or _TIMESTAMP.fullmatch(value) is None:
        raise PositiveProofError(f"invalid {field}")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError as exc:
        raise PositiveProofError(f"invalid {field}") from exc


def _case_nonce(challenge: str, requirement: str) -> str:
    return _sha256(bytes.fromhex(challenge) + b"\x00" + requirement.encode("ascii"))


def verify_signed_matrix(
    raw: bytes,
    *,
    pinned_public_key: bytes,
    expected_signer: str,
    expected_source_commit: str,
    expected_tested_commit: str,
    expected_postgres_major: int,
    expected_challenge_sha256: str,
    expected_harness_sha256: str,
    now: datetime,
) -> dict[str, Any]:
    """Validate one PG16/17 proof matrix without granting admission authority."""
    if len(raw) > MAX_BUNDLE_BYTES:
        raise PositiveProofError("evidence bundle too large")
    if len(pinned_public_key) != 32:
        raise PositiveProofError("invalid pinned public key")
    if now.tzinfo is None or now.utcoffset() is None:
        raise PositiveProofError("now must be timezone-aware")
    now = now.astimezone(timezone.utc)
    try:
        envelope = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_reject_constant, parse_float=_reject_float,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PositiveProofError("invalid evidence JSON") from exc
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise PositiveProofError("invalid evidence envelope")
    payload = envelope["payload"]
    if not isinstance(payload, dict) or set(payload) != _PAYLOAD_KEYS:
        raise PositiveProofError("invalid evidence payload")
    if payload["protocol"] != PROTOCOL:
        raise PositiveProofError("wrong evidence protocol")
    if not isinstance(payload["signer"], str) or _IDENTITY.fullmatch(payload["signer"]) is None:
        raise PositiveProofError("invalid signer identity")
    if payload["signer"] != expected_signer:
        raise PositiveProofError("unexpected signer identity")
    key_fingerprint = _sha256(pinned_public_key)
    if payload["public_key_sha256"] != key_fingerprint:
        raise PositiveProofError("public key fingerprint mismatch")

    source = _require_hex(payload["source_commit"], _HEX40, "source commit")
    tested = _require_hex(payload["tested_commit"], _HEX40, "tested commit")
    challenge = _require_hex(payload["challenge_sha256"], _HEX64, "challenge")
    harness = _require_hex(payload["harness_sha256"], _HEX64, "harness digest")
    _require_hex(payload["observer_host_sha256"], _HEX64, "observer host identity")
    _require_hex(payload["database_cluster_sha256"], _HEX64, "database cluster identity")
    if source != expected_source_commit or tested != expected_tested_commit:
        raise PositiveProofError("commit binding mismatch")
    if challenge != expected_challenge_sha256:
        raise PositiveProofError("challenge binding mismatch")
    if harness != expected_harness_sha256:
        raise PositiveProofError("harness binding mismatch")
    if payload["postgres_major"] != expected_postgres_major or expected_postgres_major not in (16, 17):
        raise PositiveProofError("PostgreSQL major mismatch")
    if type(payload["policy_generation"]) is not int or payload["policy_generation"] < 1:
        raise PositiveProofError("invalid policy generation")

    observed_from = _timestamp(payload["observed_from"], "observation start")
    observed_until = _timestamp(payload["observed_until"], "observation end")
    issued_at = _timestamp(payload["issued_at"], "issuance time")
    expires_at = _timestamp(payload["expires_at"], "expiry time")
    if not observed_from < observed_until <= issued_at <= now <= expires_at:
        raise PositiveProofError("invalid or stale evidence interval")
    if expires_at - issued_at > MAX_LIFETIME:
        raise PositiveProofError("evidence lifetime too long")

    cases = payload["cases"]
    if not isinstance(cases, list) or len(cases) != len(REQUIREMENTS):
        raise PositiveProofError("incomplete proof matrix")
    evidence_digests: set[str] = set()
    for expected_requirement, item in zip(REQUIREMENTS, cases, strict=True):
        if not isinstance(item, dict) or set(item) != _CASE_KEYS:
            raise PositiveProofError("invalid proof case")
        if item["requirement"] != expected_requirement or item["status"] != "PASS":
            raise PositiveProofError("missing or failed proof case")
        digest = _require_hex(item["evidence_sha256"], _HEX64, "case evidence digest")
        if digest in evidence_digests:
            raise PositiveProofError("reused case evidence digest")
        evidence_digests.add(digest)
        if item["case_nonce_sha256"] != _case_nonce(challenge, expected_requirement):
            raise PositiveProofError("case nonce mismatch")

    signature_text = envelope["signature"]
    if not isinstance(signature_text, str):
        raise PositiveProofError("invalid evidence signature")
    try:
        signature = base64.b64decode(signature_text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise PositiveProofError("invalid evidence signature") from exc
    if base64.b64encode(signature).decode("ascii") != signature_text:
        raise PositiveProofError("non-canonical evidence signature")
    try:
        Ed25519PublicKey.from_public_bytes(pinned_public_key).verify(
            signature, DOMAIN + _canonical(payload)
        )
    except (InvalidSignature, ValueError) as exc:
        raise PositiveProofError("evidence signature verification failed") from exc

    return {
        "protocol": PROTOCOL,
        "matrix_complete": True,
        "postgres_major": expected_postgres_major,
        "signer": expected_signer,
        "public_key_sha256": key_fingerprint,
        "source_commit": source,
        "tested_commit": tested,
        "harness_sha256": harness,
        "challenge_sha256": challenge,
        "observer_host_sha256": payload["observer_host_sha256"],
        "database_cluster_sha256": payload["database_cluster_sha256"],
        "policy_generation": payload["policy_generation"],
        "expires_at": payload["expires_at"],
        "admission_issued": False,
    }


def verify_pg16_pg17_matrices(
    bundles: Mapping[int, bytes],
    *,
    pinned_public_key: bytes,
    expected_signer: str,
    expected_source_commit: str,
    expected_tested_commit: str,
    expected_challenges: Mapping[int, str],
    expected_harness_sha256: str,
    now: datetime,
) -> dict[str, Any]:
    """Require complete, distinct matrices for both supported PostgreSQL majors."""
    if set(bundles) != {16, 17} or set(expected_challenges) != {16, 17}:
        raise PositiveProofError("both PostgreSQL 16 and 17 matrices are required")
    if expected_challenges[16] == expected_challenges[17]:
        raise PositiveProofError("PostgreSQL challenges must be distinct")
    results = {
        major: verify_signed_matrix(
            bundles[major], pinned_public_key=pinned_public_key,
            expected_signer=expected_signer,
            expected_source_commit=expected_source_commit,
            expected_tested_commit=expected_tested_commit,
            expected_postgres_major=major,
            expected_challenge_sha256=expected_challenges[major],
            expected_harness_sha256=expected_harness_sha256, now=now,
        )
        for major in (16, 17)
    }
    if results[16]["database_cluster_sha256"] == results[17]["database_cluster_sha256"]:
        raise PositiveProofError("PostgreSQL cluster identities must be distinct")
    if results[16]["policy_generation"] != results[17]["policy_generation"]:
        raise PositiveProofError("policy generation mismatch across matrices")
    return {
        "protocol": PROTOCOL,
        "matrix_complete": True,
        "postgres_majors": [16, 17],
        "source_commit": expected_source_commit,
        "tested_commit": expected_tested_commit,
        "harness_sha256": expected_harness_sha256,
        "signer": expected_signer,
        "admission_issued": False,
    }
