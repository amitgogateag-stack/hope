"""Positive-proof evidence validation never creates HOPE admission authority."""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from hope.security.positive_proof_matrix import (
    DOMAIN,
    PROTOCOL,
    REQUEST_PROTOCOL,
    REQUIREMENTS,
    MAX_CASE_EVIDENCE_BYTES,
    PositiveProofError,
    build_proof_request,
    verify_matrices_from_request,
    verify_pg16_pg17_matrices,
    verify_proof_request,
    verify_signed_matrix,
)

NOW = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
SOURCE = "a" * 40
TESTED = "b" * 40
HARNESS = "c" * 64
SIGNER = "security-reviewer@example.invalid"
KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(1, 33)))
PUBLIC = KEY.public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw
)
REQUESTED_AT = datetime(2026, 12, 4, 7, 45, tzinfo=timezone.utc)
NOT_AFTER = datetime(2026, 12, 4, 8, 15, tzinfo=timezone.utc)


def request_bytes() -> bytes:
    return build_proof_request(
        pinned_public_key=PUBLIC, signer=SIGNER, source_commit=SOURCE,
        tested_commit=TESTED, harness_sha256=HARNESS, policy_generation=7,
        challenges={16: "1" * 64, 17: "2" * 64},
        requested_at=REQUESTED_AT, not_after=NOT_AFTER,
    )


def request_digest() -> str:
    return hashlib.sha256(request_bytes()).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def proof_payload(major: int = 16) -> dict[str, object]:
    challenge = ("1" if major == 16 else "2") * 64
    cases = []
    for index, requirement in enumerate(REQUIREMENTS):
        nonce = hashlib.sha256(
            bytes.fromhex(challenge) + b"\x00" + requirement.encode("ascii")
        ).hexdigest()
        cases.append({
            "requirement": requirement,
            "status": "PASS",
            "evidence_sha256": hashlib.sha256(f"{major}:{index}".encode()).hexdigest(),
            "case_nonce_sha256": nonce,
        })
    return {
        "protocol": PROTOCOL,
        "signer": SIGNER,
        "public_key_sha256": hashlib.sha256(PUBLIC).hexdigest(),
        "source_commit": SOURCE,
        "tested_commit": TESTED,
        "postgres_major": major,
        "challenge_sha256": challenge,
        "harness_sha256": HARNESS,
        "request_sha256": request_digest(),
        "observer_host_sha256": "d" * 64,
        "database_cluster_sha256": ("e" if major == 16 else "f") * 64,
        "policy_generation": 7,
        "observed_from": "2026-12-04T07:55:00.000000Z",
        "observed_until": "2026-12-04T07:59:00.000000Z",
        "issued_at": "2026-12-04T07:59:01.000000Z",
        "expires_at": "2026-12-04T08:09:01.000000Z",
        "cases": cases,
    }


def signed(payload: dict[str, object], key: Ed25519PrivateKey = KEY) -> bytes:
    signature = key.sign(DOMAIN + canonical(payload))
    return canonical({
        "payload": payload,
        "signature": base64.b64encode(signature).decode("ascii"),
    })


def evidence_for_major(major: int) -> dict[str, bytes]:
    return {
        hashlib.sha256(value).hexdigest(): value
        for index in range(len(REQUIREMENTS))
        for value in [f"{major}:{index}".encode()]
    }


def verify(raw: bytes, *, major: int = 16, now: datetime = NOW):
    return verify_signed_matrix(
        raw,
        pinned_public_key=PUBLIC,
        expected_signer=SIGNER,
        expected_source_commit=SOURCE,
        expected_tested_commit=TESTED,
        expected_postgres_major=major,
        expected_challenge_sha256=("1" if major == 16 else "2") * 64,
        expected_harness_sha256=HARNESS,
        expected_request_sha256=request_digest(),
        expected_policy_generation=7,
        case_evidence=evidence_for_major(major),
        now=now,
    )


