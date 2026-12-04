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

    result = module.assess(verifier)

    assert result["state"] == "ELIGIBLE"
    assert result["code"] == "AUTHORITY_VERIFIER_TRUSTED"
    assert len(result["identity_sha256"]) == 64


def test_untrusted_system_verifier_is_ineligible_without_private_error(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"synthetic executable")
    verifier.chmod(0o755)

    def reject(*args, **kwargs):
        raise RuntimeError("RUNTIME_STORAGE_UNTRUSTED: private detail")

    monkeypatch.setattr(module.runtime_integrity, "_trusted", reject)
    result = module.assess(verifier)

    assert result == {
        "schema": "hope.cloud-authority-host-check.v1",
        "state": "INELIGIBLE",
        "code": "AUTHORITY_VERIFIER_UNTRUSTED",
        "verifier": str(verifier),
    }
    assert "private" not in json.dumps(result)


def test_non_executable_verifier_is_ineligible(tmp_path, monkeypatch):
    verifier = tmp_path / "openssl"
    verifier.write_bytes(b"synthetic non-executable")
    verifier.chmod(0o600)
    observed = (1, 2, stat.S_IFREG | 0o600, 0, 0, 1, 24, 3, 4)
    monkeypatch.setattr(module.runtime_integrity, "_trusted", lambda path, *, system: observed)

    assert module.assess(verifier)["state"] == "INELIGIBLE"
