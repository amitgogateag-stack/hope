"""Operator CLI proves evidence completeness only; it never grants admission."""
from __future__ import annotations

import base64
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from hope.security import positive_proof_cli
from hope.security.positive_proof_cli import main
from hope.security.positive_proof_plan_cli import main as plan_main
from hope.security.positive_proof_plan_verify_cli import main as plan_verify_main
from hope.security.positive_proof_request_cli import main as request_main
from hope.security.positive_proof_matrix import (
    CASE_EVIDENCE_PROTOCOL,
    DOMAIN,
    PROTOCOL,
    REQUIREMENTS,
    PositiveProofError,
    build_execution_plan,
    build_proof_request,
)

SOURCE = "a" * 40
TESTED = "b" * 40
HARNESS = "c" * 64
SIGNER = "security-reviewer@example.invalid"


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def prepare(tmp_path: Path) -> tuple[list[str], dict[int, Path]]:
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(1, 33)))
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    now = datetime.now(timezone.utc)
    challenges = {16: "1" * 64, 17: "2" * 64}
    request = build_proof_request(
        pinned_public_key=public, signer=SIGNER, source_commit=SOURCE,
        tested_commit=TESTED, harness_sha256=HARNESS, policy_generation=7,
        observer_host_sha256="d" * 64,
        database_cluster_sha256s={16: "e" * 64, 17: "f" * 64},
        challenges=challenges, requested_at=now - timedelta(minutes=1),
        not_after=now + timedelta(minutes=10),
    )
    request_sha = hashlib.sha256(request).hexdigest()
    execution_plan_sha = json.loads(build_execution_plan(
        request, expected_request_sha256=request_sha,
        pinned_public_key=public, now=now,
    ))["execution_plan_sha256"]
    request_path = tmp_path / "request.json"; request_path.write_bytes(request)
    key_path = tmp_path / "reviewer.pub"; key_path.write_bytes(public)
    matrix_paths: dict[int, Path] = {}
    evidence_dirs: dict[int, Path] = {}
    for major in (16, 17):
        evidence_dir = tmp_path / f"pg{major}-evidence"; evidence_dir.mkdir()
        cases = []
        observed_from = now - timedelta(seconds=50)
        observed_until = now - timedelta(seconds=10)
        for index, requirement in enumerate(REQUIREMENTS):
            nonce = hashlib.sha256(
                bytes.fromhex(challenges[major]) + b"\x00" + requirement.encode("ascii")
            ).hexdigest()
            artifact = canonical({
                "protocol": CASE_EVIDENCE_PROTOCOL,
                "requirement": requirement,
                "result": "PASS",
                "postgres_major": major,
                "request_sha256": request_sha,
                "execution_plan_sha256": execution_plan_sha,
                "challenge_sha256": challenges[major],
                "case_nonce_sha256": nonce,
                "source_commit": SOURCE,
                "tested_commit": TESTED,
                "harness_sha256": HARNESS,
                "observer_host_sha256": "d" * 64,
                "database_cluster_sha256": ("e" if major == 16 else "f") * 64,
                "policy_generation": 7,
                "observed_at": (now - timedelta(seconds=20)).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"),
                "transcript_sha256": hashlib.sha256(
                    f"transcript:{major}:{index}".encode()).hexdigest(),
            })
            digest = hashlib.sha256(artifact).hexdigest()
            (evidence_dir / f"{digest}.json").write_bytes(artifact)
            cases.append({"requirement": requirement, "status": "PASS",
                          "evidence_sha256": digest, "case_nonce_sha256": nonce})
        payload = {
            "protocol": PROTOCOL,
            "signer": SIGNER,
            "public_key_sha256": hashlib.sha256(public).hexdigest(),
            "source_commit": SOURCE,
            "tested_commit": TESTED,
            "postgres_major": major,
            "challenge_sha256": challenges[major],
            "harness_sha256": HARNESS,
            "request_sha256": request_sha,
            "execution_plan_sha256": execution_plan_sha,
            "observer_host_sha256": "d" * 64,
            "database_cluster_sha256": ("e" if major == 16 else "f") * 64,
            "policy_generation": 7,
            "observed_from": observed_from.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "observed_until": observed_until.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "issued_at": (now - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "expires_at": (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "cases": cases,
        }
        signature = base64.b64encode(key.sign(DOMAIN + canonical(payload))).decode("ascii")
        matrix_path = tmp_path / f"pg{major}-matrix.json"
        matrix_path.write_bytes(canonical({"payload": payload, "signature": signature}))
        matrix_paths[major] = matrix_path
        evidence_dirs[major] = evidence_dir
    args = [
        "--request", str(request_path), "--request-sha256", request_sha,
        "--public-key", str(key_path),
        "--pg16-matrix", str(matrix_paths[16]),
        "--pg16-evidence", str(evidence_dirs[16]),
        "--pg17-matrix", str(matrix_paths[17]),
        "--pg17-evidence", str(evidence_dirs[17]),
    ]
    return args, evidence_dirs


def prepare_plan_verifier(tmp_path: Path, args: list[str]) -> list[str]:
    request_path = Path(args[1])
    public_key_path = Path(args[5])
    plan = build_execution_plan(
        request_path.read_bytes(), expected_request_sha256=args[3],
        pinned_public_key=public_key_path.read_bytes(), now=datetime.now(timezone.utc),
    )
    plan_path = tmp_path / "execution-plan.json"
    plan_path.write_bytes(plan)
    return [*args[:6], "--plan", str(plan_path)]


def request_builder_args(args: list[str]) -> list[str]:
    now = datetime.now(timezone.utc)
    timestamp = lambda value: value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return [
        "--public-key", args[5], "--signer", SIGNER,
        "--source-commit", SOURCE, "--tested-commit", TESTED,
        "--harness-sha256", HARNESS, "--policy-generation", "7",
        "--observer-host-sha256", "d" * 64,
        "--pg16-cluster-sha256", "e" * 64,
        "--pg17-cluster-sha256", "f" * 64,
        "--pg16-challenge-sha256", "1" * 64,
        "--pg17-challenge-sha256", "2" * 64,
        "--requested-at", timestamp(now - timedelta(minutes=1)),
        "--not-after", timestamp(now + timedelta(minutes=10)),
    ]


def test_cli_validates_complete_archive_without_admission(tmp_path, capsys):
    args, _ = prepare(tmp_path)
    assert main(args) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["matrix_complete"] is True
    assert result["evidence_artifact_count"] == 40
    assert result["transcript_count"] == 40
    assert len(result["verification_input_sha256"]) == 64
    assert result["admission_issued"] is False
    assert captured.err == ""


def test_module_entrypoint_emits_canonical_non_admission_summary(tmp_path):
    args, _ = prepare(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    completed = subprocess.run(
        [sys.executable, "-m", "hope.security.positive_proof_cli", *args],
        capture_output=True, timeout=10, check=False, env=env,
    )
    assert completed.returncode == 0
    assert completed.stderr == b""
    result = json.loads(completed.stdout)
    assert result["matrix_complete"] is True
    assert result["admission_issued"] is False
    assert completed.stdout == canonical(result) + b"\n"


def test_plan_cli_emits_deterministic_non_authorizing_pg16_pg17_inventory(
    tmp_path, capsys,
):
    args, _ = prepare(tmp_path)
    plan_args = args[:6]
    assert plan_main(plan_args) == 0
    first = capsys.readouterr()
    assert first.err == ""
    plan = json.loads(first.out)
    assert plan["admission_authority"] is False
    assert len(plan["execution_plan_sha256"]) == 64
    assert [item["postgres_major"] for item in plan["matrices"]] == [16, 17]
    assert all(len(item["cases"]) == 20 for item in plan["matrices"])
    assert plan_main(plan_args) == 0
    second = capsys.readouterr()
    assert second.err == ""
    assert second.out == first.out


def test_plan_module_entrypoint_emits_canonical_inventory(tmp_path):
    args, _ = prepare(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    completed = subprocess.run(
        [sys.executable, "-m", "hope.security.positive_proof_plan_cli", *args[:6]],
        capture_output=True, timeout=10, check=False, env=env,
    )
    assert completed.returncode == 0
    assert completed.stderr == b""
    plan = json.loads(completed.stdout)
    assert plan["admission_authority"] is False
    assert sum(len(item["cases"]) for item in plan["matrices"]) == 40
    assert completed.stdout == canonical(plan)


@pytest.mark.parametrize("args", [[], ["--unknown"], ["--request"]])
def test_plan_cli_argument_errors_use_sanitized_failure_contract(args, capsys):
    assert plan_main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_PLAN_FAILED\n"


def test_plan_cli_rejects_wrong_operator_request_digest(tmp_path, capsys):
    args, _ = prepare(tmp_path)
    plan_args = args[:6]
    plan_args[3] = "0" * 64
    assert plan_main(plan_args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_PLAN_FAILED\n"


def test_request_and_plan_cli_outputs_are_exact_redirectable_artifacts(tmp_path, capsys):
    existing_args, _ = prepare(tmp_path)
    request_args = request_builder_args(existing_args)
    assert request_main(request_args) == 0
    request_output = capsys.readouterr()
    assert request_output.err == ""
    assert not request_output.out.endswith("\n")
    request_raw = request_output.out.encode("ascii")
    request = json.loads(request_raw)
    assert request["admission_authority"] is False
    request_path = tmp_path / "operator-request.json"
    request_path.write_bytes(request_raw)
    request_sha = hashlib.sha256(request_raw).hexdigest()

    plan_args = [
        "--request", str(request_path), "--request-sha256", request_sha,
        "--public-key", existing_args[5],
    ]
    assert plan_main(plan_args) == 0
    plan_output = capsys.readouterr()
    assert plan_output.err == ""
    assert not plan_output.out.endswith("\n")
    plan_raw = plan_output.out.encode("ascii")
    plan_path = tmp_path / "execution-plan.json"
    plan_path.write_bytes(plan_raw)

    assert plan_verify_main([*plan_args, "--plan", str(plan_path)]) == 0
    verified = capsys.readouterr()
    result = json.loads(verified.out)
    assert result["request_sha256"] == request_sha
    assert result["admission_authority"] is False
    assert result["admission_issued"] is False


def test_request_cli_module_entrypoint_emits_exact_canonical_bytes(tmp_path):
    existing_args, _ = prepare(tmp_path)
    request_args = request_builder_args(existing_args)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    completed = subprocess.run(
        [sys.executable, "-m", "hope.security.positive_proof_request_cli",
         *request_args],
        capture_output=True, timeout=10, check=False, env=env,
    )
    assert completed.returncode == 0
    assert completed.stderr == b""
    request = json.loads(completed.stdout)
    assert request["admission_authority"] is False
    assert completed.stdout == canonical(request)


@pytest.mark.parametrize("args", [[], ["--unknown"], ["--public-key"]])
def test_request_cli_argument_errors_use_sanitized_failure_contract(args, capsys):
    assert request_main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_REQUEST_FAILED\n"


def test_request_cli_rejects_reused_cluster_and_symlinked_public_key(tmp_path, capsys):
    existing_args, _ = prepare(tmp_path)
    request_args = request_builder_args(existing_args)
    cluster_index = request_args.index("--pg17-cluster-sha256") + 1
    request_args[cluster_index] = "e" * 64
    assert request_main(request_args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_REQUEST_FAILED\n"

    request_args = request_builder_args(existing_args)
    key_index = request_args.index("--public-key") + 1
    real_key = Path(request_args[key_index])
    symlink = tmp_path / "reviewer-link.pub"
    symlink.symlink_to(real_key)
    request_args[key_index] = str(symlink)
    assert request_main(request_args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_REQUEST_FAILED\n"


def test_plan_verifier_cli_accepts_only_exact_non_authorizing_plan(tmp_path, capsys):
    args, _ = prepare(tmp_path)
    verify_args = prepare_plan_verifier(tmp_path, args)
    assert plan_verify_main(verify_args) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["plan_complete"] is True
    assert result["postgres_majors"] == [16, 17]
    assert result["requirement_count"] == 40
    assert result["admission_authority"] is False
    assert result["admission_issued"] is False
    assert captured.out == canonical(result).decode("ascii") + "\n"
    assert captured.err == ""


def test_plan_verifier_module_entrypoint_emits_canonical_summary(tmp_path):
    args, _ = prepare(tmp_path)
    verify_args = prepare_plan_verifier(tmp_path, args)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    completed = subprocess.run(
        [sys.executable, "-m", "hope.security.positive_proof_plan_verify_cli",
         *verify_args],
        capture_output=True, timeout=10, check=False, env=env,
    )
    assert completed.returncode == 0
    assert completed.stderr == b""
    result = json.loads(completed.stdout)
    assert result["plan_complete"] is True
    assert completed.stdout == canonical(result) + b"\n"


@pytest.mark.parametrize("args", [[], ["--unknown"], ["--plan"]])
def test_plan_verifier_argument_errors_use_sanitized_failure_contract(args, capsys):
    assert plan_verify_main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_PLAN_VALIDATION_FAILED\n"


def test_plan_verifier_rejects_mutated_plan_and_symlink(tmp_path, capsys):
    args, _ = prepare(tmp_path)
    verify_args = prepare_plan_verifier(tmp_path, args)
    plan_path = Path(verify_args[-1])
    plan_path.write_bytes(plan_path.read_bytes() + b"\n")
    assert plan_verify_main(verify_args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_PLAN_VALIDATION_FAILED\n"

    plan_path.unlink()
    real_plan = tmp_path / "real-plan.json"
    real_plan.write_bytes(build_execution_plan(
        Path(args[1]).read_bytes(), expected_request_sha256=args[3],
        pinned_public_key=Path(args[5]).read_bytes(), now=datetime.now(timezone.utc),
    ))
    plan_path.symlink_to(real_plan)
    assert plan_verify_main(verify_args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_PLAN_VALIDATION_FAILED\n"


@pytest.mark.parametrize("args", [[], ["--unknown"], ["--request"]])
def test_argument_errors_use_sanitized_failure_contract(args, capsys):
    assert main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_VALIDATION_FAILED\n"


def test_cli_requires_posix_nofollow_primitives(tmp_path, capsys, monkeypatch):
    args, _ = prepare(tmp_path)
    monkeypatch.setattr(os, "O_NOFOLLOW", 0)
    assert main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_VALIDATION_FAILED\n"


def test_cli_rejects_directory_inventory_race(tmp_path, capsys, monkeypatch):
    args, _ = prepare(tmp_path)
    original = positive_proof_cli._bounded_directory_names
    calls = 0

    def changing_inventory(directory_fd):
        nonlocal calls
        calls += 1
        names = original(directory_fd)
        return names if calls != 2 else [*names, "0" * 64 + ".json"]

    monkeypatch.setattr(
        positive_proof_cli, "_bounded_directory_names", changing_inventory,
    )
    assert main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_VALIDATION_FAILED\n"


def test_cli_bounds_oversized_directory_enumeration(tmp_path, monkeypatch):
    inspected = 0

    def entries():
        nonlocal inspected
        for index in range(1000):
            inspected += 1
            yield SimpleNamespace(name=f"{index:064x}.json")

    monkeypatch.setattr(os, "scandir", lambda _fd: nullcontext(entries()))
    with pytest.raises(
        PositiveProofError, match="evidence directory must contain exactly 20 files",
    ):
        positive_proof_cli._read_evidence_directory(tmp_path)
    assert inspected == 21


@pytest.mark.parametrize("fault", [
    "wrong-request-digest", "missing-artifact", "extra-file", "bad-filename",
    "tampered-artifact", "symlink-artifact", "symlink-request",
    "symlink-request-parent", "parent-traversal", "wrong-key-size",
])
def test_cli_fails_closed_with_sanitized_output(tmp_path, capsys, fault):
    args, evidence_dirs = prepare(tmp_path)
    if fault == "wrong-request-digest":
        args[3] = "0" * 64
    elif fault == "missing-artifact":
        next(evidence_dirs[16].iterdir()).unlink()
    elif fault == "extra-file":
        (evidence_dirs[16] / ("0" * 64 + ".json")).write_bytes(b"extra")
    elif fault == "bad-filename":
        target = next(evidence_dirs[16].iterdir()); target.rename(evidence_dirs[16] / "bad.json")
    elif fault == "tampered-artifact":
        next(evidence_dirs[16].iterdir()).write_bytes(b"tampered")
    elif fault == "symlink-artifact":
        target = next(evidence_dirs[16].iterdir()); data = tmp_path / "data"; data.write_bytes(target.read_bytes())
        target.unlink(); target.symlink_to(data)
    elif fault == "symlink-request":
        request = Path(args[1]); data = tmp_path / "request-target"; data.write_bytes(request.read_bytes())
        request.unlink(); request.symlink_to(data)
    elif fault == "symlink-request-parent":
        request = Path(args[1]); real = tmp_path / "real"; real.mkdir()
        moved = real / request.name; request.rename(moved)
        link = tmp_path / "linked"; link.symlink_to(real, target_is_directory=True)
        args[1] = str(link / request.name)
    elif fault == "parent-traversal":
        request = Path(args[1]); child = tmp_path / "child"; child.mkdir()
        args[1] = str(child / ".." / request.name)
    else:
        Path(args[5]).write_bytes(b"short")
    assert main(args) == 65
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "POSITIVE_PROOF_VALIDATION_FAILED\n"
