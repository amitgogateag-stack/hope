import hashlib
import importlib.util
import json
from pathlib import Path
import stat
from types import SimpleNamespace


SCRIPT = Path(__file__).parents[2] / "tools/cloud/authority_host_check.py"
SPEC = importlib.util.spec_from_file_location("cloud_authority_host_check", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


def test_root_owned_executable_uses_existing_runtime_trust_boundary(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"synthetic executable")
    verifier.chmod(0o755)
    observed = (1, 2, stat.S_IFREG | 0o755, 0, 0, 1, 20, 3, 4)
    monkeypatch.setattr(module.runtime_integrity, "_trusted", lambda path, *, system: observed)
    expected_sha256 = hashlib.sha256(verifier.read_bytes()).hexdigest()

    def fingerprint(path, deadline, *, system):
        assert path == verifier
        assert system is True
        return expected_sha256, b"synthetic executable"

    monkeypatch.setattr(module.runtime_integrity, "_fingerprint", fingerprint)

    result = module.assess(expected_sha256, verifier)

    assert result["state"] == "ELIGIBLE"
    assert result["code"] == "AUTHORITY_VERIFIER_TRUSTED"
    assert result["expected_verifier_sha256"] == expected_sha256
    assert result["observed_verifier_sha256"] == expected_sha256
    assert len(result["identity_sha256"]) == 64


def test_trusted_but_unapproved_verifier_digest_is_ineligible(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"unexpected executable")
    verifier.chmod(0o755)
    observed = (1, 2, stat.S_IFREG | 0o755, 0, 0, 1, 21, 3, 4)
    monkeypatch.setattr(module.runtime_integrity, "_trusted", lambda path, *, system: observed)
    observed_sha256 = hashlib.sha256(verifier.read_bytes()).hexdigest()
    monkeypatch.setattr(
        module.runtime_integrity,
        "_fingerprint",
        lambda path, deadline, *, system: (observed_sha256, b"unexpected executable"),
    )

    result = module.assess("0" * 64, verifier)

    assert result["state"] == "INELIGIBLE"
    assert result["code"] == "AUTHORITY_VERIFIER_DIGEST_MISMATCH"
    assert result["expected_verifier_sha256"] == "0" * 64
    assert result["observed_verifier_sha256"] == observed_sha256


def test_malformed_expected_digest_fails_before_verifier_inspection(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"

    def inspect(*args, **kwargs):
        raise AssertionError("verifier must not be inspected")

    monkeypatch.setattr(module.runtime_integrity, "_trusted", inspect)
    result = module.assess("not-a-sha256", verifier)

    assert result == {
        "schema": "hope.cloud-authority-host-check.v2",
        "state": "INELIGIBLE",
        "code": "AUTHORITY_VERIFIER_DIGEST_INVALID",
        "verifier": str(verifier),
    }


def test_untrusted_system_verifier_is_ineligible_without_private_error(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"synthetic executable")
    verifier.chmod(0o755)

    def reject(*args, **kwargs):
        raise RuntimeError("RUNTIME_STORAGE_UNTRUSTED: private detail")

    monkeypatch.setattr(module.runtime_integrity, "_trusted", reject)
    result = module.assess("0" * 64, verifier)

    assert result == {
        "schema": "hope.cloud-authority-host-check.v2",
        "state": "INELIGIBLE",
        "code": "AUTHORITY_VERIFIER_UNTRUSTED",
        "verifier": str(verifier),
        "expected_verifier_sha256": "0" * 64,
    }
    assert "private" not in json.dumps(result)


def test_verifier_change_during_fingerprint_is_ineligible(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"synthetic executable")
    verifier.chmod(0o755)
    observed = (1, 2, stat.S_IFREG | 0o755, 0, 0, 1, 20, 3, 4)
    monkeypatch.setattr(module.runtime_integrity, "_trusted", lambda path, *, system: observed)

    def changed(*args, **kwargs):
        raise RuntimeError("RUNTIME_FILE_CHANGED: private detail")

    monkeypatch.setattr(module.runtime_integrity, "_fingerprint", changed)
    result = module.assess("0" * 64, verifier)

    assert result["state"] == "INELIGIBLE"
    assert result["code"] == "AUTHORITY_VERIFIER_UNTRUSTED"
    assert "private" not in json.dumps(result)


def test_non_executable_verifier_is_ineligible(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"synthetic non-executable")
    verifier.chmod(0o600)
    observed = (1, 2, stat.S_IFREG | 0o600, 0, 0, 1, 24, 3, 4)
    monkeypatch.setattr(module.runtime_integrity, "_trusted", lambda path, *, system: observed)

    assert module.assess("0" * 64, verifier)["state"] == "INELIGIBLE"
