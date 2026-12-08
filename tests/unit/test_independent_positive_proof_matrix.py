"""Positive-proof evidence validation never creates HOPE admission authority."""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from hope.security.positive_proof_matrix import (
    DOMAIN,
    CASE_EVIDENCE_PROTOCOL,
    EXECUTION_PLAN_PROTOCOL,
    PROTOCOL,
    REQUEST_PROTOCOL,
    REQUIREMENTS,
    MAX_CASE_EVIDENCE_BYTES,
    PositiveProofError,
    build_execution_plan,
    build_proof_request,
    verify_matrices_from_request,
    verify_execution_plan,
    verify_pg16_pg17_matrices,
    verify_proof_request,
    verify_signed_matrix,
)

NOW = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
SOURCE = "a" * 40
TESTED = "b" * 40
HARNESS = "c" * 64
SIGNER = "security-reviewer@example.invalid"
OBSERVER_HOST = "d" * 64
DATABASE_CLUSTERS = {16: "e" * 64, 17: "f" * 64}
KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(1, 33)))
PUBLIC = KEY.public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw
)
REQUESTED_AT = datetime(2026, 12, 4, 7, 45, tzinfo=timezone.utc)
NOT_AFTER = datetime(2026, 12, 4, 8, 15, tzinfo=timezone.utc)


class CountingMajorMapping(dict[int, str]):
    def __init__(self, entries: dict[int, str]) -> None:
        super().__init__(entries)
        self.key_reads = 0
        self.value_reads = 0

    def __iter__(self):
        for major in super().__iter__():
            self.key_reads += 1
            yield major

    def __getitem__(self, major: int) -> str:
        self.value_reads += 1
        return super().__getitem__(major)


def request_bytes() -> bytes:
    return build_proof_request(
        pinned_public_key=PUBLIC, signer=SIGNER, source_commit=SOURCE,
        tested_commit=TESTED, harness_sha256=HARNESS, policy_generation=7,
        observer_host_sha256=OBSERVER_HOST,
        database_cluster_sha256s=DATABASE_CLUSTERS,
        challenges={16: "1" * 64, 17: "2" * 64},
        requested_at=REQUESTED_AT, not_after=NOT_AFTER,
    )


def request_digest() -> str:
    return hashlib.sha256(request_bytes()).hexdigest()


