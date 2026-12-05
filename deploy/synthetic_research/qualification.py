"""Run in the offline Python container against the matching disposable Unix socket."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

import runtime
from database_lifecycle import DatabaseLifecycle

URL = "postgresql+psycopg://hope_synth_next_runner@/hope_research_fixture_control?host=/run/postgresql"
REPO = Path("/candidate/repo")
OVERLAY = Path("/candidate/overlay")
MARKETS = {"INDIA", "USA"}
REGIMES = {"BULL_TREND", "BEAR_TREND", "SIDEWAYS", "RECOVERY"}
HYPOTHESES = {
    "BREAKOUT",
    "DEFENSIVE_RELATIVE_STRENGTH",
    "RSI2_REVERSAL",
    "RELATIVE_STRENGTH_RECOVERY",
}


def assert_complete_research_evidence(publication):
    """Require the served runtime to bind every qualified research matrix."""
    evidence = json.loads(publication["evidence"])
    assert set(evidence) == {
        "schema", "manifest", "receipts", "regime_evidence",
        "holdout_evidence", "ranking_evidence",
    }
    assert evidence["schema"] == "hope.synthetic-preview.v1"
    assert set(evidence["regime_evidence"]) == MARKETS
    assert set(evidence["holdout_evidence"]) == MARKETS
    assert set(evidence["ranking_evidence"]) == MARKETS
    for market in MARKETS:
        assert set(evidence["regime_evidence"][market]) == {"sha256", "receipt"}
        assert set(evidence["holdout_evidence"][market]) == HYPOTHESES
        assert set(evidence["ranking_evidence"][market]) == REGIMES
        assert all(
            set(bound) == {"source_commit", "tested_commit", "evidence", "sha256"}
            for bound in evidence["holdout_evidence"][market].values()
        )
        assert all(
            set(bound) == {"sha256", "receipt"}
            for bound in evidence["ranking_evidence"][market].values()
        )


def databases(connection):
    return set(connection.exec_driver_sql(
        "SELECT datname FROM pg_database WHERE datname NOT IN ('postgres', 'template0', 'template1')"
    ).scalars())


def main():
    admin = create_engine(URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with tempfile.TemporaryDirectory() as work, admin.connect() as control:
        state = Path(work)
        journal = state / ".database-reservation.json"
        lifecycle = DatabaseLifecycle(journal, URL)
        args = SimpleNamespace(state=state, repo=REPO, socket=Path("/run/postgresql"),
                               pg_port=5432, pg_user="hope_synth_next_runner", local_fixture=True)
        baseline = databases(control)
        assert baseline == {"hope_research_fixture_control", "hope_unrelated"}
        stable_slot = time.time() // 300 * 300
        with patch.object(runtime.time, "time", return_value=stable_slot):
            assert runtime.refresh(args) == 0
            good = runtime.read_publication(state / "current.json")
            assert good["state"] == "CURRENT" and databases(control) == baseline
            assert_complete_research_evidence(good)
            assert runtime.refresh(args) == 0
        print(
            "PASS six real scenarios, complete regime/holdout/ranking matrices, "
            "validated publication and same-slot refusal",
            flush=True,
        )

        def assert_last_good():
            found = runtime.read_publication(state / "current.json")
            assert found["sha256"] == good["sha256"]
            assert found["research_finished_at"] == good["research_finished_at"]

        def reproduce(stage, exercise):
            db = "hope_lab_chain_" + uuid4().hex

            def fail(*unused):
                lifecycle.create(db)
                exercise(db)

            with patch.object(runtime, "run_research", fail), patch.object(
                    runtime.time, "time", return_value=stable_slot + 300):
                assert runtime.refresh(args) == 1
            assert_last_good()
            assert runtime.read_publication(state / "current.json")["state"] == "FAILED"
            assert databases(control) == baseline and not journal.exists()
            print("PASS", stage, flush=True)

        def fail(db):
            raise ValueError("injected research exception")

        def engine_for(db):
            return create_engine(URL.replace("/hope_research_fixture_control?", f"/{db}?"),
                                 poolclass=NullPool)

        def migration(db):
            with engine_for(db).begin() as connection:
                connection.exec_driver_sql("CREATE TABLE failure (x invalid_type)")

        def rollback(db):
            with engine_for(db).begin() as connection:
                connection.exec_driver_sql("CREATE TABLE rollback_test (x int)")
                raise ValueError("rollback")

        def loss(db):
            with engine_for(db).connect() as connection:
                pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
                control.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
                connection.exec_driver_sql("SELECT pg_sleep(0.2)")
            raise AssertionError("connection loss did not occur")

        def timeout(db):
            subprocess.run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.1)

        reproduce("failure immediately after creation", fail)
        reproduce("migration SQL error", migration)
        reproduce("research exception", fail)
        reproduce("transaction rollback", rollback)
        reproduce("database connection loss", loss)
        reproduce("subprocess timeout and database cleanup", timeout)

        original_run = subprocess.run

        def corrupt_receipt(command, **kwargs):
            if command[1:3] == ["-m", "pytest"]:
                result = original_run(command, **kwargs)
                receipts = Path(kwargs["env"]["HOPE_SYNTHETIC_RECEIPT_DIR"])
                next(receipts.glob("*.json")).write_text("{}")
                return result
            return original_run(command, **kwargs)

        with patch.object(runtime.subprocess, "run", corrupt_receipt), patch.object(
                runtime.time, "time", return_value=stable_slot + 300):
            assert runtime.refresh(args) == 1
        assert_last_good()
        assert databases(control) == baseline and not journal.exists()
        print("PASS real verifier rejects corrupt snapshot input and retains last good", flush=True)

        child_code = (
            "from database_lifecycle import DatabaseLifecycle; import os,signal,sys;"
            "DatabaseLifecycle(sys.argv[1],sys.argv[2]).create(sys.argv[3]);"
            "os.kill(os.getpid(),signal.SIGKILL)"
        )
        killed = "hope_lab_chain_" + uuid4().hex
        child = subprocess.run([sys.executable, "-c", child_code, str(journal), URL, killed])
        assert child.returncode == -signal.SIGKILL and killed in databases(control)
        with patch.object(runtime.time, "time", return_value=stable_slot + 600):
            assert runtime.refresh(args) == 0
        assert databases(control) == baseline and not journal.exists()
        print("PASS process death and automatic recovery on next real refresh", flush=True)

        pending = "hope_lab_chain_" + uuid4().hex
        lifecycle.create(pending)
        record = json.loads(journal.read_text())
        record["oid"] = None
        runtime.atomic_publish(journal, record)
        lifecycle.cleanup(recovery=True)
        assert databases(control) == baseline
        print("PASS interruption after CREATE before OID write", flush=True)

        active = "hope_lab_chain_" + uuid4().hex
        lifecycle.create(active)
        with engine_for(active).connect() as connection:
            try:
                lifecycle.cleanup(recovery=True)
            except DBAPIError:
                assert journal.exists() and active in databases(control)
                assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
            else:
                raise AssertionError("active database was removed")
        lifecycle.cleanup(recovery=True)
        assert databases(control) == baseline
        print("PASS cleanup failure observable, session survives, later cleanup succeeds", flush=True)

        active = "hope_lab_chain_" + uuid4().hex
        lifecycle.create(active)
        record = json.loads(journal.read_text())
        runtime.atomic_publish(journal, {**record, "oid": record["oid"] + 1})
        try:
            lifecycle.cleanup(recovery=True)
        except ValueError:
            assert active in databases(control)
        else:
            raise AssertionError("database with mismatched OID was removed")
        runtime.atomic_publish(journal, record)
        lifecycle.cleanup(recovery=True)
        assert databases(control) == baseline
        print("PASS mismatched database identity refused", flush=True)

        reserved = "hope_lab_chain_" + uuid4().hex
        lifecycle.create(reserved)
        different = "hope_lab_chain_" + uuid4().hex
        try:
            lifecycle.cleanup(expected=different)
        except ValueError:
            assert journal.exists() and reserved in databases(control)
        else:
            raise AssertionError("mismatched reservation was silently ignored")
        lifecycle.cleanup(expected=reserved)
        assert databases(control) == baseline and not journal.exists()
        print("PASS mismatched cleanup target fails closed", flush=True)

        prior = (state / "current.json").read_bytes()
        publish = runtime.atomic_publish

        def fail_publish(path, value):
            if path.name == "current.json":
                raise OSError("injected publication failure before replace")
            return publish(path, value)

        with patch.object(runtime, "atomic_publish", fail_publish), patch.object(
                runtime.time, "time", return_value=stable_slot + 900):
            assert runtime.refresh(args) == 1
        assert (state / "current.json").read_bytes() == prior and databases(control) == baseline
        print("PASS publication failure leaves last good bytes intact", flush=True)

        import fcntl
        with (state / ".writer.lock").open("rb") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert runtime.refresh(args) == 0
        print("PASS overlap refused", flush=True)

        isolated_state = state / "isolated"
        isolated_state.mkdir()
        subprocess.run(
            [sys.executable, "-I", "-B", str(OVERLAY / "runtime.py"), "refresh",
             "--state", str(isolated_state), "--repo", str(REPO), "--socket", "/run/postgresql",
             "--pg-port", "5432", "--local-fixture"],
            check=True,
        )
        isolated = runtime.read_publication(isolated_state / "current.json")
        assert isolated["state"] == "CURRENT"
        assert_complete_research_evidence(isolated)
        assert databases(control) == baseline
        print("PASS isolated Python service entry point with complete research evidence", flush=True)


if __name__ == "__main__":
    main()
