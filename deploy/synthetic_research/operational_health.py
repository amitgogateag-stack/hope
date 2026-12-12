"""Operator-side read-only report for the dedicated synthetic service."""

import argparse
from collections import Counter, defaultdict
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runtime import LIMIT, RUNTIME_EVENT, SOURCE, TESTED, trusted_file

UNIT = "hope-synthetic-research-next-refresh.service"
PUBLICATION_PATH = Path("/var/lib/hope-synth-runtime-next/current.json")
CONTROL = "hope_research_fixture_control"
DROP_ERROR = re.compile(r'^E\s+\[SQL: DROP DATABASE "(hope_lab_chain_[0-9a-f]{32})" WITH \(FORCE\)\]$')
RECEIPTS = {
    f"SYNTHETIC_LAB_{market}_{scenario}.json"
    for market in ("INDIA", "USA")
    for scenario in ("FILLED", "NO_TRADE", "RISK_BLOCKED")
}
TEMPORARY_DATABASE = re.compile(r"hope_lab_chain_[0-9a-f]{32}")
RUNNER = "hope_synth_next_runner"
CONTROL_OWNER = "hope_synth_next_dbo"
ACCEPTANCE_SLOTS = 288
MAX_PUBLICATION_AGE_SECONDS = 390
RESOURCE_ACCOUNTING_MESSAGE = "ae8f7b866b0347b9af31fe1c80b127c0"
RESOURCE_FIELDS = {"cpu_nanoseconds": "CPU_USAGE_NSEC", "memory_peak_bytes": "MEMORY_PEAK"}
LIFECYCLE_EVENTS = frozenset({
    "RESERVED", "CREATED", "CLEANED", "CLEANUP_FAILED", "RECOVERED",
})


def command(*args):
    return subprocess.check_output(args, text=True, timeout=30)


def parse_journal_rows(raw):
    """Decode journal JSON lines without hiding malformed source evidence."""
    entries = []
    invalid_lines = []
    for line_number, line in enumerate(raw.splitlines(), 1):
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            row = None
        if type(row) is not dict:
            invalid_lines.append(line_number)
            continue
        entries.append(row)
    return entries, invalid_lines