def execution_plan_digest() -> str:
    plan = json.loads(build_execution_plan(
        request_bytes(), expected_request_sha256=request_digest(),
        pinned_public_key=PUBLIC, now=NOW,
    ))
    return plan["execution_plan_sha256"]


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def proof_payload(major: int = 16) -> dict[str, object]:
    challenge = ("1" if major == 16 else "2") * 64
    cases = []
    for index, requirement in enumerate(REQUIREMENTS):
        nonce = hashlib.sha256(
            bytes.fromhex(challenge) + b"\x00" + requirement.encode("ascii")
        ).hexdigest()
        artifact = case_artifact(major, index, requirement, nonce)
        cases.append({
            "requirement": requirement,
            "status": "PASS",
            "evidence_sha256": hashlib.sha256(artifact).hexdigest(),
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
        "execution_plan_sha256": execution_plan_digest(),
        "observer_host_sha256": OBSERVER_HOST,
        "database_cluster_sha256": DATABASE_CLUSTERS[major],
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


def case_artifact(major: int, index: int, requirement: str, nonce: str,
                  **overrides: object) -> bytes:
    value: dict[str, object] = {
        "protocol": CASE_EVIDENCE_PROTOCOL,
        "requirement": requirement,
        "result": "PASS",
        "postgres_major": major,
        "request_sha256": request_digest(),
        "execution_plan_sha256": execution_plan_digest(),
        "challenge_sha256": ("1" if major == 16 else "2") * 64,
        "case_nonce_sha256": nonce,
        "source_commit": SOURCE,
        "tested_commit": TESTED,
        "harness_sha256": HARNESS,
        "observer_host_sha256": OBSERVER_HOST,
        "database_cluster_sha256": DATABASE_CLUSTERS[major],
        "policy_generation": 7,
        "observed_at": "2026-12-04T07:58:00.000000Z",
        "transcript_sha256": hashlib.sha256(
            f"transcript:{major}:{index}".encode()
        ).hexdigest(),
    }
    value.update(overrides)
    return canonical(value)


def evidence_for_major(major: int) -> dict[str, bytes]:
    challenge = ("1" if major == 16 else "2") * 64
    result = {}
    for index, requirement in enumerate(REQUIREMENTS):
        nonce = hashlib.sha256(
            bytes.fromhex(challenge) + b"\x00" + requirement.encode("ascii")
        ).hexdigest()
        value = case_artifact(major, index, requirement, nonce)
        result[hashlib.sha256(value).hexdigest()] = value
    return result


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
        expected_execution_plan_sha256=execution_plan_digest(),
        expected_observer_host_sha256=OBSERVER_HOST,
        expected_database_cluster_sha256=DATABASE_CLUSTERS[major],
        expected_request_started_at=REQUESTED_AT,
        expected_request_not_after=NOT_AFTER,
        expected_policy_generation=7,
        case_evidence=evidence_for_major(major),
        now=now,
    )


def test_complete_signed_matrix_is_evidence_not_admission():
    result = verify(signed(proof_payload()))
    assert result["matrix_complete"] is True
    assert result["postgres_major"] == 16
    assert result["evidence_artifact_count"] == len(REQUIREMENTS)
    assert result["execution_plan_sha256"] == execution_plan_digest()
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
    ("execution_plan_sha256", "0" * 64, "execution plan binding"),
    ("observer_host_sha256", "0" * 64, "observer host binding"),
    ("database_cluster_sha256", "0" * 64, "database cluster binding"),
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


def test_matrix_observation_and_expiry_must_stay_inside_request_interval():
    before_request = proof_payload()
    before_request["observed_from"] = "2026-12-04T07:44:59.999999Z"
    with pytest.raises(PositiveProofError, match="outside proof request interval"):
        verify(signed(before_request))

    after_deadline = proof_payload()
    after_deadline["issued_at"] = "2026-12-04T08:00:00.000002Z"
    after_deadline["expires_at"] = "2026-12-04T08:15:00.000001Z"
    with pytest.raises(PositiveProofError, match="outside proof request interval"):
        verify(
            signed(after_deadline),
            now=datetime(2026, 12, 4, 8, 0, 1, tzinfo=timezone.utc),
        )


def test_direct_matrix_verifier_rejects_overlong_request_interval():
    with pytest.raises(PositiveProofError, match="invalid proof request interval"):
        verify_signed_matrix(
            signed(proof_payload()),
            pinned_public_key=PUBLIC,
            expected_signer=SIGNER,
            expected_source_commit=SOURCE,
            expected_tested_commit=TESTED,
            expected_postgres_major=16,
            expected_challenge_sha256="1" * 64,
            expected_harness_sha256=HARNESS,
            expected_request_sha256=request_digest(),
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_cluster_sha256=DATABASE_CLUSTERS[16],
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=REQUESTED_AT + timedelta(hours=1, microseconds=1),
            expected_policy_generation=7,
            case_evidence=evidence_for_major(16),
            now=NOW,
        )


def test_signed_matrix_requires_execution_plan_binding_field():
    payload = proof_payload()
    payload.pop("execution_plan_sha256")
    with pytest.raises(PositiveProofError, match="payload"):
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
    "noncanonical-json", "unknown-envelope-field", "unknown-payload-field",
    "oversized", "float",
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
    elif fault == "noncanonical-json":
        raw = json.dumps(json.loads(raw), indent=2).encode("ascii")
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


@pytest.mark.parametrize("raw", [b"", bytearray(b"{}"), memoryview(b"{}")])
def test_matrix_requires_nonempty_exact_bytes(raw):
    with pytest.raises(PositiveProofError, match="evidence bundle bytes"):
        verify(raw)  # type: ignore[arg-type]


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
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_cluster_sha256=DATABASE_CLUSTERS[16],
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=NOT_AFTER,
            case_evidence=artifacts, now=NOW,
        )