def test_complete_signed_matrix_is_evidence_not_admission():
    result = verify(signed(proof_payload()))
    assert result["matrix_complete"] is True
    assert result["postgres_major"] == 16
    assert result["evidence_artifact_count"] == len(REQUIREMENTS)
    assert result["admission_issued"] is False


def test_requirement_inventory_matches_standalone_runner():
    path = Path(__file__).resolve().parents[2] / "security" / "requirements.json"
    assert tuple(json.loads(path.read_text())) == REQUIREMENTS


@pytest.mark.parametrize(("field", "value", "message"), [
    ("protocol", "wrong", "protocol"),
    ("signer", "other@example.invalid", "signer"),
    ("public_key_sha256", "0" * 64, "fingerprint"),
    ("source_commit", "0" * 40, "commit binding"),
    ("tested_commit", "0" * 40, "commit binding"),
    ("postgres_major", 17, "PostgreSQL major"),
    ("challenge_sha256", "0" * 64, "challenge binding"),
    ("harness_sha256", "0" * 64, "harness binding"),
    ("request_sha256", "0" * 64, "request binding"),
    ("observer_host_sha256", "INVALID", "observer host"),
    ("database_cluster_sha256", "INVALID", "database cluster"),
    ("policy_generation", True, "policy generation"),
    ("policy_generation", 6, "policy generation"),
    ("observed_from", "2026-12-04T07:59:30.000000Z", "interval"),
    ("observed_until", "2026-12-04T08:00:01.000000Z", "interval"),
    ("issued_at", "2026-12-04T07:58:00.000000Z", "interval"),
    ("expires_at", "2026-12-04T08:30:00.000000Z", "lifetime"),
])
def test_payload_binding_mutations_fail_closed(field, value, message):
    payload = proof_payload()
    payload[field] = value
    with pytest.raises(PositiveProofError, match=message):
        verify(signed(payload))


@pytest.mark.parametrize("mutation", [
    "missing", "extra", "reordered", "failed", "duplicate-evidence", "wrong-nonce",
])
def test_case_matrix_mutations_fail_closed(mutation):
    payload = proof_payload()
    cases = payload["cases"]
    assert isinstance(cases, list)
    if mutation == "missing":
        cases.pop()
    elif mutation == "extra":
        cases[0]["worker_claim"] = True
    elif mutation == "reordered":
        cases[0], cases[1] = cases[1], cases[0]
    elif mutation == "failed":
        cases[0]["status"] = "FAIL"
    elif mutation == "duplicate-evidence":
        cases[1]["evidence_sha256"] = cases[0]["evidence_sha256"]
    else:
        cases[0]["case_nonce_sha256"] = "0" * 64
    with pytest.raises(PositiveProofError):
        verify(signed(payload))


@pytest.mark.parametrize("fault", [
    "tampered", "wrong-key", "bad-base64", "noncanonical-base64", "duplicate-key",
    "unknown-envelope-field", "unknown-payload-field", "oversized", "float",
])
def test_wire_and_signature_faults_fail_closed(fault):
    payload = proof_payload()
    raw = signed(payload)
    if fault == "tampered":
        envelope = json.loads(raw)
        envelope["payload"]["policy_generation"] = 8
        raw = canonical(envelope)
    elif fault == "wrong-key":
        raw = signed(payload, Ed25519PrivateKey.generate())
    elif fault == "bad-base64":
        envelope = json.loads(raw); envelope["signature"] = "!"; raw = canonical(envelope)
    elif fault == "noncanonical-base64":
        envelope = json.loads(raw); envelope["signature"] += "="; raw = canonical(envelope)
    elif fault == "duplicate-key":
        raw = b'{"payload":{},"payload":{},"signature":""}'
    elif fault == "unknown-envelope-field":
        envelope = json.loads(raw); envelope["worker_claim"] = True; raw = canonical(envelope)
    elif fault == "unknown-payload-field":
        payload["worker_claim"] = True; raw = signed(payload)
    elif fault == "oversized":
        raw = raw + b" " * 1_048_576
    else:
        raw = raw.replace(b'"policy_generation":7', b'"policy_generation":7.0')
    with pytest.raises(PositiveProofError):
        verify(raw)


