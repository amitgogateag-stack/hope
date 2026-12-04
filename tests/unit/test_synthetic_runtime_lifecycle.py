"""Fail-closed checks for the portable synthetic database lifecycle."""

import json
import sys
from pathlib import Path

import pytest


OVERLAY = Path(__file__).parents[2] / "deploy" / "synthetic_research"
sys.path.insert(0, str(OVERLAY))

from database_lifecycle import DatabaseLifecycle  # noqa: E402


def test_cleanup_rejects_a_different_reserved_database_before_connecting(tmp_path):
    reserved = "hope_lab_chain_0123456789abcdef0123456789abcdef"
    reservation = tmp_path / ".database-reservation.json"
    reservation.write_text(
        json.dumps({"database": reserved, "owner": "hope_synth_next_runner", "oid": 42}),
        encoding="utf-8",
    )
    reservation.chmod(0o600)

    lifecycle = object.__new__(DatabaseLifecycle)
    lifecycle.path = reservation

    def unexpected_connection():
        raise AssertionError("mismatched cleanup must not inspect or mutate PostgreSQL")

    lifecycle.locked_connection = unexpected_connection

    with pytest.raises(ValueError, match="reservation mismatch"):
        lifecycle.cleanup(expected="hope_lab_chain_ffffffffffffffffffffffffffffffff")

    assert reservation.exists()

def test_clean_profile_rejects_running_profile_before_database_connect(monkeypatch):
    from types import SimpleNamespace
    import runtime

    monkeypatch.setattr(Path, "resolve", lambda path, **kwargs: path)
    active = SimpleNamespace(
        socket=Path("/run/hope-synthetic-postgres"),
        pg_port=55438,
        pg_user="hope_synth_runner",
        local_fixture=False,
    )
    with pytest.raises(ValueError, match="unexpected synthetic socket"):
        runtime.probe_socket(active)