def test_oversized_evidence_mapping_is_rejected_before_values_are_read():
    class OversizedEvidence(dict[str, bytes]):
        def __init__(self) -> None:
            super().__init__(evidence_for_major(16))
            for index in range(1000):
                self[f"{index:064x}"] = b"extra"
            self.key_reads = 0
            self.value_reads = 0

        def __iter__(self):
            for digest in super().__iter__():
                self.key_reads += 1
                yield digest

        def __getitem__(self, digest: str) -> bytes:
            self.value_reads += 1
            return super().__getitem__(digest)

    artifacts = OversizedEvidence()
    with pytest.raises(PositiveProofError, match="invalid case evidence artifact set"):
        verify_signed_matrix(
            signed(proof_payload()), pinned_public_key=PUBLIC,
            expected_signer=SIGNER, expected_source_commit=SOURCE,
            expected_tested_commit=TESTED, expected_postgres_major=16,
            expected_challenge_sha256="1" * 64,
            expected_harness_sha256=HARNESS,
            expected_request_sha256=request_digest(), expected_policy_generation=7,
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_cluster_sha256=DATABASE_CLUSTERS[16],
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=NOT_AFTER,
            case_evidence=artifacts, now=NOW,
        )
    assert artifacts.key_reads == len(REQUIREMENTS) + 1
    assert artifacts.value_reads == 0


def test_oversized_major_mapping_uses_three_key_lookahead_only():
    class OversizedMajors(dict[int, bytes]):
        def __init__(self) -> None:
            super().__init__({major: b"untrusted" for major in range(1000)})
            self.key_reads = 0
            self.value_reads = 0

        def __iter__(self):
            for major in super().__iter__():
                self.key_reads += 1
                yield major

        def __getitem__(self, major: int) -> bytes:
            self.value_reads += 1
            return super().__getitem__(major)

    bundles = OversizedMajors()
    with pytest.raises(
        PositiveProofError, match="both PostgreSQL 16 and 17 matrices are required",
    ):
        verify_matrices_from_request(
            bundles,
            request_bytes(),
            expected_request_sha256=request_digest(),
            pinned_public_key=PUBLIC,
            case_evidence_by_major={
                16: evidence_for_major(16), 17: evidence_for_major(17),
            },
            now=NOW,
        )
    assert bundles.key_reads == 3
    assert bundles.value_reads == 0


@pytest.mark.parametrize(("field", "value", "message"), [
    ("protocol", "wrong", "protocol"),
    ("requirement", "wrong", "outcome"),
    ("result", "FAIL", "outcome"),
    ("postgres_major", 17, "PostgreSQL"),
    ("request_sha256", "0" * 64, "identity"),
    ("execution_plan_sha256", "0" * 64, "identity"),
    ("challenge_sha256", "0" * 64, "identity"),
    ("case_nonce_sha256", "0" * 64, "identity"),
    ("source_commit", "0" * 40, "identity"),
    ("tested_commit", "0" * 40, "identity"),
    ("harness_sha256", "0" * 64, "identity"),
    ("observer_host_sha256", "0" * 64, "identity"),
    ("database_cluster_sha256", "0" * 64, "identity"),
    ("policy_generation", 6, "identity"),
    ("observed_at", "2026-12-04T07:54:59.000000Z", "outside"),
    ("transcript_sha256", "invalid", "transcript"),
])
def test_case_artifact_fields_are_bound_to_signed_matrix(field, value, message):
    payload = proof_payload()
    cases = payload["cases"]
    assert isinstance(cases, list)
    first = cases[0]
    old_digest = first["evidence_sha256"]
    artifacts = evidence_for_major(16)
    original = json.loads(artifacts.pop(old_digest))
    original[field] = value
    changed = canonical(original)
    new_digest = hashlib.sha256(changed).hexdigest()
    first["evidence_sha256"] = new_digest
    artifacts[new_digest] = changed
    with pytest.raises(PositiveProofError, match=message):
        verify_signed_matrix(
            signed(payload), pinned_public_key=PUBLIC, expected_signer=SIGNER,
            expected_source_commit=SOURCE, expected_tested_commit=TESTED,
            expected_postgres_major=16, expected_challenge_sha256="1" * 64,
            expected_harness_sha256=HARNESS,
            expected_request_sha256=request_digest(), expected_policy_generation=7,
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_cluster_sha256=DATABASE_CLUSTERS[16],
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=NOT_AFTER,
            case_evidence=artifacts, now=NOW,
        )