def summarize(entries, first, last):
    published = Counter()
    publication_digests = {}
    publication_slots_by_invocation = defaultdict(set)
    publication_invocations_by_slot = defaultdict(list)
    latest = None
    lifecycle = Counter()
    lifecycle_by_invocation = defaultdict(Counter)
    lifecycle_sequences_by_invocation = defaultdict(lambda: defaultdict(list))
    lifecycle_at_publication_by_invocation = defaultdict(list)
    lifecycle_by_database = {}
    created_oids = {}
    created_oids_by_invocation = defaultdict(dict)
    invocations = {}
    overlap = 0
    invalid_publications = []
    publication_slot_mismatches = []
    untrusted_runtime_events = []
    invalid_journal_timestamps = []
    for row in entries:
        message = row.get("MESSAGE")
        trusted_invocation = row.get("_SYSTEMD_INVOCATION_ID")
        if not isinstance(trusted_invocation, str) or not trusted_invocation:
            trusted_invocation = None
        manager_invocation = row.get("INVOCATION_ID")
        if (
            not isinstance(manager_invocation, str) or not manager_invocation
            or row.get("_PID") != "1" or row.get("UNIT") != UNIT
        ):
            manager_invocation = None
        if not isinstance(message, str):
            continue
        stamp = row.get("__REALTIME_TIMESTAMP")
        if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{1,20}", stamp):
            invalid_journal_timestamps.append({
                "timestamp_type": type(stamp).__name__,
            })
            continue
        at = int(stamp) // 1_000_000
        if not first <= at // 300 <= last:
            continue
        prefixed = message.startswith(".{")
        try:
            event = json.loads(message[1:] if prefixed else message)
        except ValueError:
            event = None
        if prefixed:
            # pytest can concatenate a progress dot with a fixture lifecycle line.
            if not isinstance(event, dict) or event.get("lifecycle") not in {
                "RESERVED", "CREATED", "CLEANED", "CLEANUP_FAILED", "RECOVERED",
            } or "state" in event:
                event = None
        runtime_event = (
            isinstance(event, dict) and event.get("runtime_event") == RUNTIME_EVENT
        )
        if runtime_event and trusted_invocation is None:
            untrusted_runtime_events.append({
                "state": event.get("state"),
                "observed_slot": at // 300,
            })
        if trusted_invocation is not None:
            invocation = trusted_invocation
            attempt = invocations.setdefault(invocation, {})
        else:
            invocation = None
            attempt = None
        if isinstance(event, dict) and invocation is not None:
            slot = event.get("slot")
            observed_slot = at // 300
            state = event.get("state")
            if runtime_event and state == "CURRENT":
                if type(slot) is not int:
                    invalid_publications.append({
                        "invocation": invocation,
                        "slot_type": type(slot).__name__,
                        "observed_slot": observed_slot,
                    })
                elif slot != observed_slot:
                    publication_slot_mismatches.append({
                        "invocation": invocation,
                        "publication_slot": slot,
                        "observed_slot": observed_slot,
                    })
                elif first <= slot <= last:
                    published[slot] += 1
                    publication_slots_by_invocation[invocation].add(slot)
                    publication_invocations_by_slot[slot].append(invocation)
                    lifecycle_at_publication_by_invocation[invocation].append({
                        "events": dict(lifecycle_by_invocation[invocation]),
                        "sequences": {
                            database: list(actions)
                            for database, actions
                            in lifecycle_sequences_by_invocation[invocation].items()
                        },
                        "created_oids": dict(created_oids_by_invocation[invocation]),
                    })
                    digest = event.get("publication_sha256")
                    if type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest):
                        publication_digests.setdefault(slot, []).append(digest)
                    latest = max(latest or at, at)
            if runtime_event and state == "FAILED" and type(slot) is int:
                attempt.update(slot=slot, reason=event.get("code"), stage=event.get("stage"))
            if runtime_event and state == "BUSY":
                overlap += 1
            action = event.get("lifecycle")
            if action in LIFECYCLE_EVENTS:
                lifecycle[action] += 1
                lifecycle_by_invocation[invocation][action] += 1
            database = event.get("database")
            if action in LIFECYCLE_EVENTS and isinstance(database, str):
                lifecycle_sequences_by_invocation[invocation][database].append(action)
                lifecycle_by_database[database] = {"event": action, "invocation": invocation}
                oid = event.get("oid")
                if action == "CREATED" and type(oid) is int and oid > 0:
                    created_oids[(invocation, database)] = oid
                    created_oids_by_invocation[invocation][database] = oid
        db = DROP_ERROR.fullmatch(message) if attempt is not None else None
        if db and attempt is not None:
            attempt.setdefault("failed_drops", []).append(db.group(1))
        if attempt is not None and "permission denied to terminate process" in message:
            attempt["database_error"] = "permission_denied_to_terminate_process"
        if manager_invocation is not None and "Failed with result '" in message:
            attempt = invocations.setdefault(manager_invocation, {})
            attempt.setdefault("slot", at // 300)
            attempt.setdefault("reason", message.split("Failed with result '", 1)[1].split("'", 1)[0])
    failed = {key: value for key, value in invocations.items() if value.get("reason")}
    for attempt in failed.values():
        drops = attempt.pop("failed_drops", ())
        if drops:
            attempt["failed_drop"] = drops[-1]
            attempt["stage"] = "database_teardown"
            distinct = list(dict.fromkeys(drops))
            if len(distinct) > 1:
                attempt["failed_drops"] = distinct
    missing = set(range(first, last + 1)) - published.keys()
    failures_by_slot = {attempt["slot"] for attempt in failed.values()}
    streak = 0
    for slot in range(last, first - 1, -1):
        if slot not in missing or slot not in failures_by_slot:
            break
        streak += 1
    return {
        "first_slot": first, "last_due_slot": last, "scheduled_slots": max(last - first + 1, 0),
        "successful_slots": len(published), "failed_invocations": len(failed),
        "consecutive_failed_due_slots": streak, "last_success_epoch": latest,
        "slots_without_success": sorted(missing),
        "unaccounted_slots": sorted(missing - failures_by_slot),
        "duplicate_publications": sum(count - 1 for count in published.values()),
        "publication_sha256_by_slot": {
            str(slot): digests for slot, digests in sorted(publication_digests.items())
        },
        "publication_invocations_by_slot": {
            str(slot): invocations
            for slot, invocations in sorted(publication_invocations_by_slot.items())
        },
        "lifecycle_events_by_invocation": {
            invocation: dict(counts)
            for invocation, counts in sorted(lifecycle_by_invocation.items())
        },
        "lifecycle_sequences_by_invocation": {
            invocation: {
                database: actions
                for database, actions in sorted(sequences.items())
            }
            for invocation, sequences in sorted(lifecycle_sequences_by_invocation.items())
        },
        "lifecycle_created_oids_by_invocation": {
            invocation: dict(sorted(oids.items()))
            for invocation, oids in sorted(created_oids_by_invocation.items())
        },
        "lifecycle_at_publication_by_invocation": {
            invocation: snapshots
            for invocation, snapshots
            in sorted(lifecycle_at_publication_by_invocation.items())
        },
        "reused_publication_invocations": {
            invocation: sorted(slots)
            for invocation, slots in sorted(publication_slots_by_invocation.items())
            if len(slots) > 1
        },
        "invalid_publication_events": invalid_publications,
        "publication_slot_mismatches": publication_slot_mismatches,
        "untrusted_runtime_events": untrusted_runtime_events,
        "invalid_journal_timestamps": invalid_journal_timestamps,
        "overlap_refusals": overlap, "failures": failed,
        "lifecycle_events_observed": dict(lifecycle),
        "tracked_interrupted_databases": sorted(
            name for name, last_event in lifecycle_by_database.items()
            if last_event["invocation"] in failed
            and last_event["event"] in {"RESERVED", "CREATED", "CLEANUP_FAILED"}
        ),
        "tracked_interrupted_database_oids": {
            name: created_oids[(last_event["invocation"], name)]
            for name, last_event in sorted(lifecycle_by_database.items())
            if last_event["invocation"] in failed
            and last_event["event"] in {"CREATED", "CLEANUP_FAILED"}
            and (last_event["invocation"], name) in created_oids
        },
    }


def failed_teardown_names(attempts):
    """Return all legacy name evidence, with support for single-name reports."""
    return {
        name for attempt in attempts
        for name in attempt.get("failed_drops", (attempt.get("failed_drop"),))
        if type(name) is str
    }


def refresh_resource_accounting(entries, first, last):
    """Report resources charged to this unit from matching systemd completion records."""
    publications = defaultdict(list)
    accounting = defaultdict(list)
    for row in entries:
        stamp = row.get("__REALTIME_TIMESTAMP")
        if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{1,20}", stamp):
            continue
        instant = int(stamp)
        slot = instant // 300_000_000
        if not first <= slot <= last:
            continue
        if (row.get("_PID") == "1" and row.get("UNIT") == UNIT
                and row.get("MESSAGE_ID") == RESOURCE_ACCOUNTING_MESSAGE):
            invocation = row.get("INVOCATION_ID")
            if isinstance(invocation, str) and invocation:
                accounting[invocation].append((instant, row))
            continue
        invocation = row.get("_SYSTEMD_INVOCATION_ID")
        message = row.get("MESSAGE")
        if not isinstance(invocation, str) or not invocation or not isinstance(message, str):
            continue
        try:
            event = json.loads(message)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("runtime_event") == RUNTIME_EVENT
                and event.get("state") == "CURRENT" and type(event.get("slot")) is int
                and event["slot"] == slot):
            publications[slot].append((invocation, instant))

    measurements = {name: {} for name in RESOURCE_FIELDS}
    for slot, observations in sorted(publications.items()):
        if len(observations) != 1:
            continue
        invocation, published_at = observations[0]
        samples = accounting[invocation]
        if len(samples) != 1:
            continue
        accounted_at, resource_row = samples[0]
        if not published_at <= accounted_at < (slot + 1) * 300_000_000:
            continue
        for name, field in RESOURCE_FIELDS.items():
            value = resource_row.get(field)
            if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
                measurements[name][slot] = int(value)
    return {
        "successful_slots": len(publications),
        **{
            name: {
                "measured_slots": len(values),
                "unmeasured_slots": sorted(publications.keys() - values.keys()),
                "by_slot": {str(slot): value for slot, value in values.items()},
            }
            for name, values in measurements.items()
        },
    }