def test_naive_clock_and_expired_bundle_are_rejected():
    raw = signed(proof_payload())
    with pytest.raises(PositiveProofError, match="timezone-aware"):
        verify(raw, now=datetime(2026, 12, 4, 8, 0))
    with pytest.raises(PositiveProofError, match="stale"):
        verify(raw, now=datetime(2026, 12, 4, 8, 10, tzinfo=timezone.utc))


@pytest.mark.parametrize("fault", ["missing", "extra", "tampered", "nonbytes", "empty", "oversized"])
def test_case_evidence_artifacts_are_complete_bounded_and_digest_verified(fault):
    payload = proof_payload()
    artifacts = evidence_for_major(16)
    if fault == "missing":
        artifacts.pop(next(iter(artifacts)))
    elif fault == "extra":
        artifacts["0" * 64] = b"extra"
    elif fault == "tampered":
        artifacts[next(iter(artifacts))] = b"tampered"
    elif fault == "nonbytes":
        artifacts[next(iter(artifacts))] = bytearray(b"not bytes")  # type: ignore[assignment]
    elif fault == "empty":
        artifacts[next(iter(artifacts))] = b""
    else:
        oversized = b"x" * (MAX_CASE_EVIDENCE_BYTES + 1)
        old_digest = payload["cases"][0]["evidence_sha256"]
        artifacts.pop(old_digest)
        new_digest = hashlib.sha256(oversized).hexdigest()
        payload["cases"][0]["evidence_sha256"] = new_digest
        artifacts[new_digest] = oversized
    with pytest.raises(PositiveProofError, match="artifact"):
        verify_signed_matrix(
            signed(payload), pinned_public_key=PUBLIC, expected_signer=SIGNER,
            expected_source_commit=SOURCE, expected_tested_commit=TESTED,
            expected_postgres_major=16, expected_challenge_sha256="1" * 64,
            expected_harness_sha256=HARNESS,
            expected_request_sha256=request_digest(), expected_policy_generation=7,
            case_evidence=artifacts, now=NOW,
        )


def test_dual_matrix_requires_distinct_pg16_pg17_evidence():
    bundles = {16: signed(proof_payload(16)), 17: signed(proof_payload(17))}
    result = verify_pg16_pg17_matrices(
        bundles, pinned_public_key=PUBLIC, expected_signer=SIGNER,
        expected_source_commit=SOURCE, expected_tested_commit=TESTED,
        expected_challenges={16: "1" * 64, 17: "2" * 64},
        expected_harness_sha256=HARNESS,
        expected_request_sha256=request_digest(), expected_policy_generation=7,
        case_evidence_by_major={16: evidence_for_major(16), 17: evidence_for_major(17)},
        now=NOW,
    )
    assert result["postgres_majors"] == [16, 17]
    assert result["admission_issued"] is False


@pytest.mark.parametrize("fault", ["missing-major", "same-challenge", "same-cluster", "policy-drift"])
def test_dual_matrix_cross_binding_faults_fail_closed(fault):
    p16, p17 = proof_payload(16), proof_payload(17)
    bundles = {16: signed(p16), 17: signed(p17)}
    challenges = {16: "1" * 64, 17: "2" * 64}
    if fault == "missing-major":
        bundles.pop(17)
    elif fault == "same-challenge":
        challenges[17] = challenges[16]
    elif fault == "same-cluster":
        p17["database_cluster_sha256"] = p16["database_cluster_sha256"]
        bundles[17] = signed(p17)
    else:
        p17["policy_generation"] = 8
        bundles[17] = signed(p17)
    with pytest.raises(PositiveProofError):
        verify_pg16_pg17_matrices(
            bundles, pinned_public_key=PUBLIC, expected_signer=SIGNER,
            expected_source_commit=SOURCE, expected_tested_commit=TESTED,
            expected_challenges=challenges, expected_harness_sha256=HARNESS, now=NOW,
            expected_request_sha256=request_digest(), expected_policy_generation=7,
            case_evidence_by_major={16: evidence_for_major(16), 17: evidence_for_major(17)},
        )