def test_case_artifact_rejects_noncanonical_json_and_reused_transcript():
    payload = proof_payload()
    cases = payload["cases"]
    assert isinstance(cases, list)
    for mutation in ("noncanonical", "reused-transcript"):
        changed_payload = deepcopy(payload)
        changed_cases = changed_payload["cases"]
        assert isinstance(changed_cases, list)
        artifacts = evidence_for_major(16)
        target = changed_cases[1]
        old_digest = target["evidence_sha256"]
        value = json.loads(artifacts.pop(old_digest))
        if mutation == "noncanonical":
            changed = json.dumps(value, indent=2).encode()
        else:
            first_value = json.loads(artifacts[changed_cases[0]["evidence_sha256"]])
            value["transcript_sha256"] = first_value["transcript_sha256"]
            changed = canonical(value)
        new_digest = hashlib.sha256(changed).hexdigest()
        target["evidence_sha256"] = new_digest
        artifacts[new_digest] = changed
        with pytest.raises(PositiveProofError):
            verify_signed_matrix(
                signed(changed_payload), pinned_public_key=PUBLIC,
                expected_signer=SIGNER, expected_source_commit=SOURCE,
                expected_tested_commit=TESTED, expected_postgres_major=16,
                expected_challenge_sha256="1" * 64,
                expected_harness_sha256=HARNESS,
                expected_request_sha256=request_digest(), expected_policy_generation=7,
                expected_execution_plan_sha256=execution_plan_digest(),
                expected_observer_host_sha256=OBSERVER_HOST,
                expected_database_cluster_sha256=DATABASE_CLUSTERS[16],
                expected_request_started_at=REQUESTED_AT,
                expected_request_not_after=NOT_AFTER,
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
        expected_execution_plan_sha256=execution_plan_digest(),
        expected_observer_host_sha256=OBSERVER_HOST,
        expected_database_clusters=DATABASE_CLUSTERS,
        expected_request_started_at=REQUESTED_AT,
        expected_request_not_after=NOT_AFTER,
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
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_clusters=DATABASE_CLUSTERS,
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=NOT_AFTER,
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
    assert request["observer_host_sha256"] == OBSERVER_HOST
    assert request["database_clusters"] == DATABASE_CLUSTERS
    assert request["policy_generation"] == 7
    assert request["admission_authority"] is False


@pytest.mark.parametrize("raw", [b"", bytearray(b"{}"), memoryview(b"{}")])
def test_request_requires_nonempty_exact_bytes(raw):
    with pytest.raises(PositiveProofError, match="proof request bytes"):
        verify_proof_request(
            raw,  # type: ignore[arg-type]
            expected_request_sha256="0" * 64,
            pinned_public_key=PUBLIC,
            now=NOW,
        )


@pytest.mark.parametrize("key", [bytearray(PUBLIC), memoryview(PUBLIC)])
def test_pinned_public_key_requires_exact_immutable_bytes(key):
    with pytest.raises(PositiveProofError, match="invalid pinned public key"):
        build_proof_request(
            pinned_public_key=key,  # type: ignore[arg-type]
            signer=SIGNER,
            source_commit=SOURCE,
            tested_commit=TESTED,
            harness_sha256=HARNESS,
            policy_generation=7,
            observer_host_sha256=OBSERVER_HOST,
            database_cluster_sha256s=DATABASE_CLUSTERS,
            challenges={16: "1" * 64, 17: "2" * 64},
            requested_at=REQUESTED_AT,
            not_after=NOT_AFTER,
        )
    raw = request_bytes()
    with pytest.raises(PositiveProofError, match="invalid pinned public key"):
        verify_proof_request(
            raw,
            expected_request_sha256=hashlib.sha256(raw).hexdigest(),
            pinned_public_key=key,  # type: ignore[arg-type]
            now=NOW,
        )
    with pytest.raises(PositiveProofError, match="invalid pinned public key"):
        verify_signed_matrix(
            signed(proof_payload()),
            pinned_public_key=key,  # type: ignore[arg-type]
            expected_signer=SIGNER,
            expected_source_commit=SOURCE,
            expected_tested_commit=TESTED,
            expected_postgres_major=16,
            expected_challenge_sha256="1" * 64,
            expected_harness_sha256=HARNESS,
            expected_request_sha256=request_digest(),
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_cluster_sha256=DATABASE_CLUSTERS[16],
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=NOT_AFTER,
            expected_policy_generation=7,
            case_evidence=evidence_for_major(16),
            now=NOW,
        )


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
        observer_host_sha256=OBSERVER_HOST,
        database_cluster_sha256s=DATABASE_CLUSTERS,
        requested_at=REQUESTED_AT,
    )
    with pytest.raises(PositiveProofError, match="distinct"):
        build_proof_request(**common, challenges={16: "1" * 64, 17: "1" * 64},
                            not_after=NOT_AFTER)
    with pytest.raises(PositiveProofError, match="interval"):
        build_proof_request(**common, challenges={16: "1" * 64, 17: "2" * 64},
                            not_after=datetime(2026, 12, 4, 9, 0, 1, tzinfo=timezone.utc))
    with pytest.raises(PositiveProofError, match="cluster identities must be distinct"):
        build_proof_request(
            **{**common, "database_cluster_sha256s": {16: "e" * 64, 17: "e" * 64}},
            challenges={16: "1" * 64, 17: "2" * 64}, not_after=NOT_AFTER,
        )


