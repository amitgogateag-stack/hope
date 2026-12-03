"""Adversarial checks for the synthetic runtime operator report."""

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest


OVERLAY = Path(__file__).parents[2] / "deploy" / "synthetic_research"
sys.path.insert(0, str(OVERLAY))

from operational_health import RECEIPTS, publication_status  # noqa: E402
from runtime import SOURCE, TESTED  # noqa: E402


NOW = 1_800_000_000


def publication():
    evidence = json.dumps({"scope": "SYNTHETIC_LAB"}, separators=(",", ":"))
    evidence_sha = hashlib.sha256(evidence.encode()).hexdigest()
    metrics = json.dumps(
        {"evidence_sha256": evidence_sha, "cases": {name: {} for name in RECEIPTS}},
        separators=(",", ":"),
        sort_keys=True,
    )
    return {
        "state": "CURRENT",
        "slot": 1,
        "source": SOURCE,
        "tested": TESTED,
        "research_finished_at": datetime.fromtimestamp(NOW - 30, UTC).isoformat(),
        "evidence": evidence,
        "sha256": evidence_sha,
        "metrics": metrics,
        "metrics_sha256": hashlib.sha256(metrics.encode()).hexdigest(),
    }


def test_complete_publication_integrity_is_reported():
    result = publication_status(publication(), NOW)

    assert result["integrity_valid"] is result["digest_valid"] is True
    assert result["evidence_digest_valid"] is True
    assert result["metrics_digest_valid"] is True
    assert result["metrics_bound"] is True
    assert result["identity_valid"] is result["time_valid"] is True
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
    ],
)
def test_any_untrusted_publication_component_fails_closed(mutate, failed_field):
    value = publication()
    mutate(value)
    if failed_field == "metrics_bound":
        value["metrics_sha256"] = hashlib.sha256(value["metrics"].encode()).hexdigest()

    result = publication_status(value, NOW)

    assert result[failed_field] is False
    assert result["integrity_valid"] is result["digest_valid"] is False


def test_malformed_publication_never_crashes_operator_report():
    result = publication_status({"state": "CURRENT", "slot": True}, NOW)

    assert result["integrity_valid"] is False
    assert result["age_seconds"] is None