def test_canonical_request_binds_operator_expectations_without_authority():
    raw = request_bytes()
    request = verify_proof_request(
        raw, expected_request_sha256=hashlib.sha256(raw).hexdigest(),
        pinned_public_key=PUBLIC, now=NOW,
    )
    assert request["protocol"] == REQUEST_PROTOCOL
    assert request["challenges"] == {16: "1" * 64, 17: "2" * 64}
    assert request["policy_generation"] == 7
    assert request["admission_authority"] is False


@pytest.mark.parametrize("fault", [
    "digest", "key", "expired", "noncanonical", "extra", "requirements",
    "authority", "same-challenge", "wrong-order", "missing-major",
])
def test_request_manifest_faults_fail_closed(fault):
    raw = request_bytes()
    expected = hashlib.sha256(raw).hexdigest()
    key, now = PUBLIC, NOW
    if fault == "digest":
        expected = "0" * 64
    elif fault == "key":
        key = Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    elif fault == "expired":
        now = datetime(2026, 12, 4, 8, 16, tzinfo=timezone.utc)
    else:
        value = json.loads(raw)
        if fault == "noncanonical":
            raw = json.dumps(value, indent=2).encode(); expected = hashlib.sha256(raw).hexdigest()
        elif fault == "extra":
            value["worker_claim"] = True
        elif fault == "requirements":
            value["requirements"][0] = "forged-pass"
        elif fault == "authority":
            value["admission_authority"] = True
        elif fault == "same-challenge":
            value["matrices"][1]["challenge_sha256"] = value["matrices"][0]["challenge_sha256"]
        elif fault == "wrong-order":
            value["matrices"].reverse()
        else:
            value["matrices"].pop()
        if fault != "noncanonical":
            raw = canonical(value); expected = hashlib.sha256(raw).hexdigest()
    with pytest.raises(PositiveProofError):
        verify_proof_request(raw, expected_request_sha256=expected,
                             pinned_public_key=key, now=now)


def test_request_builder_rejects_reused_challenge_and_overlong_window():
    common = dict(
        pinned_public_key=PUBLIC, signer=SIGNER, source_commit=SOURCE,
        tested_commit=TESTED, harness_sha256=HARNESS, policy_generation=7,
        requested_at=REQUESTED_AT,
    )
    with pytest.raises(PositiveProofError, match="distinct"):
        build_proof_request(**common, challenges={16: "1" * 64, 17: "1" * 64},
                            not_after=NOT_AFTER)
    with pytest.raises(PositiveProofError, match="interval"):
        build_proof_request(**common, challenges={16: "1" * 64, 17: "2" * 64},
                            not_after=datetime(2026, 12, 4, 9, 0, 1, tzinfo=timezone.utc))


def test_signed_matrices_are_bound_to_exact_request_digest():
    raw = request_bytes()
    result = verify_matrices_from_request(
        {16: signed(proof_payload(16)), 17: signed(proof_payload(17))}, raw,
        expected_request_sha256=hashlib.sha256(raw).hexdigest(),
        pinned_public_key=PUBLIC,
        case_evidence_by_major={16: evidence_for_major(16), 17: evidence_for_major(17)},
        now=NOW,
    )
    assert result["request_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["policy_generation"] == 7
    assert result["evidence_artifact_count"] == 2 * len(REQUIREMENTS)
    assert result["admission_issued"] is False