@pytest.mark.parametrize(("field", "values", "message"), [
    (
        "database_cluster_sha256s",
        {major: "e" * 64 for major in range(1000)},
        "both PostgreSQL cluster identities are required",
    ),
    (
        "challenges",
        {major: "1" * 64 for major in range(1000)},
        "both PostgreSQL 16 and 17 challenges are required",
    ),
])
def test_request_builder_bounds_oversized_major_mappings(field, values, message):
    untrusted = CountingMajorMapping(values)
    inputs = {
        "pinned_public_key": PUBLIC,
        "signer": SIGNER,
        "source_commit": SOURCE,
        "tested_commit": TESTED,
        "harness_sha256": HARNESS,
        "policy_generation": 7,
        "observer_host_sha256": OBSERVER_HOST,
        "database_cluster_sha256s": DATABASE_CLUSTERS,
        "challenges": {16: "1" * 64, 17: "2" * 64},
        "requested_at": REQUESTED_AT,
        "not_after": NOT_AFTER,
    }
    inputs[field] = untrusted
    with pytest.raises(PositiveProofError, match=message):
        build_proof_request(**inputs)
    assert untrusted.key_reads == 3
    assert untrusted.value_reads == 0


@pytest.mark.parametrize(("field", "values"), [
    ("database_cluster_sha256s", DATABASE_CLUSTERS),
    ("challenges", {16: "1" * 64, 17: "2" * 64}),
])
def test_request_builder_snapshots_each_major_mapping_value_once(field, values):
    untrusted = CountingMajorMapping(values)
    inputs = {
        "pinned_public_key": PUBLIC,
        "signer": SIGNER,
        "source_commit": SOURCE,
        "tested_commit": TESTED,
        "harness_sha256": HARNESS,
        "policy_generation": 7,
        "observer_host_sha256": OBSERVER_HOST,
        "database_cluster_sha256s": DATABASE_CLUSTERS,
        "challenges": {16: "1" * 64, 17: "2" * 64},
        "requested_at": REQUESTED_AT,
        "not_after": NOT_AFTER,
    }
    inputs[field] = untrusted
    build_proof_request(**inputs)
    assert untrusted.key_reads == 2
    assert untrusted.value_reads == 2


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
    assert result["transcript_count"] == 2 * len(REQUIREMENTS)
    assert len(result["verification_input_sha256"]) == 64
    assert result["verification_input_sha256"] == verify_matrices_from_request(
        {16: signed(proof_payload(16)), 17: signed(proof_payload(17))}, raw,
        expected_request_sha256=hashlib.sha256(raw).hexdigest(),
        pinned_public_key=PUBLIC,
        case_evidence_by_major={16: evidence_for_major(16), 17: evidence_for_major(17)},
        now=NOW,
    )["verification_input_sha256"]
    assert result["admission_issued"] is False


