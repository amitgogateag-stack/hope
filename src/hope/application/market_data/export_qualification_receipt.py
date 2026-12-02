"""Exact validation and hashing for offline provider-export qualification receipts."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Mapping
from uuid import UUID


_DIGEST = re.compile(r"[0-9a-f]{64}")
_RECEIPT_FIELDS = {
    "schema",
    "export_preflight_status",
    "persistence_performed",
    "paper_authority",
    "database_acceptance",
    "release_admission",
    "source",
    "universe_version_id",
    "request_plan_sha256",
    "payload_sha256",
    "provider_contract_sha256",
    "manifest_sha256",
    "bar_count",
    "window_count",
    "windows",
    "observed_at",
}
_WINDOW_FIELDS = {"start", "end", "interval_seconds"}


def _instant(value: object) -> datetime:
    if type(value) is not str:
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID") from error
    if (
        parsed.tzinfo is None
        or parsed.utcoffset() is None
        or parsed.isoformat() != value
    ):
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    return parsed.astimezone(UTC)


def validate_market_data_export_qualification_receipt(
    value: object,
) -> dict[str, object]:
    """Validate the complete bounded, non-authorizing offline receipt."""
    if type(value) is not dict or set(value) != _RECEIPT_FIELDS:
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    receipt = dict(value)
    if (
        receipt["schema"] != "hope.market-data-export-qualification.v2"
        or receipt["export_preflight_status"] != "PASS"
        or receipt["persistence_performed"] is not False
        or receipt["paper_authority"] is not False
        or receipt["database_acceptance"] is not False
        or receipt["release_admission"] is not False
    ):
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_AUTHORITY_INVALID")
    source = receipt["source"]
    if type(source) is not str or not source or source != source.strip():
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    universe = receipt["universe_version_id"]
    try:
        parsed_universe = UUID(universe) if type(universe) is str else None
    except ValueError as error:
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID") from error
    if parsed_universe is None or str(parsed_universe) != universe:
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    for field in (
        "request_plan_sha256",
        "payload_sha256",
        "provider_contract_sha256",
        "manifest_sha256",
    ):
        if type(receipt[field]) is not str or _DIGEST.fullmatch(receipt[field]) is None:
            raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    observed_at = _instant(receipt["observed_at"])
    bar_count = receipt["bar_count"]
    window_count = receipt["window_count"]
    windows = receipt["windows"]
    if (
        type(bar_count) is not int
        or bar_count <= 0
        or type(window_count) is not int
        or not 1 <= window_count <= 256
        or type(windows) is not list
        or len(windows) != window_count
    ):
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
    previous_end: datetime | None = None
    for window in windows:
        if type(window) is not dict or set(window) != _WINDOW_FIELDS:
            raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_INVALID")
        start = _instant(window["start"])
        end = _instant(window["end"])
        interval = window["interval_seconds"]
        if (
            type(interval) is not int
            or not 1 <= interval <= 86400
            or start >= end
            or (end - start).total_seconds() % interval != 0
            or (previous_end is not None and start < previous_end)
            or observed_at < end
        ):
            raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_WINDOW_INVALID")
        previous_end = end
    return receipt


def market_data_export_qualification_sha256(value: object) -> str:
    """Hash exact validated receipt bytes for later import binding."""
    receipt = validate_market_data_export_qualification_receipt(value)
    payload = json.dumps(
        receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