def publication_status(publication, now, publication_bytes=None):
    """Authenticate the complete browser publication without trusting its fields."""
    if type(publication) is not dict:
        publication = {}
    publication_sha256 = (
        hashlib.sha256(publication_bytes).hexdigest()
        if type(publication_bytes) is bytes and publication_bytes else None
    )
    result = {
        key: publication.get(key) for key in ("state", "slot", "source", "tested")
    }
    evidence = publication.get("evidence")
    evidence_sha = publication.get("sha256")
    metrics = publication.get("metrics")
    metrics_sha = publication.get("metrics_sha256")
    evidence_valid = (
        type(evidence) is str
        and type(evidence_sha) is str
        and re.fullmatch(r"[0-9a-f]{64}", evidence_sha) is not None
        and hashlib.sha256(evidence.encode()).hexdigest() == evidence_sha
    )
    metrics_valid = (
        type(metrics) is str
        and type(metrics_sha) is str
        and re.fullmatch(r"[0-9a-f]{64}", metrics_sha) is not None
        and hashlib.sha256(metrics.encode()).hexdigest() == metrics_sha
    )
    try:
        metrics_document = json.loads(metrics) if type(metrics) is str else None
    except ValueError:
        metrics_document = None
    metrics_bound = (
        type(metrics_document) is dict
        and metrics_document.get("evidence_sha256") == evidence_sha
        and type(metrics_document.get("cases")) is dict
        and set(metrics_document["cases"]) == RECEIPTS
    )
    def canonical_utc_epoch(value):
        if type(value) is not str:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        # The runtime emits one canonical wire format. Reject naive timestamps,
        # alternate offsets and equivalent-but-different encodings (for example
        # ``Z``) so a publication cannot exploit local-time interpretation.
        if parsed.tzinfo is not UTC or parsed.isoformat() != value:
            return None
        return parsed.timestamp()

    started_epoch = canonical_utc_epoch(publication.get("research_started_at"))
    finished_epoch = canonical_utc_epoch(publication.get("research_finished_at"))
    time_valid = (
        started_epoch is not None
        and finished_epoch is not None
        and 0 <= started_epoch <= finished_epoch <= now
    )
    slot = publication.get("slot")
    slot_time_valid = (
        time_valid
        and type(slot) is int
        and slot >= 0
        and int(started_epoch) // 300 == slot
    )
    identity_valid = (
        publication.get("source") == SOURCE
        and publication.get("tested") == TESTED
        and publication.get("state") in {"CURRENT", "FAILED"}
        and type(slot) is int
        and slot >= 0
    )
    integrity_valid = all(
        (
            evidence_valid, metrics_valid, metrics_bound, time_valid,
            slot_time_valid, identity_valid,
        )
    )
    result.update(
        age_seconds=round(now - finished_epoch) if time_valid else None,
        evidence_digest_valid=evidence_valid,
        metrics_digest_valid=metrics_valid,
        metrics_bound=metrics_bound,
        identity_valid=identity_valid,
        time_valid=time_valid,
        slot_time_valid=slot_time_valid,
        publication_sha256=publication_sha256,
        integrity_valid=integrity_valid,
        # Retain the original field name, but make it represent the complete
        # publication rather than an evidence-only false positive.
        digest_valid=integrity_valid,
    )
    return result


