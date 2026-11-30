"""Explicit, digest-bound permission and retention evidence for provider bytes."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence

_DIGEST = re.compile(r"[0-9a-f]{64}")
_PERMISSION_STATES = frozenset({"PENDING", "GRANTED", "DENIED", "REVOKED"})


def _utc(value: object, error: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(error)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class MarketDataStorageAuthorization:
    """Reviewed permission receipt; this is not independent release attestation.

    The receipt deliberately separates storage from display permission.  A
    pending or expired decision, a contract mismatch, or an expired retention
    deadline denies persistence before any provider bytes are read.
    """

    source: str
    provider_contract_sha256: str
    decision_receipt_sha256: str
    permission_state: str
    usage_scope: str
    valid_from: datetime
    valid_until: datetime
    retain_until: datetime
    display_permitted: bool

    def __post_init__(self) -> None:
        if (
            type(self.source) is not str
            or not self.source
            or self.source != self.source.strip()
        ):
            raise ValueError("MARKET_DATA_STORAGE_SOURCE_INVALID")
        if any(
            type(value) is not str or _DIGEST.fullmatch(value) is None
            for value in (
                self.provider_contract_sha256,
                self.decision_receipt_sha256,
            )
        ):
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_DIGEST_INVALID")
        if self.permission_state not in _PERMISSION_STATES:
            raise ValueError("MARKET_DATA_STORAGE_PERMISSION_STATE_INVALID")
        if self.usage_scope != "RESEARCH_STORAGE":
            raise ValueError("MARKET_DATA_STORAGE_USAGE_SCOPE_INVALID")
        valid_from = _utc(self.valid_from, "MARKET_DATA_STORAGE_VALID_FROM_INVALID")
        valid_until = _utc(self.valid_until, "MARKET_DATA_STORAGE_VALID_UNTIL_INVALID")
        retain_until = _utc(self.retain_until, "MARKET_DATA_STORAGE_RETENTION_INVALID")
        if not valid_from < valid_until:
            raise ValueError("MARKET_DATA_STORAGE_VALIDITY_WINDOW_INVALID")
        if not valid_from < retain_until <= valid_until:
            raise ValueError("MARKET_DATA_STORAGE_RETENTION_WINDOW_INVALID")
        if type(self.display_permitted) is not bool:
            raise TypeError("MARKET_DATA_DISPLAY_PERMISSION_INVALID")
        object.__setattr__(self, "valid_from", valid_from)
        object.__setattr__(self, "valid_until", valid_until)
        object.__setattr__(self, "retain_until", retain_until)

    def authorize(
        self,
        evidence: MarketDataFileEvidence,
        *,
        evaluated_at: datetime,
    ) -> None:
        """Fail closed unless this exact contract permits storage now."""
        if type(evidence) is not MarketDataFileEvidence:
            raise TypeError("FILE_PROVIDER_EVIDENCE_REQUIRED")
        evaluated_at = _utc(evaluated_at, "MARKET_DATA_STORAGE_EVALUATED_AT_INVALID")
        if self.permission_state != "GRANTED":
            raise ValueError("MARKET_DATA_STORAGE_PERMISSION_NOT_GRANTED")
        if not hmac.compare_digest(self.source, evidence.source):
            raise ValueError("MARKET_DATA_STORAGE_SOURCE_MISMATCH")
        if not hmac.compare_digest(
            self.provider_contract_sha256,
            evidence.provider_contract_sha256,
        ):
            raise ValueError("MARKET_DATA_STORAGE_CONTRACT_DIGEST_MISMATCH")
        if not self.valid_from <= evaluated_at < self.valid_until:
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_NOT_CURRENT")
        if evaluated_at >= self.retain_until:
            raise ValueError("MARKET_DATA_STORAGE_RETENTION_EXPIRED")
        if not self.valid_from <= evidence.observed_at < self.valid_until:
            raise ValueError("MARKET_DATA_STORAGE_EVIDENCE_OUTSIDE_GRANT")
        if evidence.observed_at > evaluated_at:
            raise ValueError("MARKET_DATA_STORAGE_EVIDENCE_FROM_FUTURE")


def market_data_storage_authorization_payload(
    authorization: MarketDataStorageAuthorization,
) -> dict[str, object]:
    if type(authorization) is not MarketDataStorageAuthorization:
        raise TypeError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRED")
    return {
        "schema": "hope.market-data-storage-authorization.v2",
        "source": authorization.source,
        "provider_contract_sha256": authorization.provider_contract_sha256,
        "decision_receipt_sha256": authorization.decision_receipt_sha256,
        "permission_state": authorization.permission_state,
        "usage_scope": authorization.usage_scope,
        "valid_from": authorization.valid_from.isoformat(),
        "valid_until": authorization.valid_until.isoformat(),
        "retain_until": authorization.retain_until.isoformat(),
        "display_permitted": authorization.display_permitted,
    }


def market_data_storage_authorization_sha256(
    authorization: MarketDataStorageAuthorization,
) -> str:
    payload = market_data_storage_authorization_payload(authorization)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_market_data_storage_authorization(
    payload: object,
) -> MarketDataStorageAuthorization:
    expected_fields = {
        "schema",
        "source",
        "provider_contract_sha256",
        "decision_receipt_sha256",
        "permission_state",
        "usage_scope",
        "valid_from",
        "valid_until",
        "retain_until",
        "display_permitted",
    }
    if type(payload) is not dict or set(payload) != expected_fields:
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_INVALID")
    values = cast(dict[str, object], payload)
    if values["schema"] != "hope.market-data-storage-authorization.v2":
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_INVALID")
    timestamps: dict[str, datetime] = {}
    for field in ("valid_from", "valid_until", "retain_until"):
        raw = values[field]
        if type(raw) is not str:
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_INVALID")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as error:
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_INVALID") from error
        if parsed.isoformat() != raw:
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_INVALID")
        timestamps[field] = parsed
    try:
        return MarketDataStorageAuthorization(
            source=cast(str, values["source"]),
            provider_contract_sha256=cast(str, values["provider_contract_sha256"]),
            decision_receipt_sha256=cast(str, values["decision_receipt_sha256"]),
            permission_state=cast(str, values["permission_state"]),
            usage_scope=cast(str, values["usage_scope"]),
            valid_from=timestamps["valid_from"],
            valid_until=timestamps["valid_until"],
            retain_until=timestamps["retain_until"],
            display_permitted=cast(bool, values["display_permitted"]),
        )
    except (TypeError, ValueError) as error:
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_INVALID") from error
