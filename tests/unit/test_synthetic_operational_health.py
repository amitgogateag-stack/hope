"""Adversarial checks for the synthetic runtime operator report."""

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


OVERLAY = Path(__file__).parents[2] / "deploy" / "synthetic_research"
sys.path.insert(0, str(OVERLAY))

import database_lifecycle  # noqa: E402
import runtime  # noqa: E402
from operational_health import (  # noqa: E402
    PUBLICATION_PATH,
    RECEIPTS,
    UNIT,
    cluster_storage,
    failed_teardown_names,
    inventory_baseline_status,
    inventory_status,
    observe_publication,
    parse_journal_rows,
    publication_status,
    refresh_resource_accounting,
    runtime_acceptance,
    summarize,
)
from runtime import SOURCE, TESTED  # noqa: E402


NOW = 1_800_000_000


def test_observer_reads_the_publication_configured_in_the_clean_web_unit():
    unit = (OVERLAY / "clean_target/hope-synthetic-research-next-web.service").read_text()
    start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    state = start.split("--state ", 1)[1]
    assert PUBLICATION_PATH == Path(state) / "current.json"


def test_malformed_journal_json_is_reported_without_exposing_line_content():
    entries, invalid_lines = parse_journal_rows("\n".join((
        '{"MESSAGE":"first"}',
        'not-json secret-bearing-content',
        '[]',
        'null',
        '{"MESSAGE":"last"}',
    )))

    assert entries == [{"MESSAGE": "first"}, {"MESSAGE": "last"}]
    assert invalid_lines == [2, 3, 4]


def publication():
    evidence = json.dumps({"scope": "SYNTHETIC_LAB"}, separators=(",", ":"))
    evidence_sha = hashlib.sha256(evidence.encode()).hexdigest()
    metrics = json.dumps(
        {"evidence_sha256": evidence_sha, "cases": {name: {} for name in RECEIPTS}},
        separators=(",", ":"),
        sort_keys=True,
    )
    started = NOW - 60
    return {
        "state": "CURRENT",
        "slot": started // 300,
        "source": SOURCE,
        "tested": TESTED,
        "research_started_at": datetime.fromtimestamp(started, UTC).isoformat(),
        "research_finished_at": datetime.fromtimestamp(NOW - 30, UTC).isoformat(),
        "evidence": evidence,
        "sha256": evidence_sha,
        "metrics": metrics,
        "metrics_sha256": hashlib.sha256(metrics.encode()).hexdigest(),
    }


