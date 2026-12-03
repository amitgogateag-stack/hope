"""Operator-side read-only report for the dedicated synthetic service."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

from runtime import LIMIT, SOURCE, TESTED, trusted_file

UNIT = "hope-synthetic-research-refresh.service"
CONTROL = "hope_research_fixture_control"
DROP_ERROR = re.compile(r'^E\s+\[SQL: DROP DATABASE "(hope_lab_chain_[0-9a-f]{32})" WITH \(FORCE\)\]$')
RECEIPTS = {
    f"SYNTHETIC_LAB_{market}_{scenario}.json"
    for market in ("INDIA", "USA")
    for scenario in ("FILLED", "NO_TRADE", "RISK_BLOCKED")
}


def command(*args):
    return subprocess.check_output(args, text=True, timeout=30)


def summarize(entries, first, last):
    published = Counter()
    latest = None
    lifecycle = Counter()
    lifecycle_by_database = {}
    invocations = {}
    overlap = 0
    for row in entries:
        message = row.get("MESSAGE")
        invocation = row.get("_SYSTEMD_INVOCATION_ID") or row.get("INVOCATION_ID")
        if not isinstance(message, str) or not invocation:
            continue
        at = int(row["__REALTIME_TIMESTAMP"]) // 1_000_000
        if not first <= at // 300 <= last:
            continue
        attempt = invocations.setdefault(invocation, {})
        try:
            event = json.loads(message)
        except ValueError:
            event = None
        if isinstance(event, dict):
            slot = event.get("slot", at // 300)
            state = event.get("state")
            if state == "CURRENT" and type(slot) is int and first <= slot <= last:
                published[slot] += 1
                latest = max(latest or at, at)
            if state == "FAILED" and type(slot) is int:
                attempt.update(slot=slot, reason=event.get("code"), stage=event.get("stage"))
            if state == "BUSY":
                overlap += 1
            action = event.get("lifecycle")
            if action in {"CLEANED", "CLEANUP_FAILED", "RECOVERED"}:
                lifecycle[action] += 1
            database = event.get("database")
            if action and isinstance(database, str):
                lifecycle_by_database[database] = {"event": action, "invocation": invocation}
        db = DROP_ERROR.fullmatch(message)
        if db:
            attempt["failed_drop"] = db.group(1)
        if "permission denied to terminate process" in message:
            attempt["database_error"] = "permission_denied_to_terminate_process"
        if "Failed with result '" in message:
            attempt.setdefault("slot", at // 300)
            attempt.setdefault("reason", message.split("Failed with result '", 1)[1].split("'", 1)[0])
    failed = {key: value for key, value in invocations.items() if value.get("reason")}
    for attempt in failed.values():
        if attempt.get("failed_drop"):
            attempt["stage"] = "database_teardown"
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
        "overlap_refusals": overlap, "failures": failed,
        "lifecycle_events_observed": dict(lifecycle),
        "tracked_interrupted_databases": sorted(
            name for name, last_event in lifecycle_by_database.items()
            if last_event["invocation"] in failed
            and last_event["event"] in {"RESERVED", "CREATED", "CLEANUP_FAILED"}
        ),
    }


def publication_status(publication, now):
    """Authenticate the complete browser publication without trusting its fields."""
    if type(publication) is not dict:
        publication = {}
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
    finished = publication.get("research_finished_at")
    try:
        finished_epoch = datetime.fromisoformat(finished).timestamp()
    except (TypeError, ValueError):
        finished_epoch = None
    time_valid = finished_epoch is not None and finished_epoch <= now
    identity_valid = (
        publication.get("source") == SOURCE
        and publication.get("tested") == TESTED
        and publication.get("state") in {"CURRENT", "FAILED"}
        and type(publication.get("slot")) is int
        and publication["slot"] >= 0
    )
    integrity_valid = all(
        (evidence_valid, metrics_valid, metrics_bound, time_valid, identity_valid)
    )
    result.update(
        age_seconds=round(now - finished_epoch) if time_valid else None,
        evidence_digest_valid=evidence_valid,
        metrics_digest_valid=metrics_valid,
        metrics_bound=metrics_bound,
        identity_valid=identity_valid,
        time_valid=time_valid,
        integrity_valid=integrity_valid,
        # Retain the original field name, but make it represent the complete
        # publication rather than an evidence-only false positive.
        digest_valid=integrity_valid,
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-slot", type=int, required=True)
    parser.add_argument("--slots", type=int, default=288, choices=range(1, 289), metavar="1..288")
    parser.add_argument("--baseline-db-bytes", type=int)
    parser.add_argument("--baseline-disk-kib", type=int)
    args = parser.parse_args()
    now = int(time.time())
    end = min((now - 90) // 300, args.first_slot + args.slots - 1)
    rows = command("journalctl", "-u", UNIT, "--since", f"@{args.first_slot * 300}",
                   "--until", f"@{min(now, (args.first_slot + args.slots) * 300)}",
                   "-o", "json", "--no-pager", "--output-fields=MESSAGE,INVOCATION_ID,_SYSTEMD_INVOCATION_ID")
    entries = [json.loads(row) for row in rows.splitlines()]
    report = summarize(entries, args.first_slot, end)
    if end < min(now // 300, args.first_slot + args.slots - 1):
        open_slots = summarize(entries, end + 1, now // 300)
        report["failures_in_unsettled_slots"] = open_slots["failures"]
    else:
        report["failures_in_unsettled_slots"] = {}
    try:
        publication = json.loads(trusted_file(
            Path("/var/lib/hope-synth-runtime/current.json"), LIMIT
        ))
    except (OSError, ValueError):
        publication = {}
    report["publication"] = publication_status(publication, now)
    sql = """BEGIN READ ONLY; SET LOCAL statement_timeout='5s';
      SELECT coalesce(json_agg(row_to_json(i)), '[]') FROM
        (SELECT datname AS name, pg_get_userbyid(datdba) AS owner, pg_database_size(oid) AS bytes,
          (SELECT count(*) FROM pg_stat_activity a WHERE a.datid=d.oid AND a.pid<>pg_backend_pid()) AS connections
         FROM pg_database d WHERE left(datname,5)='hope_') i;
      ROLLBACK;"""
    catalog = json.loads(command(
        "runuser", "-u", "hope-synth-run", "--", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1",
        "-h", "/run/hope-synthetic-postgres", "-p", "55438", "-U", "hope_synth_runner", "-d", CONTROL,
        "-c", sql,
    ))
    proven = {entry.get("failed_drop") for entry in
              (*report["failures"].values(), *report["failures_in_unsettled_slots"].values())}
    proven.update(report["tracked_interrupted_databases"])
    temporary = [db for db in catalog if re.fullmatch(r"hope_lab_chain_[0-9a-f]{32}", db["name"])]
    orphan = [db["name"] for db in temporary if db["name"] in proven
              and db["owner"] == "hope_synth_runner" and db["connections"] == 0]
    disk = int(command("du", "-sk", "/var/lib/hope-synth-postgres").split()[0])
    database_bytes = sum(db["bytes"] for db in catalog)
    report.update(
        observed_epoch=now, inventory=catalog, temporary_name_count=len(temporary),
        confirmed_orphan_count=len(orphan), confirmed_orphans=orphan, unclassified_temporary_names=[
            db["name"] for db in temporary if db["name"] not in orphan
        ], database_bytes=database_bytes, cluster_disk_kib=disk,
        database_growth_bytes=None if args.baseline_db_bytes is None else database_bytes - args.baseline_db_bytes,
        disk_growth_kib=None if args.baseline_disk_kib is None else disk - args.baseline_disk_kib,
    )
    report["timer"] = dict(line.split("=", 1) for line in command(
        "systemctl", "show", "hope-synthetic-research-refresh.timer", "-p", "ActiveState",
        "-p", "SubState", "-p", "UnitFileState", "-p", "LastTriggerUSec", "-p", "NextElapseUSecRealtime",
    ).splitlines())
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