def inventory_status(catalog, proven):
    """Classify the dedicated cluster inventory without authorizing mutation."""
    normalized = []
    invalid_rows = []
    for index, row in enumerate(catalog if type(catalog) is list else []):
        valid = (
            type(row) is dict
            and type(row.get("name")) is str
            and type(row.get("owner")) is str
            and type(row.get("oid")) is int
            and not isinstance(row.get("oid"), bool)
            and row["oid"] > 0
            and type(row.get("bytes")) is int
            and not isinstance(row.get("bytes"), bool)
            and row["bytes"] >= 0
            and type(row.get("connections")) is int
            and not isinstance(row.get("connections"), bool)
            and row["connections"] >= 0
        )
        if not valid:
            invalid_rows.append(index)
            continue
        normalized.append({
            "name": row["name"], "owner": row["owner"], "oid": row["oid"],
            "bytes": row["bytes"], "connections": row["connections"],
        })
    normalized.sort(key=lambda row: row["name"])
    name_counts = Counter(row["name"] for row in normalized)
    duplicate_names = sorted(name for name, count in name_counts.items() if count > 1)
    controls = [row for row in normalized if row["name"] == CONTROL]
    temporary = [row for row in normalized if TEMPORARY_DATABASE.fullmatch(row["name"])]
    expected_names = {CONTROL, *(row["name"] for row in temporary)}
    unexpected = [row["name"] for row in normalized if row["name"] not in expected_names]
    wrong_owner = [
        row["name"] for row in normalized
        if row["name"] in expected_names
        and row["owner"] != (CONTROL_OWNER if row["name"] == CONTROL else RUNNER)
    ]
    connected = [row["name"] for row in temporary if row["connections"]]
    correlated = [
        row["name"] for row in temporary
        if row["name"] in proven and row["owner"] == RUNNER and row["connections"] == 0
    ]
    confirmed = [
        row["name"] for row in temporary
        if row["name"] in correlated and type(proven[row["name"]]) is int
        and row["oid"] == proven[row["name"]]
    ]
    name_only = [
        row["name"] for row in temporary
        if row["name"] in correlated and proven[row["name"]] is None
    ]
    oid_mismatches = [
        row["name"] for row in temporary
        if row["name"] in correlated and type(proven[row["name"]]) is int
        and row["oid"] != proven[row["name"]]
    ]
    identity = json.dumps(
        [{"name": row["name"], "owner": row["owner"], "oid": row["oid"]}
         for row in normalized],
        sort_keys=True, separators=(",", ":"),
    )
    state = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return {
        "inventory": normalized,
        "inventory_row_count": len(normalized),
        "inventory_identity_sha256": hashlib.sha256(identity.encode()).hexdigest(),
        "inventory_state_sha256": hashlib.sha256(state.encode()).hexdigest(),
        "inventory_topology_valid": (
            type(catalog) is list and not invalid_rows and len(controls) == 1
            and controls[0]["owner"] == CONTROL_OWNER and not duplicate_names
            and not unexpected and not wrong_owner
        ),
        "invalid_inventory_rows": invalid_rows,
        "duplicate_database_names": duplicate_names,
        "control_database_count": len(controls),
        "control_database_connections": (
            controls[0]["connections"] if len(controls) == 1 else None
        ),
        "temporary_name_count": len(temporary),
        "confirmed_orphan_count": len(confirmed),
        "confirmed_orphans": confirmed,
        "name_correlated_orphan_candidates": name_only,
        "orphan_oid_mismatches": oid_mismatches,
        "unclassified_temporary_names": [
            row["name"] for row in temporary if row["name"] not in confirmed
        ],
        "connected_temporary_names": connected,
        "unexpected_database_names": unexpected,
        "wrong_owner_database_names": wrong_owner,
        "database_bytes": sum(row["bytes"] for row in normalized),
    }


