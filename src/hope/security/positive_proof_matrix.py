"""Strict offline validation for independently signed positive-proof matrices.

This module validates evidence produced by a separately managed observer.  It does
not issue a database approval, authorize PAPER, or make worker-supplied evidence
trusted.  The caller must pin the public key, signer identity, challenges, commits,
and harness digest out of band.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping as MappingABC
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import islice
import json
import re
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PROTOCOL = "hope-independent-positive-proof-matrix-v1"
REQUEST_PROTOCOL = "hope-independent-positive-proof-request-v1"
CASE_EVIDENCE_PROTOCOL = "hope-independent-positive-case-evidence-v1"
EXECUTION_PLAN_PROTOCOL = "hope-independent-positive-execution-plan-v1"
DOMAIN = b"HOPE-INDEPENDENT-POSITIVE-PROOF-MATRIX-V1\x00"
MAX_BUNDLE_BYTES = 1_048_576
MAX_CASE_EVIDENCE_BYTES = 1_048_576
MAX_TOTAL_EVIDENCE_BYTES = 16_777_216
MAX_LIFETIME = timedelta(minutes=15)
MAX_REQUEST_LIFETIME = timedelta(hours=1)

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
    "request_sha256", "execution_plan_sha256", "observed_from", "observed_until",
    "issued_at", "expires_at", "cases",
}
_CASE_KEYS = {"requirement", "status", "evidence_sha256", "case_nonce_sha256"}
_CASE_EVIDENCE_KEYS = {
    "protocol", "requirement", "result", "postgres_major", "request_sha256",
    "execution_plan_sha256", "challenge_sha256", "case_nonce_sha256",
    "source_commit", "tested_commit", "harness_sha256", "observer_host_sha256",
    "database_cluster_sha256", "policy_generation", "observed_at",
    "transcript_sha256",
}
_REQUEST_KEYS = {
    "protocol", "signer", "public_key_sha256", "source_commit",
    "tested_commit", "harness_sha256", "policy_generation", "requested_at",
    "not_after", "observer_host_sha256", "matrices", "requirements",
    "admission_authority",
}
_REQUEST_MATRIX_KEYS = {
    "postgres_major", "challenge_sha256", "database_cluster_sha256",
}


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


def _require_public_key(value: object) -> bytes:
    if type(value) is not bytes or len(value) != 32:
        raise PositiveProofError("invalid pinned public key")
    return value


def _snapshot_major_mapping(
    value: Mapping[int, Any], *, error: str,
) -> dict[int, Any]:
    """Read each PG16/17 mapping value once before security validation."""
    if not isinstance(value, MappingABC):
        raise PositiveProofError(error)
    try:
        keys = tuple(islice(iter(value), 3))
        if len(keys) != 2 or set(keys) != {16, 17}:
            raise PositiveProofError(error)
        return {major: value[major] for major in (16, 17)}
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        raise PositiveProofError(error) from exc


def _snapshot_case_evidence(
    value: Mapping[int, Mapping[str, bytes]],
) -> dict[int, dict[str, bytes]]:
    majors = _snapshot_major_mapping(
        value, error="both PostgreSQL evidence artifact sets are required",
    )
    result: dict[int, dict[str, bytes]] = {}
    for major in (16, 17):
        result[major] = _snapshot_case_artifacts(majors[major])
    return result


def _snapshot_case_artifacts(value: Mapping[str, bytes]) -> dict[str, bytes]:
    """Bound and pin the exact 20 evidence values before reading their bytes."""
    if not isinstance(value, MappingABC):
        raise PositiveProofError("invalid case evidence artifact set")
    try:
        digests = tuple(islice(iter(value), len(REQUIREMENTS) + 1))
        if len(digests) != len(REQUIREMENTS) or len(digests) != len(set(digests)):
            raise PositiveProofError("invalid case evidence artifact set")
        return {digest: value[digest] for digest in digests}
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        raise PositiveProofError("invalid case evidence artifact set") from exc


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


def build_proof_request(
    *,
    pinned_public_key: bytes,
    signer: str,
    source_commit: str,
    tested_commit: str,
    harness_sha256: str,
    policy_generation: int,
    observer_host_sha256: str,
    database_cluster_sha256s: Mapping[int, str],
    challenges: Mapping[int, str],
    requested_at: datetime,
    not_after: datetime,
) -> bytes:
    """Build canonical bytes for an operator-controlled external proof request.

    Challenge creation and custody remain outside HOPE.  The returned bytes grant no
    authority; the operator must distribute and pin their SHA-256 out of band.
    """
    pinned_public_key = _require_public_key(pinned_public_key)
    if not isinstance(signer, str) or _IDENTITY.fullmatch(signer) is None:
        raise PositiveProofError("invalid signer identity")
    source = _require_hex(source_commit, _HEX40, "source commit")
    tested = _require_hex(tested_commit, _HEX40, "tested commit")
    harness = _require_hex(harness_sha256, _HEX64, "harness digest")
    if type(policy_generation) is not int or policy_generation < 1:
        raise PositiveProofError("invalid policy generation")
    observer_host = _require_hex(
        observer_host_sha256, _HEX64, "observer host identity"
    )
    database_cluster_sha256s = _snapshot_major_mapping(
        database_cluster_sha256s,
        error="both PostgreSQL cluster identities are required",
    )
    database_clusters = {
        major: _require_hex(
            database_cluster_sha256s[major], _HEX64,
            f"PostgreSQL {major} cluster identity",
        )
        for major in (16, 17)
    }
    if database_clusters[16] == database_clusters[17]:
        raise PositiveProofError("PostgreSQL cluster identities must be distinct")
    challenges = _snapshot_major_mapping(
        challenges,
        error="both PostgreSQL 16 and 17 challenges are required",
    )
    challenge16 = _require_hex(challenges[16], _HEX64, "PostgreSQL 16 challenge")
    challenge17 = _require_hex(challenges[17], _HEX64, "PostgreSQL 17 challenge")
    if challenge16 == challenge17:
        raise PositiveProofError("PostgreSQL challenges must be distinct")
    if any(value.tzinfo is None or value.utcoffset() is None
           for value in (requested_at, not_after)):
        raise PositiveProofError("request timestamps must be timezone-aware")
    requested_at = requested_at.astimezone(timezone.utc)
    not_after = not_after.astimezone(timezone.utc)
    if not requested_at < not_after or not_after - requested_at > MAX_REQUEST_LIFETIME:
        raise PositiveProofError("invalid proof request interval")
    timestamp = lambda value: value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return _canonical({
        "protocol": REQUEST_PROTOCOL,
        "signer": signer,
        "public_key_sha256": _sha256(pinned_public_key),
        "source_commit": source,
        "tested_commit": tested,
        "harness_sha256": harness,
        "policy_generation": policy_generation,
        "requested_at": timestamp(requested_at),
        "not_after": timestamp(not_after),
        "observer_host_sha256": observer_host,
        "matrices": [
            {"postgres_major": major,
             "challenge_sha256": challenge16 if major == 16 else challenge17,
             "database_cluster_sha256": database_clusters[major]}
            for major in (16, 17)
        ],
        "requirements": list(REQUIREMENTS),
        "admission_authority": False,
    })


def verify_proof_request(
    raw: bytes,
    *,
    expected_request_sha256: str,
    pinned_public_key: bytes,
    now: datetime,
) -> dict[str, Any]:
    """Validate canonical operator request bytes against an out-of-band digest."""
    if type(raw) is not bytes or not raw:
        raise PositiveProofError("invalid proof request bytes")
    if len(raw) > MAX_BUNDLE_BYTES:
        raise PositiveProofError("proof request too large")
    expected_digest = _require_hex(expected_request_sha256, _HEX64, "request digest")
    if _sha256(raw) != expected_digest:
        raise PositiveProofError("request digest mismatch")
    pinned_public_key = _require_public_key(pinned_public_key)
    if now.tzinfo is None or now.utcoffset() is None:
        raise PositiveProofError("now must be timezone-aware")
    try:
        request = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_reject_constant, parse_float=_reject_float,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PositiveProofError("invalid proof request JSON") from exc
    if not isinstance(request, dict) or set(request) != _REQUEST_KEYS:
        raise PositiveProofError("invalid proof request")
    if _canonical(request) != raw:
        raise PositiveProofError("non-canonical proof request")
    if request["protocol"] != REQUEST_PROTOCOL:
        raise PositiveProofError("wrong proof request protocol")
    if not isinstance(request["signer"], str) or _IDENTITY.fullmatch(request["signer"]) is None:
        raise PositiveProofError("invalid signer identity")
    if request["public_key_sha256"] != _sha256(pinned_public_key):
        raise PositiveProofError("public key fingerprint mismatch")
    _require_hex(request["source_commit"], _HEX40, "source commit")
    _require_hex(request["tested_commit"], _HEX40, "tested commit")
    _require_hex(request["harness_sha256"], _HEX64, "harness digest")
    if type(request["policy_generation"]) is not int or request["policy_generation"] < 1:
        raise PositiveProofError("invalid policy generation")
    requested_at = _timestamp(request["requested_at"], "request time")
    not_after = _timestamp(request["not_after"], "request deadline")
    now = now.astimezone(timezone.utc)
    if not requested_at <= now <= not_after or not_after - requested_at > MAX_REQUEST_LIFETIME:
        raise PositiveProofError("expired or invalid proof request interval")
    if request["requirements"] != list(REQUIREMENTS):
        raise PositiveProofError("proof request requirement mismatch")
    if request["admission_authority"] is not False:
        raise PositiveProofError("proof request cannot grant admission authority")
    observer_host = _require_hex(
        request["observer_host_sha256"], _HEX64, "observer host identity"
    )
    matrices = request["matrices"]
    if not isinstance(matrices, list) or len(matrices) != 2:
        raise PositiveProofError("invalid proof request matrices")
    challenges: dict[int, str] = {}
    database_clusters: dict[int, str] = {}
    for expected_major, item in zip((16, 17), matrices, strict=True):
        if not isinstance(item, dict) or set(item) != _REQUEST_MATRIX_KEYS:
            raise PositiveProofError("invalid proof request matrix")
        if item["postgres_major"] != expected_major:
            raise PositiveProofError("proof request PostgreSQL order mismatch")
        challenges[expected_major] = _require_hex(
            item["challenge_sha256"], _HEX64, "challenge"
        )
        database_clusters[expected_major] = _require_hex(
            item["database_cluster_sha256"], _HEX64, "database cluster identity"
        )
    if challenges[16] == challenges[17]:
        raise PositiveProofError("PostgreSQL challenges must be distinct")
    if database_clusters[16] == database_clusters[17]:
        raise PositiveProofError("PostgreSQL cluster identities must be distinct")
    return {**request, "request_sha256": expected_digest,
            "challenges": challenges, "observer_host_sha256": observer_host,
            "database_clusters": database_clusters, "admission_authority": False}


def build_execution_plan(
    request_raw: bytes,
    *,
    expected_request_sha256: str,
    pinned_public_key: bytes,
    now: datetime,
) -> bytes:
    """Derive the exact non-authorizing PG16/17 reviewer work inventory."""
    request = verify_proof_request(
        request_raw,
        expected_request_sha256=expected_request_sha256,
        pinned_public_key=pinned_public_key,
        now=now,
    )
    core = {
        "protocol": EXECUTION_PLAN_PROTOCOL,
        "request_sha256": request["request_sha256"],
        "public_key_sha256": request["public_key_sha256"],
        "signer": request["signer"],
        "source_commit": request["source_commit"],
        "tested_commit": request["tested_commit"],
        "harness_sha256": request["harness_sha256"],
        "policy_generation": request["policy_generation"],
        "not_after": request["not_after"],
        "observer_host_sha256": request["observer_host_sha256"],
        "matrices": [
            {
                "postgres_major": major,
                "challenge_sha256": request["challenges"][major],
                "database_cluster_sha256": request["database_clusters"][major],
                "cases": [
                    {
                        "ordinal": ordinal,
                        "requirement": requirement,
                        "case_nonce_sha256": _case_nonce(
                            request["challenges"][major], requirement,
                        ),
                    }
                    for ordinal, requirement in enumerate(REQUIREMENTS, start=1)
                ],
            }
            for major in (16, 17)
        ],
        "admission_authority": False,
    }
    return _canonical({
        **core,
        "execution_plan_sha256": _sha256(_canonical(core)),
    })


def verify_execution_plan(
    plan_raw: bytes,
    request_raw: bytes,
    *,
    expected_request_sha256: str,
    pinned_public_key: bytes,
    now: datetime,
) -> dict[str, Any]:
    """Verify an external work plan against the exact pinned request and key.

    The plan is an inventory only.  Successful validation does not execute a proof,
    attest an observation, verify a matrix signature, or grant admission authority.
    """
    if type(plan_raw) is not bytes or not plan_raw or len(plan_raw) > MAX_BUNDLE_BYTES:
        raise PositiveProofError("invalid execution plan size")
    expected = build_execution_plan(
        request_raw,
        expected_request_sha256=expected_request_sha256,
        pinned_public_key=pinned_public_key,
        now=now,
    )
    if plan_raw != expected:
        raise PositiveProofError("execution plan does not match pinned request")
    plan = json.loads(expected)
    return {
        "protocol": EXECUTION_PLAN_PROTOCOL,
        "plan_complete": True,
        "request_sha256": plan["request_sha256"],
        "execution_plan_sha256": plan["execution_plan_sha256"],
        "public_key_sha256": plan["public_key_sha256"],
        "source_commit": plan["source_commit"],
        "tested_commit": plan["tested_commit"],
        "harness_sha256": plan["harness_sha256"],
        "policy_generation": plan["policy_generation"],
        "observer_host_sha256": plan["observer_host_sha256"],
        "database_clusters": [
            {
                "postgres_major": item["postgres_major"],
                "database_cluster_sha256": item["database_cluster_sha256"],
            }
            for item in plan["matrices"]
        ],
        "postgres_majors": [16, 17],
        "requirement_count": 2 * len(REQUIREMENTS),
        "admission_authority": False,
        "admission_issued": False,
    }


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
    expected_request_sha256: str,
    expected_execution_plan_sha256: str,
    expected_observer_host_sha256: str,
    expected_database_cluster_sha256: str,
    expected_request_started_at: datetime,
    expected_request_not_after: datetime,
    expected_policy_generation: int,
    case_evidence: Mapping[str, bytes],
    now: datetime,
) -> dict[str, Any]:
    """Validate one PG16/17 proof matrix without granting admission authority."""
    if type(raw) is not bytes or not raw:
        raise PositiveProofError("invalid evidence bundle bytes")
    if len(raw) > MAX_BUNDLE_BYTES:
        raise PositiveProofError("evidence bundle too large")
    pinned_public_key = _require_public_key(pinned_public_key)
    if now.tzinfo is None or now.utcoffset() is None:
        raise PositiveProofError("now must be timezone-aware")
    now = now.astimezone(timezone.utc)
    if any(value.tzinfo is None or value.utcoffset() is None for value in (
        expected_request_started_at, expected_request_not_after,
    )):
        raise PositiveProofError("request bounds must be timezone-aware")
    request_started_at = expected_request_started_at.astimezone(timezone.utc)
    request_not_after = expected_request_not_after.astimezone(timezone.utc)
    if (
        not request_started_at < request_not_after
        or request_not_after - request_started_at > MAX_REQUEST_LIFETIME
    ):
        raise PositiveProofError("invalid proof request interval")
    try:
        envelope = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_reject_constant, parse_float=_reject_float,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PositiveProofError("invalid evidence JSON") from exc
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise PositiveProofError("invalid evidence envelope")
    if _canonical(envelope) != raw:
        raise PositiveProofError("non-canonical evidence envelope")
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
    request_digest = _require_hex(payload["request_sha256"], _HEX64, "request digest")
    plan_digest = _require_hex(
        payload["execution_plan_sha256"], _HEX64, "execution plan digest"
    )
    observer_host = _require_hex(
        payload["observer_host_sha256"], _HEX64, "observer host identity"
    )
    database_cluster = _require_hex(
        payload["database_cluster_sha256"], _HEX64, "database cluster identity"
    )
    if source != expected_source_commit or tested != expected_tested_commit:
        raise PositiveProofError("commit binding mismatch")
    if challenge != expected_challenge_sha256:
        raise PositiveProofError("challenge binding mismatch")
    if harness != expected_harness_sha256:
        raise PositiveProofError("harness binding mismatch")
    if request_digest != expected_request_sha256:
        raise PositiveProofError("request binding mismatch")
    if plan_digest != expected_execution_plan_sha256:
        raise PositiveProofError("execution plan binding mismatch")
    if observer_host != expected_observer_host_sha256:
        raise PositiveProofError("observer host binding mismatch")
    if database_cluster != expected_database_cluster_sha256:
        raise PositiveProofError("database cluster binding mismatch")
    if payload["postgres_major"] != expected_postgres_major or expected_postgres_major not in (16, 17):
        raise PositiveProofError("PostgreSQL major mismatch")
    if (type(payload["policy_generation"]) is not int
            or payload["policy_generation"] != expected_policy_generation
            or expected_policy_generation < 1):
        raise PositiveProofError("policy generation mismatch")

    observed_from = _timestamp(payload["observed_from"], "observation start")
    observed_until = _timestamp(payload["observed_until"], "observation end")
    issued_at = _timestamp(payload["issued_at"], "issuance time")
    expires_at = _timestamp(payload["expires_at"], "expiry time")
    if not observed_from < observed_until <= issued_at <= now <= expires_at:
        raise PositiveProofError("invalid or stale evidence interval")
    if expires_at - issued_at > MAX_LIFETIME:
        raise PositiveProofError("evidence lifetime too long")
    if observed_from < request_started_at or expires_at > request_not_after:
        raise PositiveProofError("evidence outside proof request interval")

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

    case_evidence = _snapshot_case_artifacts(case_evidence)
    if set(case_evidence) != evidence_digests:
        raise PositiveProofError("case evidence artifact set mismatch")
    total_evidence_bytes = 0
    transcript_digests: set[str] = set()
    cases_by_digest = {item["evidence_sha256"]: item for item in cases}
    for digest in evidence_digests:
        artifact = case_evidence[digest]
        if type(artifact) is not bytes or not artifact:
            raise PositiveProofError("invalid case evidence artifact")
        if len(artifact) > MAX_CASE_EVIDENCE_BYTES:
            raise PositiveProofError("case evidence artifact too large")
        total_evidence_bytes += len(artifact)
        if total_evidence_bytes > MAX_TOTAL_EVIDENCE_BYTES:
            raise PositiveProofError("case evidence bundle too large")
        if _sha256(artifact) != digest:
            raise PositiveProofError("case evidence artifact digest mismatch")
        try:
            case_artifact = json.loads(
                artifact.decode("utf-8"), object_pairs_hook=_unique_object,
                parse_constant=_reject_constant, parse_float=_reject_float,
            )
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise PositiveProofError("invalid case evidence JSON") from exc
        if (not isinstance(case_artifact, dict)
                or set(case_artifact) != _CASE_EVIDENCE_KEYS
                or _canonical(case_artifact) != artifact):
            raise PositiveProofError("invalid or non-canonical case evidence")
        signed_case = cases_by_digest[digest]
        if case_artifact["protocol"] != CASE_EVIDENCE_PROTOCOL:
            raise PositiveProofError("wrong case evidence protocol")
        if (case_artifact["requirement"] != signed_case["requirement"]
                or case_artifact["result"] != signed_case["status"]):
            raise PositiveProofError("case evidence outcome binding mismatch")
        if case_artifact["postgres_major"] != expected_postgres_major:
            raise PositiveProofError("case evidence PostgreSQL binding mismatch")
        expected_bindings = {
            "request_sha256": request_digest,
            "execution_plan_sha256": plan_digest,
            "challenge_sha256": challenge,
            "case_nonce_sha256": signed_case["case_nonce_sha256"],
            "source_commit": source,
            "tested_commit": tested,
            "harness_sha256": harness,
            "observer_host_sha256": observer_host,
            "database_cluster_sha256": database_cluster,
            "policy_generation": expected_policy_generation,
        }
        if any(case_artifact[field] != value for field, value in expected_bindings.items()):
            raise PositiveProofError("case evidence identity binding mismatch")
        observed_at = _timestamp(case_artifact["observed_at"], "case observation time")
        if not observed_from <= observed_at <= observed_until:
            raise PositiveProofError("case evidence observation outside signed interval")
        transcript_digest = _require_hex(
            case_artifact["transcript_sha256"], _HEX64, "case transcript digest"
        )
        if transcript_digest in transcript_digests:
            raise PositiveProofError("reused case transcript digest")
        transcript_digests.add(transcript_digest)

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
        "request_sha256": request_digest,
        "execution_plan_sha256": plan_digest,
        "observer_host_sha256": observer_host,
        "database_cluster_sha256": database_cluster,
        "policy_generation": payload["policy_generation"],
        "expires_at": payload["expires_at"],
        "evidence_artifact_count": len(evidence_digests),
        "evidence_total_bytes": total_evidence_bytes,
        "transcript_sha256s": sorted(transcript_digests),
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
    expected_request_sha256: str,
    expected_execution_plan_sha256: str,
    expected_observer_host_sha256: str,
    expected_database_clusters: Mapping[int, str],
    expected_request_started_at: datetime,
    expected_request_not_after: datetime,
    expected_policy_generation: int,
    case_evidence_by_major: Mapping[int, Mapping[str, bytes]],
    now: datetime,
) -> dict[str, Any]:
    """Require complete, distinct matrices for both supported PostgreSQL majors."""
    bundles = _snapshot_major_mapping(
        bundles, error="both PostgreSQL 16 and 17 matrices are required",
    )
    expected_challenges = _snapshot_major_mapping(
        expected_challenges,
        error="both PostgreSQL 16 and 17 matrices are required",
    )
    case_evidence_by_major = _snapshot_case_evidence(case_evidence_by_major)
    expected_database_clusters = _snapshot_major_mapping(
        expected_database_clusters,
        error="both PostgreSQL cluster identities are required",
    )
    if expected_challenges[16] == expected_challenges[17]:
        raise PositiveProofError("PostgreSQL challenges must be distinct")
    if expected_database_clusters[16] == expected_database_clusters[17]:
        raise PositiveProofError("PostgreSQL cluster identities must be distinct")
    results = {
        major: verify_signed_matrix(
            bundles[major], pinned_public_key=pinned_public_key,
            expected_signer=expected_signer,
            expected_source_commit=expected_source_commit,
            expected_tested_commit=expected_tested_commit,
            expected_postgres_major=major,
            expected_challenge_sha256=expected_challenges[major],
            expected_harness_sha256=expected_harness_sha256,
            expected_request_sha256=expected_request_sha256,
            expected_execution_plan_sha256=expected_execution_plan_sha256,
            expected_observer_host_sha256=expected_observer_host_sha256,
            expected_database_cluster_sha256=expected_database_clusters[major],
            expected_request_started_at=expected_request_started_at,
            expected_request_not_after=expected_request_not_after,
            expected_policy_generation=expected_policy_generation, now=now,
            case_evidence=case_evidence_by_major[major],
        )
        for major in (16, 17)
    }
    if results[16]["database_cluster_sha256"] == results[17]["database_cluster_sha256"]:
        raise PositiveProofError("PostgreSQL cluster identities must be distinct")
    if results[16]["policy_generation"] != results[17]["policy_generation"]:
        raise PositiveProofError("policy generation mismatch across matrices")
    if set(results[16]["transcript_sha256s"]) & set(results[17]["transcript_sha256s"]):
        raise PositiveProofError("PostgreSQL matrices reused case transcripts")
    return {
        "protocol": PROTOCOL,
        "matrix_complete": True,
        "postgres_majors": [16, 17],
        "source_commit": expected_source_commit,
        "tested_commit": expected_tested_commit,
        "harness_sha256": expected_harness_sha256,
        "request_sha256": expected_request_sha256,
        "execution_plan_sha256": expected_execution_plan_sha256,
        "observer_host_sha256": expected_observer_host_sha256,
        "database_clusters": dict(expected_database_clusters),
        "policy_generation": expected_policy_generation,
        "evidence_artifact_count": sum(
            result["evidence_artifact_count"] for result in results.values()
        ),
        "transcript_count": sum(
            len(result["transcript_sha256s"]) for result in results.values()
        ),
        "signer": expected_signer,
        "admission_issued": False,
    }


def verify_matrices_from_request(
    bundles: Mapping[int, bytes],
    request_raw: bytes,
    *,
    expected_request_sha256: str,
    pinned_public_key: bytes,
    case_evidence_by_major: Mapping[int, Mapping[str, bytes]],
    now: datetime,
) -> dict[str, Any]:
    """Validate a pinned request and its two signed responses as one handoff."""
    bundles = _snapshot_major_mapping(
        bundles, error="both PostgreSQL 16 and 17 matrices are required",
    )
    case_evidence_by_major = _snapshot_case_evidence(case_evidence_by_major)
    request = verify_proof_request(
        request_raw, expected_request_sha256=expected_request_sha256,
        pinned_public_key=pinned_public_key, now=now,
    )
    execution_plan = json.loads(build_execution_plan(
        request_raw,
        expected_request_sha256=expected_request_sha256,
        pinned_public_key=pinned_public_key,
        now=now,
    ))
    execution_plan_digest = execution_plan["execution_plan_sha256"]
    result = verify_pg16_pg17_matrices(
        bundles, pinned_public_key=pinned_public_key,
        expected_signer=request["signer"],
        expected_source_commit=request["source_commit"],
        expected_tested_commit=request["tested_commit"],
        expected_challenges=request["challenges"],
        expected_harness_sha256=request["harness_sha256"],
        expected_request_sha256=request["request_sha256"],
        expected_execution_plan_sha256=execution_plan_digest,
        expected_observer_host_sha256=request["observer_host_sha256"],
        expected_database_clusters=request["database_clusters"],
        expected_request_started_at=_timestamp(request["requested_at"], "request time"),
        expected_request_not_after=_timestamp(request["not_after"], "request deadline"),
        expected_policy_generation=request["policy_generation"],
        case_evidence_by_major=case_evidence_by_major, now=now,
    )
    input_manifest = {
        "protocol": "hope-independent-positive-verification-input-v1",
        "request_sha256": request["request_sha256"],
        "execution_plan_sha256": execution_plan_digest,
        "public_key_sha256": _sha256(pinned_public_key),
        "matrices": [
            {
                "postgres_major": major,
                "matrix_sha256": _sha256(bundles[major]),
                "evidence_sha256s": sorted(case_evidence_by_major[major]),
            }
            for major in (16, 17)
        ],
    }
    result["verification_input_sha256"] = _sha256(_canonical(input_manifest))
    return result