def publication_bytes(value):
    return (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode()


def journal_event(**value):
    return {**value, "runtime_event": runtime.RUNTIME_EVENT}


def test_marked_runtime_publication_is_counted():
    digest = "a" * 64
    result = summarize([{
        "MESSAGE": json.dumps(journal_event(
            state="CURRENT", slot=10, publication_sha256=digest
        )),
        "_SYSTEMD_INVOCATION_ID": "runtime",
        "__REALTIME_TIMESTAMP": "3000000000",
    }], 10, 10)

    assert result["successful_slots"] == 1
    assert result["publication_sha256_by_slot"] == {"10": [digest]}


@pytest.mark.parametrize("slot", [None, True, "10"])
def test_current_publication_requires_an_explicit_integer_slot(slot):
    event = journal_event(state="CURRENT", publication_sha256="a" * 64)
    if slot is not None:
        event["slot"] = slot
    result = summarize([{
        "MESSAGE": json.dumps(event),
        "_SYSTEMD_INVOCATION_ID": "runtime",
        "__REALTIME_TIMESTAMP": "3000000000",
    }], 10, 10)

    assert result["successful_slots"] == 0
    assert result["publication_sha256_by_slot"] == {}
    assert result["invalid_publication_events"] == [{
        "invocation": "runtime",
        "slot_type": "NoneType" if slot is None else type(slot).__name__,
        "observed_slot": 10,
    }]


def test_delayed_or_replayed_publication_does_not_fill_an_earlier_slot():
    result = summarize([{
        "MESSAGE": json.dumps(journal_event(
            state="CURRENT", slot=10, publication_sha256="a" * 64
        )),
        "_SYSTEMD_INVOCATION_ID": "runtime",
        "__REALTIME_TIMESTAMP": "3300000000",
    }], 10, 11)

    assert result["successful_slots"] == 0
    assert result["slots_without_success"] == [10, 11]
    assert result["publication_slot_mismatches"] == [{
        "invocation": "runtime", "publication_slot": 10, "observed_slot": 11,
    }]


def test_one_invocation_cannot_publish_multiple_scheduled_slots():
    entries = [
        {
            "MESSAGE": json.dumps(journal_event(
                state="CURRENT", slot=slot, publication_sha256=str(slot) * 64
            )),
            "_SYSTEMD_INVOCATION_ID": "reused-runtime",
            "__REALTIME_TIMESTAMP": str(slot * 300 * 1_000_000),
        }
        for slot in (1, 2)
    ]

    result = summarize(entries, 1, 2)

    assert result["successful_slots"] == 2
    assert result["duplicate_publications"] == 0
    assert result["reused_publication_invocations"] == {
        "reused-runtime": [1, 2],
    }


def test_user_invocation_field_cannot_supply_runtime_event_provenance():
    result = summarize([{
        "MESSAGE": json.dumps(journal_event(
            state="CURRENT", slot=10, publication_sha256="a" * 64
        )),
        "INVOCATION_ID": "application-supplied",
        "__REALTIME_TIMESTAMP": "3000000000",
    }], 10, 10)

    assert result["successful_slots"] == 0
    assert result["untrusted_runtime_events"] == [{
        "state": "CURRENT", "observed_slot": 10,
    }]


@pytest.mark.parametrize("stamp", [None, True, 3000000000, "", "not-a-time", "1" * 21])
def test_invalid_journal_timestamp_is_reported_without_crashing(stamp):
    result = summarize([{
        "MESSAGE": json.dumps(journal_event(
            state="CURRENT", slot=10, publication_sha256="a" * 64
        )),
        "_SYSTEMD_INVOCATION_ID": "runtime",
        "__REALTIME_TIMESTAMP": stamp,
    }], 10, 10)

    assert result["successful_slots"] == 0
    assert result["slots_without_success"] == [10]
    assert result["invalid_journal_timestamps"] == [{
        "timestamp_type": type(stamp).__name__,
    }]


def test_systemd_manager_failure_requires_pid1_unit_provenance():
    base = {
        "MESSAGE": "Failed with result 'exit-code'",
        "INVOCATION_ID": "manager",
        "__REALTIME_TIMESTAMP": "3000000000",
    }

    assert summarize([base], 10, 10)["failed_invocations"] == 0
    assert summarize([{**base, "_PID": "1"}], 10, 10)["failed_invocations"] == 0
    result = summarize([{**base, "_PID": "1", "UNIT": UNIT}], 10, 10)
    assert result["failed_invocations"] == 1
    assert result["failures"] == {
        "manager": {"slot": 10, "reason": "exit-code"},
    }


def test_resource_accounting_binds_to_a_single_publication_and_trusted_manager_record():
    publication_row = {
        "MESSAGE": json.dumps(journal_event(state="CURRENT", slot=10)),
        "_SYSTEMD_INVOCATION_ID": "refresh", "__REALTIME_TIMESTAMP": "3000000001",
    }
    accounting_row = {
        "MESSAGE_ID": "ae8f7b866b0347b9af31fe1c80b127c0", "UNIT": UNIT, "_PID": "1",
        "INVOCATION_ID": "refresh", "__REALTIME_TIMESTAMP": "3000000002", "CPU_USAGE_NSEC": "7000000000",
    }
    assert refresh_resource_accounting([publication_row, accounting_row], 10, 11) == {
        "successful_slots": 1,
        "cpu_nanoseconds": {"measured_slots": 1, "unmeasured_slots": [], "by_slot": {"10": 7000000000}},
        "memory_peak_bytes": {"measured_slots": 0, "unmeasured_slots": [10], "by_slot": {}},
    }
    result = refresh_resource_accounting([publication_row, dict(accounting_row, MEMORY_PEAK="4812800")], 10, 11)
    assert result["memory_peak_bytes"] == {"measured_slots": 1, "unmeasured_slots": [], "by_slot": {"10": 4812800}}
    result = refresh_resource_accounting([publication_row, dict(accounting_row, MEMORY_PEAK="invalid")], 10, 11)
    assert result["memory_peak_bytes"]["unmeasured_slots"] == [10]
    assert result["cpu_nanoseconds"]["measured_slots"] == 1
    for rejected in (
        [], [accounting_row, accounting_row], [dict(accounting_row, _PID="2")],
        [dict(accounting_row, __REALTIME_TIMESTAMP="3300000000")],
        [dict(accounting_row, __REALTIME_TIMESTAMP="3000000000")],
        [dict(accounting_row, INVOCATION_ID="another")], [dict(accounting_row, CPU_USAGE_NSEC="invalid")],
    ):
        result = refresh_resource_accounting([publication_row, *rejected], 10, 11)
        assert result["cpu_nanoseconds"]["by_slot"] == {}
        assert result["cpu_nanoseconds"]["unmeasured_slots"] == [10]


def test_observer_accepts_a_publication_finished_earlier_in_the_same_second(tmp_path, monkeypatch):
    value = publication()
    value["research_finished_at"] = datetime.fromtimestamp(NOW + 0.125, UTC).isoformat()
    raw = publication_bytes(value)
    path = tmp_path / "current.json"
    path.write_bytes(raw)
    monkeypatch.setattr("operational_health.time.time", lambda: NOW + 0.25)

    assert publication_status(value, NOW, raw)["time_valid"] is False
    result = observe_publication(path)
    assert result["integrity_valid"] is True
    assert result["age_seconds"] == 0
    assert result["publication_sha256"] == hashlib.sha256(raw).hexdigest()


def test_complete_publication_integrity_is_reported():
    value = publication()
    result = publication_status(value, NOW, publication_bytes(value))

    assert result["integrity_valid"] is result["digest_valid"] is True
    assert result["evidence_digest_valid"] is True
    assert result["metrics_digest_valid"] is True
    assert result["metrics_bound"] is True
    assert result["identity_valid"] is result["time_valid"] is True
    assert result["slot_time_valid"] is True
    assert result["publication_sha256"] == hashlib.sha256(publication_bytes(value)).hexdigest()
    assert result["age_seconds"] == 30


@pytest.mark.parametrize(
    "mutate,failed_field",
    [
        (lambda value: value.update(evidence=value["evidence"] + " "), "evidence_digest_valid"),
        (lambda value: value.update(metrics=value["metrics"] + " "), "metrics_digest_valid"),
        (
            lambda value: value.update(
                metrics=json.dumps(
                    {
                        "evidence_sha256": "0" * 64,
                        "cases": {name: {} for name in RECEIPTS},
                    }
                )
            ),
            "metrics_bound",
        ),
        (
            lambda value: value.update(
                metrics=json.dumps(
                    {
                        "evidence_sha256": value["sha256"],
                        "cases": {name: {} for name in sorted(RECEIPTS)[1:]},
                    }
                )
            ),
            "metrics_bound",
        ),
        (lambda value: value.update(source="0" * 40), "identity_valid"),
        (lambda value: value.update(research_finished_at="not-a-time"), "time_valid"),
        (lambda value: value.update(research_started_at="not-a-time"), "time_valid"),
        (
            lambda value: value.update(
                research_started_at=value["research_started_at"].replace("+00:00", "Z")
            ),
            "time_valid",
        ),
        (
            lambda value: value.update(
                research_started_at=datetime.fromtimestamp(NOW - 60).isoformat()
            ),
            "time_valid",
        ),
        (
            lambda value: value.update(
                research_started_at=datetime.fromtimestamp(NOW - 60, UTC)
                .astimezone(timezone(timedelta(hours=1)))
                .isoformat()
            ),
            "time_valid",
        ),
        (
            lambda value: value.update(
                research_started_at=datetime.fromtimestamp(NOW - 10, UTC).isoformat(),
                research_finished_at=datetime.fromtimestamp(NOW - 30, UTC).isoformat(),
            ),
            "time_valid",
        ),
        (
            lambda value: value.update(
                research_finished_at=datetime.fromtimestamp(NOW + 1, UTC).isoformat()
            ),
            "time_valid",
        ),
        (lambda value: value.update(slot=value["slot"] - 1), "slot_time_valid"),
    ],
)
def test_any_untrusted_publication_component_fails_closed(mutate, failed_field):
    value = publication()
    mutate(value)
    if failed_field == "metrics_bound":
        value["metrics_sha256"] = hashlib.sha256(value["metrics"].encode()).hexdigest()

    result = publication_status(value, NOW, publication_bytes(value))

    assert result[failed_field] is False
    assert result["integrity_valid"] is result["digest_valid"] is False


def test_malformed_publication_never_crashes_operator_report():
    result = publication_status({"state": "CURRENT", "slot": True}, NOW)

    assert result["integrity_valid"] is False
    assert result["age_seconds"] is None


def test_refresh_binds_slot_and_start_to_one_clock_sample(
    tmp_path, monkeypatch, capsys
):
    sampled = NOW + 299.75

    class Lifecycle:
        def __init__(self, *_):
            pass

        def cleanup(self, **_):
            pass

    monkeypatch.setattr(runtime.time, "time", lambda: sampled)
    monkeypatch.setattr(runtime, "probe_socket", lambda _: ("postgresql://fixture", "16"))
    monkeypatch.setattr(runtime, "run_research", lambda *_, **__: ("{}", "16", "{}"))
    monkeypatch.setattr(database_lifecycle, "DatabaseLifecycle", Lifecycle)
    args = SimpleNamespace(state=tmp_path, repo=tmp_path)

    assert runtime.refresh(args) == 0

    result = json.loads((tmp_path / "current.json").read_text())
    event = json.loads(capsys.readouterr().out)
    assert result["slot"] == int(sampled) // runtime.SLOT_SECONDS
    assert datetime.fromisoformat(result["research_started_at"]).timestamp() == sampled
    assert event["publication_sha256"] == hashlib.sha256(
        (tmp_path / "current.json").read_bytes()
    ).hexdigest()
    assert event["runtime_event"] == runtime.RUNTIME_EVENT


def database(name, owner="hope_synth_next_runner", oid=10, size=8192, connections=0):
    return {
        "name": name, "owner": owner, "oid": oid,
        "bytes": size, "connections": connections,
    }


def test_inventory_correlates_only_proven_idle_owned_orphans():
    proven = "hope_lab_chain_" + "1" * 32
    active = "hope_lab_chain_" + "2" * 32
    unknown = "hope_lab_chain_" + "3" * 32
    legacy = "hope_lab_chain_" + "4" * 32
    replaced = "hope_lab_chain_" + "5" * 32
    result = inventory_status([
        database("hope_research_fixture_control", owner="hope_synth_next_dbo", oid=1, size=16384),
        database(proven, oid=41),
        database(active, oid=42, connections=1),
        database(unknown, oid=43),
        database(legacy, oid=44),
        database(replaced, oid=55),
    ], {proven: 41, active: 42, legacy: None, replaced: 54})

    assert result["inventory_topology_valid"] is True
    assert result["control_database_count"] == 1
    assert result["temporary_name_count"] == 5
    assert result["confirmed_orphans"] == [proven]
    assert result["connected_temporary_names"] == [active]
    assert result["control_database_connections"] == 0
    assert result["name_correlated_orphan_candidates"] == [legacy]
    assert result["orphan_oid_mismatches"] == [replaced]
    assert result["unclassified_temporary_names"] == [active, unknown, legacy, replaced]
    assert result["database_bytes"] == 57344
    assert len(result["inventory_identity_sha256"]) == 64
    assert len(result["inventory_state_sha256"]) == 64


def test_failed_lifecycle_preserves_created_database_oid_evidence():
    name = "hope_lab_chain_" + "6" * 32
    invocation = "invocation-1"
    timestamp = str(10 * 300 * 1_000_000)
    entries = [
        {"MESSAGE": json.dumps({"lifecycle": "CREATED", "database": name, "oid": 77}),
         "_SYSTEMD_INVOCATION_ID": invocation, "__REALTIME_TIMESTAMP": timestamp},
        {"MESSAGE": json.dumps({"lifecycle": "CLEANUP_FAILED", "database": name}),
         "_SYSTEMD_INVOCATION_ID": invocation, "__REALTIME_TIMESTAMP": timestamp},
        {"MESSAGE": json.dumps(journal_event(state="FAILED", slot=10, code="TEST")),
         "_SYSTEMD_INVOCATION_ID": invocation, "__REALTIME_TIMESTAMP": timestamp},
    ]

    result = summarize(entries, 10, 10)

    assert result["tracked_interrupted_databases"] == [name]
    assert result["tracked_interrupted_database_oids"] == {name: 77}


def test_publication_is_bound_to_its_exact_lifecycle_event_counts():
    invocation = "runtime-invocation"
    timestamp = str(10 * 300 * 1_000_000)
    name = "hope_lab_chain_" + "9" * 32
    events = [
        {"lifecycle": "RESERVED", "database": name},
        {"lifecycle": "CREATED", "database": name, "oid": 77},
        {"lifecycle": "CLEANED", "database": name},
        journal_event(state="CURRENT", slot=10, publication_sha256="a" * 64),
    ]
    entries = [
        {"MESSAGE": json.dumps(event), "_SYSTEMD_INVOCATION_ID": invocation,
         "__REALTIME_TIMESTAMP": timestamp}
        for event in events
    ]

    result = summarize(entries, 10, 10)

    assert result["publication_invocations_by_slot"] == {"10": [invocation]}
    assert result["lifecycle_events_by_invocation"] == {
        invocation: {"RESERVED": 1, "CREATED": 1, "CLEANED": 1},
    }
    assert result["lifecycle_sequences_by_invocation"] == {
        invocation: {name: ["RESERVED", "CREATED", "CLEANED"]},
    }
    assert result["lifecycle_created_oids_by_invocation"] == {
        invocation: {name: 77},
    }
    assert result["lifecycle_at_publication_by_invocation"] == {
        invocation: [{
            "events": {"RESERVED": 1, "CREATED": 1, "CLEANED": 1},
            "sequences": {name: ["RESERVED", "CREATED", "CLEANED"]},
            "created_oids": {name: 77},
        }],
    }


def test_publication_snapshot_does_not_include_later_cleanup():
    invocation = "runtime-invocation"
    timestamp = str(10 * 300 * 1_000_000)
    name = "hope_lab_chain_" + "8" * 32
    events = [
        {"lifecycle": "RESERVED", "database": name},
        {"lifecycle": "CREATED", "database": name, "oid": 77},
        journal_event(state="CURRENT", slot=10, publication_sha256="a" * 64),
        {"lifecycle": "CLEANED", "database": name},
    ]
    entries = [
        {"MESSAGE": json.dumps(event), "_SYSTEMD_INVOCATION_ID": invocation,
         "__REALTIME_TIMESTAMP": timestamp}
        for event in events
    ]

    result = summarize(entries, 10, 10)

    assert result["lifecycle_events_by_invocation"][invocation]["CLEANED"] == 1
    snapshot = result["lifecycle_at_publication_by_invocation"][invocation][0]
    assert snapshot["events"] == {"RESERVED": 1, "CREATED": 1}
    assert snapshot["sequences"][name] == ["RESERVED", "CREATED"]
    assert snapshot["created_oids"] == {name: 77}


def test_unknown_lifecycle_event_cannot_hide_interrupted_creation():
    name = "hope_lab_chain_" + "a" * 32
    invocation = "runtime-invocation"
    timestamp = str(10 * 300 * 1_000_000)
    events = [
        {"lifecycle": "CREATED", "database": name, "oid": 77},
        {"lifecycle": "UNKNOWN", "database": name},
        journal_event(state="FAILED", slot=10, code="INTERRUPTED"),
    ]
    entries = [
        {"MESSAGE": json.dumps(event), "_SYSTEMD_INVOCATION_ID": invocation,
         "__REALTIME_TIMESTAMP": timestamp}
        for event in events
    ]

    result = summarize(entries, 10, 10)

    assert result["tracked_interrupted_databases"] == [name]
    assert result["tracked_interrupted_database_oids"] == {name: 77}
    assert result["lifecycle_events_observed"] == {"CREATED": 1}


def test_one_failed_invocation_retains_all_distinct_teardown_names():
    first = "hope_lab_chain_" + "1" * 32
    second = "hope_lab_chain_" + "2" * 32
    messages = [
        *(f'E   [SQL: DROP DATABASE "{name}" WITH (FORCE)]' for name in (first, first, second)),
        json.dumps(journal_event(state="FAILED", slot=10, code="RESEARCH_REFRESH_FAILED")),
    ]
    entries = [
        {"MESSAGE": message, "_SYSTEMD_INVOCATION_ID": "invocation", "__REALTIME_TIMESTAMP": "3000000000"}
        for message in messages
    ]
    summary = summarize(entries, 10, 10)
    assert summary["failed_invocations"] == 1
    assert summary["slots_without_success"] == [10]
    attempt = summary["failures"]["invocation"]
    assert attempt["failed_drop"] == second
    assert attempt["failed_drops"] == [first, second]
    legacy = summarize([*entries[:2], entries[-1]], 10, 10)["failures"]["invocation"]
    assert legacy["failed_drop"] == first
    assert "failed_drops" not in legacy
    assert failed_teardown_names([legacy]) == {first}
    inventory = inventory_status([
        database(runtime.CONTROL, owner="hope_synth_next_dbo", oid=1),
        database(first, oid=2),
        database(second, oid=3),
    ], dict.fromkeys(failed_teardown_names(summary["failures"].values())))
    assert inventory["name_correlated_orphan_candidates"] == [first, second]
    assert inventory["confirmed_orphans"] == []


def test_pytest_progress_preserves_interrupted_reservation_without_claiming_publication():
    name = "hope_lab_chain_" + "7" * 32
    entries = [
        {"MESSAGE": "." + json.dumps({"lifecycle": "RESERVED", "database": name}),
         "_SYSTEMD_INVOCATION_ID": "invocation", "__REALTIME_TIMESTAMP": "3000000000"},
        {"MESSAGE": "." + json.dumps({"state": "CURRENT", "slot": 10}),
         "_SYSTEMD_INVOCATION_ID": "invocation", "__REALTIME_TIMESTAMP": "3000000000"},
        {"MESSAGE": json.dumps(journal_event(
            state="FAILED", slot=10, code="INTERRUPTED"
        )),
         "_SYSTEMD_INVOCATION_ID": "invocation", "__REALTIME_TIMESTAMP": "3000000000"},
    ]

    result = summarize(entries, 10, 10)

    assert result["tracked_interrupted_databases"] == [name]
    assert result["tracked_interrupted_database_oids"] == {}
    assert result["successful_slots"] == 0


@pytest.mark.parametrize(
    "catalog,field,value",
    [
        ([], "control_database_count", 0),
        ([database("hope_research_fixture_control", owner="hope_synth_next_runner")],
         "wrong_owner_database_names", ["hope_research_fixture_control"]),
        ([database("hope_research_fixture_control", owner="hope_synth_next_dbo"), database("hope_unexpected")],
         "unexpected_database_names", ["hope_unexpected"]),
        ([database("hope_research_fixture_control", owner="hope_synth_next_dbo"), database("unexpected_fixture")],
         "unexpected_database_names", ["unexpected_fixture"]),
        ([database("hope_research_fixture_control", owner="hope_synth_next_dbo"), {"name": "hope_bad"}],
         "invalid_inventory_rows", [1]),
        ([database("hope_research_fixture_control", owner="hope_synth_next_dbo"),
          database("hope_lab_chain_" + "f" * 32),
          database("hope_lab_chain_" + "f" * 32)],
         "duplicate_database_names", ["hope_lab_chain_" + "f" * 32]),
    ],
)
def test_inventory_topology_anomalies_fail_closed(catalog, field, value):
    result = inventory_status(catalog, {})

    assert result["inventory_topology_valid"] is False
    assert result[field] == value


def test_inventory_digests_are_order_independent_but_state_sensitive():
    control = database("hope_research_fixture_control", owner="hope_synth_next_dbo")
    temporary = database("hope_lab_chain_" + "a" * 32)
    forward = inventory_status([control, temporary], {})
    reverse = inventory_status([temporary, control], {})
    changed = inventory_status([control, {**temporary, "bytes": 16384}], {})
    replaced = inventory_status([control, {**temporary, "oid": 11}], {})

    assert forward["inventory_identity_sha256"] == reverse["inventory_identity_sha256"]
    assert forward["inventory_state_sha256"] == reverse["inventory_state_sha256"]
    assert forward["inventory_identity_sha256"] == changed["inventory_identity_sha256"]
    assert forward["inventory_state_sha256"] != changed["inventory_state_sha256"]
    assert forward["inventory_identity_sha256"] != replaced["inventory_identity_sha256"]


def test_inventory_baseline_requires_exact_canonical_identity_digest():
    digest = "a" * 64

    assert inventory_baseline_status({"inventory_identity_sha256": digest}, digest) == {
        "baseline_inventory_identity_sha256": digest,
        "inventory_identity_matches_baseline": True,
    }
    assert inventory_baseline_status({"inventory_identity_sha256": digest}, "b" * 64)[
        "inventory_identity_matches_baseline"
    ] is False
    assert inventory_baseline_status({"inventory_identity_sha256": digest}, "A" * 64) == {
        "baseline_inventory_identity_sha256": None,
        "inventory_identity_matches_baseline": False,
    }


def acceptable_runtime():
    publication_sha256 = f"{387:064x}"
    return {
        "first_slot": 100,
        "last_due_slot": 387,
        "scheduled_slots": 288,
        "successful_slots": 288,
        "slots_without_success": [],
        "failed_invocations": 0,
        "unaccounted_slots": [],
        "duplicate_publications": 0,
        "reused_publication_invocations": {},
        "untrusted_runtime_events": [],
        "invalid_journal_lines": [],
        "invalid_journal_timestamps": [],
        "invalid_publication_events": [],
        "publication_slot_mismatches": [],
        "overlap_refusals": 0,
        "failures_in_unsettled_slots": {},
        "publication": {
            "state": "CURRENT", "slot": 387, "integrity_valid": True,
            "age_seconds": 30, "publication_sha256": publication_sha256,
        },
        "publication_sha256_by_slot": {
            str(slot): [f"{slot:064x}"] for slot in range(100, 388)
        },
        "publication_invocations_by_slot": {
            str(slot): [f"runtime-{slot}"] for slot in range(100, 388)
        },
        "lifecycle_events_by_invocation": {
            f"runtime-{slot}": {"RESERVED": 6, "CREATED": 6, "CLEANED": 6}
            for slot in range(100, 388)
        },
        "lifecycle_sequences_by_invocation": {
            f"runtime-{slot}": {
                "hope_lab_chain_" + f"{slot:028x}{case:04x}": [
                    "RESERVED", "CREATED", "CLEANED",
                ]
                for case in range(6)
            }
            for slot in range(100, 388)
        },
        "lifecycle_created_oids_by_invocation": {
            f"runtime-{slot}": {
                "hope_lab_chain_" + f"{slot:028x}{case:04x}": slot * 10 + case + 1
                for case in range(6)
            }
            for slot in range(100, 388)
        },
        "lifecycle_at_publication_by_invocation": {
            f"runtime-{slot}": [{
                "events": {"RESERVED": 6, "CREATED": 6, "CLEANED": 6},
                "sequences": {
                    "hope_lab_chain_" + f"{slot:028x}{case:04x}": [
                        "RESERVED", "CREATED", "CLEANED",
                    ]
                    for case in range(6)
                },
                "created_oids": {
                    "hope_lab_chain_" + f"{slot:028x}{case:04x}": slot * 10 + case + 1
                    for case in range(6)
                },
            }]
            for slot in range(100, 388)
        },
        "database_growth_bytes": 0,
        "disk_growth_kib": 0,
        "inventory_topology_valid": True,
        "inventory_identity_matches_baseline": True,
        "inventory_row_count": 1,
        "control_database_count": 1,
        "control_database_connections": 0,
        "temporary_name_count": 0,
        "confirmed_orphans": [],
        "name_correlated_orphan_candidates": [],
        "orphan_oid_mismatches": [],
        "unclassified_temporary_names": [],
        "connected_temporary_names": [],
        "unexpected_database_names": [],
        "wrong_owner_database_names": [],
        "duplicate_database_names": [],
        "timer": {"ActiveState": "active", "SubState": "waiting", "UnitFileState": "enabled"},
    }


def test_complete_clean_window_passes_only_synthetic_runtime_acceptance():
    result = runtime_acceptance(acceptable_runtime())

    assert result["status"] == "PASS"
    assert result["failed_checks"] == []
    assert all(result["checks"].values())
    assert result["scope"] == "SYNTHETIC_RUNTIME_ONLY"
    assert result["authorizes_paper"] is result["authorizes_live"] is False


@pytest.mark.parametrize(
    "mutate,failed",
    [
        (lambda value: value.update(successful_slots=287, slots_without_success=[1]),
         "every_slot_published_once"),
        (lambda value: value["publication"].update(age_seconds=391), "fresh_publication"),
        (lambda value: value.update(temporary_name_count=1, inventory_row_count=2,
                                    unclassified_temporary_names=["hope_lab_chain_" + "7" * 32]),
         "clean_single_control_database"),
        (lambda value: value.update(name_correlated_orphan_candidates=["hope_lab_chain_" + "8" * 32]),
         "no_orphan_candidates"),
        (lambda value: value.update(inventory_identity_matches_baseline=False),
         "inventory_identity_unchanged"),
        (lambda value: value.update(control_database_connections=1),
         "control_database_quiescent"),
        (lambda value: value.update(invalid_publication_events=[{"slot_type": "bool"}]),
         "no_invalid_publication_events"),
        (lambda value: value.update(reused_publication_invocations={
            "reused-runtime": [100, 101],
        }), "one_publication_slot_per_invocation"),
        (lambda value: value.update(untrusted_runtime_events=[{
            "state": "CURRENT", "observed_slot": 100,
        }]), "trusted_runtime_event_provenance"),
        (lambda value: value.update(invalid_journal_lines=[2]),
         "valid_journal_json_lines"),
        (lambda value: value.update(invalid_journal_timestamps=[{
            "timestamp_type": "str",
        }]), "valid_journal_timestamps"),
        (lambda value: value.update(publication_slot_mismatches=[{
            "publication_slot": 100, "observed_slot": 101,
        }]), "publication_slots_match_journal"),
        (lambda value: value["lifecycle_events_by_invocation"]["runtime-100"].update(
            CLEANED=5
        ), "every_publication_has_clean_lifecycle"),
        (lambda value: value["timer"].update(UnitFileState="disabled"),
         "timer_active_waiting_enabled"),
    ],
)
def test_runtime_acceptance_fails_closed_on_observation_gap(mutate, failed):
    report = acceptable_runtime()
    mutate(report)

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert failed in result["failed_checks"]
    assert result["authorizes_paper"] is result["authorizes_live"] is False


@pytest.mark.parametrize(
    "field,value,failed",
    [
        ("failed_invocations", False, "no_failed_invocations"),
        ("duplicate_publications", False, "no_duplicate_publications"),
        ("overlap_refusals", False, "no_overlap_refusals"),
        ("inventory_row_count", True, "clean_single_control_database"),
        ("control_database_count", True, "clean_single_control_database"),
        ("temporary_name_count", False, "clean_single_control_database"),
        ("control_database_connections", False, "control_database_quiescent"),
    ],
)
def test_runtime_acceptance_rejects_boolean_count_evidence(field, value, failed):
    report = acceptable_runtime()
    report[field] = value

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert failed in result["failed_checks"]
    assert result["authorizes_paper"] is result["authorizes_live"] is False


def test_control_database_session_cannot_pass_clean_runtime_acceptance():
    report = acceptable_runtime()
    inventory = inventory_status([
        database(
            "hope_research_fixture_control",
            owner="hope_synth_next_dbo",
            oid=16386,
            connections=1,
        )
    ], {})
    report.update(inventory, inventory_identity_matches_baseline=True)

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert result["checks"]["clean_single_control_database"] is True
    assert result["checks"]["control_database_quiescent"] is False


def test_runtime_acceptance_rejects_missing_or_malformed_evidence():
    result = runtime_acceptance({})

    assert result["status"] == "FAIL_CLOSED"
    assert not any(result["checks"].values())


@pytest.mark.parametrize("journal", [None, [], {}, {"387": []}, {"387": ["b" * 64]}])
def test_acceptance_requires_one_digest_for_every_scheduled_publication(journal):
    report = acceptable_runtime()
    if journal is None:
        del report["publication_sha256_by_slot"]
    else:
        report["publication_sha256_by_slot"] = journal

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_slot_has_publication_digest" in result["failed_checks"]


def test_acceptance_binds_final_publication_bytes_to_final_journal_event():
    report = acceptable_runtime()
    report["publication_sha256_by_slot"]["387"] = ["b" * 64]

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "final_publication_journal_bound" in result["failed_checks"]


def test_acceptance_rejects_publication_digest_reuse_across_slots():
    report = acceptable_runtime()
    report["publication_sha256_by_slot"]["101"] = [
        report["publication_sha256_by_slot"]["100"][0]
    ]

    result = runtime_acceptance(report)

    assert result["checks"]["every_slot_has_publication_digest"] is True
    assert result["status"] == "FAIL_CLOSED"
    assert "unique_publication_digest_per_slot" in result["failed_checks"]


def test_acceptance_derives_publication_invocation_uniqueness_from_slot_map():
    report = acceptable_runtime()
    report["publication_invocations_by_slot"]["101"] = ["runtime-100"]
    del report["lifecycle_at_publication_by_invocation"]["runtime-101"]

    result = runtime_acceptance(report)

    assert result["checks"]["one_publication_slot_per_invocation"] is True
    assert result["checks"]["every_publication_has_clean_lifecycle"] is True
    assert result["status"] == "FAIL_CLOSED"
    assert "unique_publication_invocation_per_slot" in result["failed_checks"]


def test_acceptance_rejects_lifecycle_evidence_unbound_to_a_publication():
    report = acceptable_runtime()
    report["lifecycle_events_by_invocation"]["unbound-runtime"] = {
        "RESERVED": 1,
    }
    report["lifecycle_sequences_by_invocation"]["unbound-runtime"] = {
        "hope_lab_chain_" + "f" * 32: ["RESERVED"],
    }
    report["lifecycle_created_oids_by_invocation"]["unbound-runtime"] = {}

    result = runtime_acceptance(report)

    assert result["checks"]["every_publication_has_clean_lifecycle"] is True
    assert result["status"] == "FAIL_CLOSED"
    assert "no_unbound_lifecycle_invocations" in result["failed_checks"]


def test_acceptance_rejects_cleanup_failure_even_after_six_cleanups():
    report = acceptable_runtime()
    report["lifecycle_events_by_invocation"]["runtime-100"]["CLEANUP_FAILED"] = 1

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_publication_has_clean_lifecycle" in result["failed_checks"]


def test_acceptance_requires_six_distinct_ordered_database_lifecycles():
    report = acceptable_runtime()
    sequences = report["lifecycle_sequences_by_invocation"]["runtime-100"]
    sequences.pop(next(iter(sequences)))

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_publication_has_clean_lifecycle" in result["failed_checks"]


def test_acceptance_rejects_cleanup_recorded_only_after_publication():
    report = acceptable_runtime()
    snapshot = report["lifecycle_at_publication_by_invocation"]["runtime-100"][0]
    snapshot["events"]["CLEANED"] = 5

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_publication_has_clean_lifecycle" in result["failed_checks"]


@pytest.mark.parametrize("mutation", [
    lambda oids: oids.pop(next(iter(oids))),
    lambda oids: oids.update({next(iter(oids)): True}),
    lambda oids: oids.update({list(oids)[1]: oids[list(oids)[0]]}),
])
def test_acceptance_requires_six_distinct_positive_created_oids(mutation):
    report = acceptable_runtime()
    oids = report["lifecycle_created_oids_by_invocation"]["runtime-100"]
    mutation(oids)

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_publication_has_clean_lifecycle" in result["failed_checks"]


def test_acceptance_requires_created_oids_before_publication():
    report = acceptable_runtime()
    snapshot = report["lifecycle_at_publication_by_invocation"]["runtime-100"][0]
    snapshot["created_oids"].pop(next(iter(snapshot["created_oids"])))

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_publication_has_clean_lifecycle" in result["failed_checks"]


@pytest.mark.parametrize("reuse", ["database", "oid"])
def test_acceptance_rejects_database_identity_reuse_across_slots(reuse):
    report = acceptable_runtime()
    first = report["lifecycle_at_publication_by_invocation"]["runtime-100"][0]
    second = report["lifecycle_at_publication_by_invocation"]["runtime-101"][0]
    first_database, first_oid = next(iter(first["created_oids"].items()))
    second_database = next(iter(second["created_oids"]))

    if reuse == "database":
        second_actions = second["sequences"].pop(second_database)
        second_oid = second["created_oids"].pop(second_database)
        second["sequences"][first_database] = second_actions
        second["created_oids"][first_database] = second_oid
        final_actions = report["lifecycle_sequences_by_invocation"]["runtime-101"].pop(
            second_database
        )
        final_oid = report["lifecycle_created_oids_by_invocation"]["runtime-101"].pop(
            second_database
        )
        report["lifecycle_sequences_by_invocation"]["runtime-101"][first_database] = (
            final_actions
        )
        report["lifecycle_created_oids_by_invocation"]["runtime-101"][first_database] = (
            final_oid
        )
    else:
        second["created_oids"][second_database] = first_oid
        report["lifecycle_created_oids_by_invocation"]["runtime-101"][second_database] = (
            first_oid
        )

    result = runtime_acceptance(report)

    assert result["checks"]["every_publication_has_clean_lifecycle"] is True
    assert result["status"] == "FAIL_CLOSED"
    assert "unique_database_identities_across_window" in result["failed_checks"]


def test_acceptance_fails_closed_on_unhashable_database_oid_evidence():
    report = acceptable_runtime()
    snapshot = report["lifecycle_at_publication_by_invocation"]["runtime-100"][0]
    database = next(iter(snapshot["created_oids"]))
    snapshot["created_oids"][database] = []

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "every_publication_has_clean_lifecycle" in result["failed_checks"]
    assert "unique_database_identities_across_window" in result["failed_checks"]


@pytest.mark.parametrize("field,check", [
    ("database_growth_bytes", "no_database_growth"),
    ("disk_growth_kib", "no_cluster_disk_growth"),
])
@pytest.mark.parametrize("value", [1, 1073741824, None, False, "0"])
def test_acceptance_rejects_missing_or_positive_growth_evidence(field, check, value):
    report = acceptable_runtime()
    if value is None:
        del report[field]
    else:
        report[field] = value

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert check in result["failed_checks"]

@pytest.mark.skipif(sys.platform != "linux", reason="GNU du runs on the Linux operator target")
def test_cluster_storage_reports_wal_and_root_in_one_traversal(tmp_path):
    (tmp_path / "pg_wal").mkdir()
    (tmp_path / "base").mkdir()
    (tmp_path / "pg_wal" / "segment").write_bytes(b"x" * 16384)
    (tmp_path / "base" / "relation").write_bytes(b"x" * 8192)
    (tmp_path / "PG_VERSION").write_text("16")

    total, components, overhead = cluster_storage(tmp_path)

    assert set(components) == {"base", "pg_wal"}
    assert components["pg_wal"] >= 16
    assert total == sum(components.values()) + overhead
    assert overhead >= 0


@pytest.mark.parametrize("slot", [None, True, 386, 388, 999])
def test_acceptance_rejects_nonterminal_publication(slot):
    report = acceptable_runtime()
    report["publication"]["slot"] = slot

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "current_authenticated_publication" in result["failed_checks"]


@pytest.mark.parametrize("first,last", [(None, 387), (True, 288), (100, None), (100, 388)])
def test_acceptance_requires_exact_window_boundaries(first, last):
    report = acceptable_runtime()
    report.update(first_slot=first, last_due_slot=last)

    result = runtime_acceptance(report)

    assert result["status"] == "FAIL_CLOSED"
    assert "full_24_hour_window" in result["failed_checks"]