def test_verification_manifest_snapshots_each_matrix_input_once():
    bundles = {
        16: signed(proof_payload(16)),
        17: signed(proof_payload(17)),
    }

    class ChangingBundles(dict[int, bytes]):
        def __init__(self) -> None:
            super().__init__(bundles)
            self.reads = {16: 0, 17: 0}

        def __getitem__(self, major: int) -> bytes:
            self.reads[major] += 1
            if self.reads[major] > 1:
                return b"unverified replacement"
            return super().__getitem__(major)

    changing = ChangingBundles()
    evidence = {16: evidence_for_major(16), 17: evidence_for_major(17)}
    result = verify_matrices_from_request(
        changing,
        request_bytes(),
        expected_request_sha256=request_digest(),
        pinned_public_key=PUBLIC,
        case_evidence_by_major=evidence,
        now=NOW,
    )
    expected_manifest = {
        "protocol": "hope-independent-positive-verification-input-v1",
        "request_sha256": request_digest(),
        "execution_plan_sha256": execution_plan_digest(),
        "public_key_sha256": hashlib.sha256(PUBLIC).hexdigest(),
        "matrices": [
            {
                "postgres_major": major,
                "matrix_sha256": hashlib.sha256(bundles[major]).hexdigest(),
                "evidence_sha256s": sorted(evidence[major]),
            }
            for major in (16, 17)
        ],
    }
    assert changing.reads == {16: 1, 17: 1}
    assert result["verification_input_sha256"] == hashlib.sha256(
        canonical(expected_manifest)
    ).hexdigest()


def test_execution_plan_is_exact_deterministic_non_authorizing_inventory():
    raw = request_bytes()
    plan_raw = build_execution_plan(
        raw, expected_request_sha256=hashlib.sha256(raw).hexdigest(),
        pinned_public_key=PUBLIC, now=NOW,
    )
    plan = json.loads(plan_raw)
    assert canonical(plan) == plan_raw
    assert plan["protocol"] == EXECUTION_PLAN_PROTOCOL
    assert plan["request_sha256"] == hashlib.sha256(raw).hexdigest()
    assert plan["admission_authority"] is False
    assert plan["observer_host_sha256"] == OBSERVER_HOST
    assert [item["postgres_major"] for item in plan["matrices"]] == [16, 17]
    for major, matrix in zip((16, 17), plan["matrices"], strict=True):
        assert len(matrix["cases"]) == len(REQUIREMENTS)
        assert [case["ordinal"] for case in matrix["cases"]] == list(range(1, 21))
        assert [case["requirement"] for case in matrix["cases"]] == list(REQUIREMENTS)
        assert len({case["case_nonce_sha256"] for case in matrix["cases"]}) == 20
        assert matrix["challenge_sha256"] == ("1" if major == 16 else "2") * 64
        assert matrix["database_cluster_sha256"] == DATABASE_CLUSTERS[major]
    digest = plan.pop("execution_plan_sha256")
    assert digest == hashlib.sha256(canonical(plan)).hexdigest()
    assert plan_raw == build_execution_plan(
        raw, expected_request_sha256=hashlib.sha256(raw).hexdigest(),
        pinned_public_key=PUBLIC, now=NOW,
    )