def inventory_baseline_status(inventory, baseline):
    """Bind acceptance to the exact database identities seen at window start."""
    current = inventory.get("inventory_identity_sha256") if type(inventory) is dict else None
    baseline_valid = (
        type(baseline) is str
        and re.fullmatch(r"[0-9a-f]{64}", baseline) is not None
    )
    return {
        "baseline_inventory_identity_sha256": baseline if baseline_valid else None,
        "inventory_identity_matches_baseline": (
            baseline_valid and type(current) is str and current == baseline
        ),
    }


def runtime_acceptance(report):
    """Fail-closed 24-hour acceptance for the isolated synthetic runtime only."""
    publication = report.get("publication")
    if type(publication) is not dict:
        publication = {}
    timer = report.get("timer")
    if type(timer) is not dict:
        timer = {}
    first_slot = report.get("first_slot")
    last_slot = report.get("last_due_slot")
    publication_digests = report.get("publication_sha256_by_slot")
    if type(publication_digests) is not dict:
        publication_digests = {}
    publication_invocations = report.get("publication_invocations_by_slot")
    if type(publication_invocations) is not dict:
        publication_invocations = {}
    lifecycle_by_invocation = report.get("lifecycle_events_by_invocation")
    if type(lifecycle_by_invocation) is not dict:
        lifecycle_by_invocation = {}
    lifecycle_sequences = report.get("lifecycle_sequences_by_invocation")
    if type(lifecycle_sequences) is not dict:
        lifecycle_sequences = {}
    lifecycle_created_oids = report.get("lifecycle_created_oids_by_invocation")
    if type(lifecycle_created_oids) is not dict:
        lifecycle_created_oids = {}
    lifecycle_at_publication = report.get("lifecycle_at_publication_by_invocation")
    if type(lifecycle_at_publication) is not dict:
        lifecycle_at_publication = {}

    def clean_lifecycle(events, sequences, created_oids):
        return (
            type(events) is dict
            and events == {
                "RESERVED": len(RECEIPTS),
                "CREATED": len(RECEIPTS),
                "CLEANED": len(RECEIPTS),
            }
            and type(sequences) is dict
            and len(sequences) == len(RECEIPTS)
            and all(
                type(database) is str
                and TEMPORARY_DATABASE.fullmatch(database) is not None
                and type(actions) is list
                and actions == ["RESERVED", "CREATED", "CLEANED"]
                for database, actions in sequences.items()
            )
            and type(created_oids) is dict
            and set(created_oids) == set(sequences)
            and all(type(oid) is int and oid > 0 for oid in created_oids.values())
            and len(set(created_oids.values())) == len(RECEIPTS)
        )

    publication_identities = []
    for invocations in publication_invocations.values():
        if (
            type(invocations) is not list or len(invocations) != 1
            or type(invocations[0]) is not str
        ):
            continue
        snapshots = lifecycle_at_publication.get(invocations[0])
        if type(snapshots) is not list or len(snapshots) != 1:
            continue
        snapshot = snapshots[0]
        if type(snapshot) is not dict or type(snapshot.get("created_oids")) is not dict:
            continue
        publication_identities.extend(snapshot["created_oids"].items())
    publication_digest_values = [
        digests[0]
        for digests in publication_digests.values()
        if type(digests) is list
        and len(digests) == 1
        and type(digests[0]) is str
        and re.fullmatch(r"[0-9a-f]{64}", digests[0]) is not None
    ]
    publication_invocation_values = [
        invocations[0]
        for invocations in publication_invocations.values()
        if type(invocations) is list
        and len(invocations) == 1
        and type(invocations[0]) is str
        and invocations[0]
    ]
    publication_invocation_set = set(publication_invocation_values)
    exact_window = (
        type(first_slot) is int and first_slot >= 0
        and type(last_slot) is int and last_slot == first_slot + ACCEPTANCE_SLOTS - 1
        and type(report.get("scheduled_slots")) is int
        and report["scheduled_slots"] == ACCEPTANCE_SLOTS
    )
    checks = {
        "full_24_hour_window": exact_window,
        "every_slot_published_once": (
            type(report.get("successful_slots")) is int
            and report["successful_slots"] == ACCEPTANCE_SLOTS
            and report.get("slots_without_success") == []
        ),
        "no_failed_invocations": (
            type(report.get("failed_invocations")) is int
            and report["failed_invocations"] == 0
        ),
        "no_unaccounted_slots": report.get("unaccounted_slots") == [],
        "no_duplicate_publications": (
            type(report.get("duplicate_publications")) is int
            and report["duplicate_publications"] == 0
        ),
        "one_publication_slot_per_invocation": (
            report.get("reused_publication_invocations") == {}
        ),
        "unique_publication_invocation_per_slot": (
            exact_window
            and len(publication_invocation_values) == ACCEPTANCE_SLOTS
            and len(publication_invocation_set) == ACCEPTANCE_SLOTS
        ),
        "no_unbound_lifecycle_invocations": (
            exact_window
            and len(publication_invocation_set) == ACCEPTANCE_SLOTS
            and all(
                set(evidence) == publication_invocation_set
                for evidence in (
                    lifecycle_by_invocation,
                    lifecycle_sequences,
                    lifecycle_created_oids,
                    lifecycle_at_publication,
                )
            )
        ),
        "trusted_runtime_event_provenance": report.get("untrusted_runtime_events") == [],
        "valid_journal_json_lines": report.get("invalid_journal_lines") == [],
        "valid_journal_timestamps": report.get("invalid_journal_timestamps") == [],
        "no_invalid_publication_events": report.get("invalid_publication_events") == [],
        "publication_slots_match_journal": report.get("publication_slot_mismatches") == [],
        "every_slot_has_publication_digest": (
            exact_window
            and set(publication_digests) == {
                str(slot) for slot in range(first_slot, last_slot + 1)
            }
            and all(
                type(digests) is list
                and len(digests) == 1
                and type(digests[0]) is str
                and re.fullmatch(r"[0-9a-f]{64}", digests[0]) is not None
                for digests in publication_digests.values()
            )
        ),
        "unique_publication_digest_per_slot": (
            exact_window
            and len(publication_digest_values) == ACCEPTANCE_SLOTS
            and len(set(publication_digest_values)) == ACCEPTANCE_SLOTS
        ),
        "every_publication_has_clean_lifecycle": (
            exact_window
            and set(publication_invocations) == {
                str(slot) for slot in range(first_slot, last_slot + 1)
            }
            and set(lifecycle_at_publication) == {
                invocations[0]
                for invocations in publication_invocations.values()
                if type(invocations) is list
                and len(invocations) == 1
                and type(invocations[0]) is str
            }
            and all(
                type(invocations) is list
                and len(invocations) == 1
                and type(invocations[0]) is str
                and clean_lifecycle(
                    lifecycle_by_invocation.get(invocations[0]),
                    lifecycle_sequences.get(invocations[0]),
                    lifecycle_created_oids.get(invocations[0]),
                )
                and type(lifecycle_at_publication.get(invocations[0])) is list
                and len(lifecycle_at_publication[invocations[0]]) == 1
                and type(lifecycle_at_publication[invocations[0]][0]) is dict
                and clean_lifecycle(
                    lifecycle_at_publication[invocations[0]][0].get("events"),
                    lifecycle_at_publication[invocations[0]][0].get("sequences"),
                    lifecycle_at_publication[invocations[0]][0].get("created_oids"),
                )
                for invocations in publication_invocations.values()
            )
        ),
        "unique_database_identities_across_window": (
            exact_window
            and len(publication_identities) == ACCEPTANCE_SLOTS * len(RECEIPTS)
            and all(
                type(database) is str
                and TEMPORARY_DATABASE.fullmatch(database) is not None
                and type(oid) is int
                and oid > 0
                for database, oid in publication_identities
            )
            and len({database for database, _oid in publication_identities})
            == len(publication_identities)
            and len({oid for _database, oid in publication_identities})
            == len(publication_identities)
        ),
        "no_overlap_refusals": (
            type(report.get("overlap_refusals")) is int
            and report["overlap_refusals"] == 0
        ),
        "no_unsettled_failures": report.get("failures_in_unsettled_slots") == {},
        "current_authenticated_publication": (
            publication.get("state") == "CURRENT"
            and publication.get("integrity_valid") is True
            and exact_window
            and type(publication.get("slot")) is int
            and publication["slot"] == last_slot
        ),
        "final_publication_journal_bound": (
            exact_window
            and type(publication.get("publication_sha256")) is str
            and publication_digests.get(str(last_slot))
            == [publication["publication_sha256"]]
        ),
        "fresh_publication": (
            type(publication.get("age_seconds")) is int
            and not isinstance(publication.get("age_seconds"), bool)
            and 0 <= publication["age_seconds"] <= MAX_PUBLICATION_AGE_SECONDS
        ),
        "no_database_growth": (
            type(report.get("database_growth_bytes")) is int and report["database_growth_bytes"] <= 0
        ),
        "no_cluster_disk_growth": (
            type(report.get("disk_growth_kib")) is int and report["disk_growth_kib"] <= 0
        ),
        "valid_inventory_topology": report.get("inventory_topology_valid") is True,
        "inventory_identity_unchanged": (
            report.get("inventory_identity_matches_baseline") is True
        ),
        "clean_single_control_database": (
            type(report.get("inventory_row_count")) is int
            and report["inventory_row_count"] == 1
            and type(report.get("control_database_count")) is int
            and report["control_database_count"] == 1
            and type(report.get("temporary_name_count")) is int
            and report["temporary_name_count"] == 0
        ),
        "control_database_quiescent": (
            type(report.get("control_database_connections")) is int
            and report["control_database_connections"] == 0
        ),
        "no_orphan_candidates": all(
            report.get(field) == [] for field in (
                "confirmed_orphans", "name_correlated_orphan_candidates",
                "orphan_oid_mismatches", "unclassified_temporary_names",
                "connected_temporary_names", "unexpected_database_names",
                "wrong_owner_database_names", "duplicate_database_names",
            )
        ),
        "timer_active_waiting_enabled": (
            timer.get("ActiveState") == "active"
            and timer.get("SubState") == "waiting"
            and timer.get("UnitFileState") == "enabled"
        ),
    }
    failed = sorted(name for name, passed in checks.items() if not passed)
    return {
        "scope": "SYNTHETIC_RUNTIME_ONLY",
        "status": "PASS" if not failed else "FAIL_CLOSED",
        "checks": checks,
        "failed_checks": failed,
        "authorizes_paper": False,
        "authorizes_live": False,
    }