def test_execution_plan_verifier_recomputes_exact_non_authorizing_inventory():
    raw = request_bytes()
    plan_raw = build_execution_plan(
        raw, expected_request_sha256=request_digest(),
        pinned_public_key=PUBLIC, now=NOW,
    )
    result = verify_execution_plan(
        plan_raw, raw, expected_request_sha256=request_digest(),
        pinned_public_key=PUBLIC, now=NOW,
    )
    assert result == {
        "protocol": EXECUTION_PLAN_PROTOCOL,
        "plan_complete": True,
        "request_sha256": request_digest(),
        "execution_plan_sha256": execution_plan_digest(),
        "public_key_sha256": hashlib.sha256(PUBLIC).hexdigest(),
        "source_commit": SOURCE,
        "tested_commit": TESTED,
        "harness_sha256": HARNESS,
        "policy_generation": 7,
        "observer_host_sha256": OBSERVER_HOST,
        "database_clusters": [
            {"postgres_major": 16, "database_cluster_sha256": DATABASE_CLUSTERS[16]},
            {"postgres_major": 17, "database_cluster_sha256": DATABASE_CLUSTERS[17]},
        ],
        "postgres_majors": [16, 17],
        "requirement_count": 40,
        "admission_authority": False,
        "admission_issued": False,
    }


@pytest.mark.parametrize("mutation", ["digest", "case_order", "extra_field", "newline"])
def test_execution_plan_verifier_rejects_any_plan_mutation(mutation):
    raw = request_bytes()
    plan_raw = build_execution_plan(
        raw, expected_request_sha256=request_digest(),
        pinned_public_key=PUBLIC, now=NOW,
    )
    plan = json.loads(plan_raw)
    if mutation == "digest":
        plan["execution_plan_sha256"] = "0" * 64
        changed = canonical(plan)
    elif mutation == "case_order":
        plan["matrices"][0]["cases"].reverse()
        changed = canonical(plan)
    elif mutation == "extra_field":
        plan["untrusted"] = True
        changed = canonical(plan)
    else:
        changed = plan_raw + b"\n"
    with pytest.raises(PositiveProofError, match="does not match pinned request"):
        verify_execution_plan(
            changed, raw, expected_request_sha256=request_digest(),
            pinned_public_key=PUBLIC, now=NOW,
        )


def test_execution_plan_verifier_rejects_expired_request_and_wrong_key():
    raw = request_bytes()
    plan_raw = build_execution_plan(
        raw, expected_request_sha256=request_digest(),
        pinned_public_key=PUBLIC, now=NOW,
    )
    with pytest.raises(PositiveProofError, match="expired or invalid proof request"):
        verify_execution_plan(
            plan_raw, raw, expected_request_sha256=request_digest(),
            pinned_public_key=PUBLIC, now=datetime(2026, 12, 4, 8, 16, tzinfo=timezone.utc),
        )
    with pytest.raises(PositiveProofError, match="public key fingerprint mismatch"):
        verify_execution_plan(
            plan_raw, raw, expected_request_sha256=request_digest(),
            pinned_public_key=b"z" * 32, now=NOW,
        )


def test_dual_matrix_rejects_reused_transcript_across_postgres_majors():
    p16, p17 = proof_payload(16), proof_payload(17)
    evidence16, evidence17 = evidence_for_major(16), evidence_for_major(17)
    cases17 = p17["cases"]
    assert isinstance(cases17, list)
    old_digest = cases17[0]["evidence_sha256"]
    value = json.loads(evidence17.pop(old_digest))
    value["transcript_sha256"] = json.loads(
        evidence16[next(iter(evidence16))]
    )["transcript_sha256"]
    changed = canonical(value)
    new_digest = hashlib.sha256(changed).hexdigest()
    cases17[0]["evidence_sha256"] = new_digest
    evidence17[new_digest] = changed
    with pytest.raises(PositiveProofError, match="reused case transcripts"):
        verify_pg16_pg17_matrices(
            {16: signed(p16), 17: signed(p17)}, pinned_public_key=PUBLIC,
            expected_signer=SIGNER, expected_source_commit=SOURCE,
            expected_tested_commit=TESTED,
            expected_challenges={16: "1" * 64, 17: "2" * 64},
            expected_harness_sha256=HARNESS,
            expected_request_sha256=request_digest(), expected_policy_generation=7,
            expected_execution_plan_sha256=execution_plan_digest(),
            expected_observer_host_sha256=OBSERVER_HOST,
            expected_database_clusters=DATABASE_CLUSTERS,
            expected_request_started_at=REQUESTED_AT,
            expected_request_not_after=NOT_AFTER,
            case_evidence_by_major={16: evidence16, 17: evidence17}, now=NOW,
        )