def cluster_storage(data_directory):
    """Report child allocations and root overhead from one du traversal."""
    root = Path(data_directory)
    total = None
    components = {}
    for line in command("du", "-k", "--max-depth=1", "--", str(root)).splitlines():
        count, name = line.split("\t", 1)
        kib = int(count)
        path = Path(name)
        if kib < 0:
            raise ValueError("invalid cluster allocation")
        if path == root and total is None:
            total = kib
        elif path.parent == root and path.name not in components:
            components[path.name] = kib
        else:
            raise ValueError("unexpected cluster allocation path")
    allocated = sum(components.values())
    if total is None or allocated > total or "pg_wal" not in components:
        raise ValueError("incomplete cluster allocation")
    return total, components, total - allocated


def observe_publication(path=PUBLICATION_PATH):
    try:
        raw = trusted_file(path, LIMIT)
        publication = json.loads(raw)
    except (OSError, ValueError):
        raw = None
        publication = {}
    return publication_status(publication, time.time(), raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-slot", type=int, required=True)
    parser.add_argument("--slots", type=int, default=288, choices=range(1, 289), metavar="1..288")
    parser.add_argument("--baseline-db-bytes", type=int)
    parser.add_argument("--baseline-disk-kib", type=int)
    parser.add_argument("--baseline-inventory-identity-sha256")
    args = parser.parse_args()
    now = int(time.time())
    end = min((now - 90) // 300, args.first_slot + args.slots - 1)
    rows = command("journalctl", "-u", UNIT, "--since", f"@{args.first_slot * 300}",
                   "--until", f"@{min(now, (args.first_slot + args.slots) * 300)}",
                   "-o", "json", "--no-pager",
                   "--output-fields=MESSAGE,INVOCATION_ID,_SYSTEMD_INVOCATION_ID,_PID,UNIT,MESSAGE_ID,"
                   "CPU_USAGE_NSEC,MEMORY_PEAK")
    entries, invalid_journal_lines = parse_journal_rows(rows)
    report = summarize(entries, args.first_slot, end)
    report["invalid_journal_lines"] = invalid_journal_lines
    report["refresh_service_resources"] = refresh_resource_accounting(entries, args.first_slot, end)
    if end < min(now // 300, args.first_slot + args.slots - 1):
        open_slots = summarize(entries, end + 1, now // 300)
        report["failures_in_unsettled_slots"] = open_slots["failures"]
    else:
        report["failures_in_unsettled_slots"] = {}
    report["publication"] = observe_publication()
    sql = """BEGIN READ ONLY; SET LOCAL statement_timeout='5s';
      SELECT coalesce(json_agg(row_to_json(i)), '[]') FROM
        (SELECT oid::bigint AS oid, datname AS name, pg_get_userbyid(datdba) AS owner,
          pg_database_size(oid) AS bytes,
          (SELECT count(*) FROM pg_stat_activity a WHERE a.datid=d.oid AND a.pid<>pg_backend_pid()) AS connections
         FROM pg_database d WHERE datname NOT IN ('postgres','template0','template1')) i;
      ROLLBACK;"""
    catalog = json.loads(command(
        "runuser", "-u", "hope-synth-next-run", "--", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1",
        "-h", "/run/hope-synthetic-postgres-next", "-p", "55439", "-U", "hope_synth_next_runner", "-d", CONTROL,
        "-c", sql,
    ))
    proven = dict.fromkeys(failed_teardown_names(
        (*report["failures"].values(), *report["failures_in_unsettled_slots"].values())
    ))
    proven.update({name: None for name in report["tracked_interrupted_databases"]})
    proven.update(report["tracked_interrupted_database_oids"])
    inventory = inventory_status(catalog, proven)
    inventory.update(inventory_baseline_status(
        inventory, args.baseline_inventory_identity_sha256
    ))
    disk, components, root_overhead = cluster_storage("/var/lib/hope-synth-postgres-next")
    report.update(
        observed_epoch=now, **inventory, cluster_disk_kib=disk,
        cluster_components_kib=components, cluster_root_overhead_kib=root_overhead,
        database_growth_bytes=None if args.baseline_db_bytes is None else inventory["database_bytes"] - args.baseline_db_bytes,
        disk_growth_kib=None if args.baseline_disk_kib is None else disk - args.baseline_disk_kib,
    )
    report["timer"] = dict(line.split("=", 1) for line in command(
        "systemctl", "show", "hope-synthetic-research-next-refresh.timer", "-p", "ActiveState",
        "-p", "SubState", "-p", "UnitFileState", "-p", "LastTriggerUSec", "-p", "NextElapseUSecRealtime",
    ).splitlines())
    report["runtime_acceptance"] = runtime_acceptance(report)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
