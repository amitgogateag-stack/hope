"""Strict, digest-bound review of provider rights for one market.

This module records a reviewer decision; it never contacts a provider, opens a
payload, purchases a plan or grants PAPER/LIVE authority.  Rights that were not
answered explicitly remain pending and therefore fail closed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_sha256,
)

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MARKETS = frozenset({"INDIA", "USA"})
_RIGHT_STATES = frozenset({"PENDING", "GRANTED", "DENIED", "REVOKED"})
_RIGHTS = (
    "MARKET_DATA_ACCESS",
    "RESEARCH_STORAGE",
    "PRIVATE_DASHBOARD_DISPLAY",
    "DERIVED_ANALYTICS",
    "BACKTESTING",
    "PAPER_SIMULATION",
    "BACKUP_RETENTION",
    "EXCHANGE_LICENSING",
)
_FOUNDATIONAL_USE_RIGHTS = (
    "MARKET_DATA_ACCESS",
    "RESEARCH_STORAGE",
    "EXCHANGE_LICENSING",
)


def _utc(value: object, error: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(error)
    return value.astimezone(UTC)


def _permission_state(states: tuple[str, ...]) -> str:
    if "REVOKED" in states:
        return "REVOKED"
    if "DENIED" in states:
        return "DENIED"
    if "PENDING" in states:
        return "PENDING"
    return "GRANTED"


@dataclass(frozen=True)
class ProviderRightsReview:
    """Reviewed capability matrix for one provider account and one market."""

    source: str
    market: str
    provider_account_sha256: str
    provider_contract_sha256: str
    decision_receipt_sha256: str
    rights: tuple[tuple[str, str], ...]
    valid_from: datetime
    valid_until: datetime
    retain_until: datetime

    def __post_init__(self) -> None:
        if (
            type(self.source) is not str
            or not self.source
            or self.source != self.source.strip()
        ):
            raise ValueError("PROVIDER_RIGHTS_SOURCE_INVALID")
        if self.market not in _MARKETS:
            raise ValueError("PROVIDER_RIGHTS_MARKET_INVALID")
        if any(
            type(value) is not str or _DIGEST.fullmatch(value) is None
            for value in (
                self.provider_account_sha256,
                self.provider_contract_sha256,
                self.decision_receipt_sha256,
            )
        ):
            raise ValueError("PROVIDER_RIGHTS_DIGEST_INVALID")
        if (
            type(self.rights) is not tuple
            or any(
                type(item) is not tuple
                or len(item) != 2
                or type(item[0]) is not str
                or type(item[1]) is not str
                for item in self.rights
            )
        ):
            raise ValueError("PROVIDER_RIGHTS_MATRIX_INVALID")
        names = tuple(item[0] for item in self.rights)
        states = tuple(item[1] for item in self.rights)
        if names != _RIGHTS or any(state not in _RIGHT_STATES for state in states):
            raise ValueError("PROVIDER_RIGHTS_MATRIX_INVALID")
        valid_from = _utc(self.valid_from, "PROVIDER_RIGHTS_VALID_FROM_INVALID")
        valid_until = _utc(self.valid_until, "PROVIDER_RIGHTS_VALID_UNTIL_INVALID")
        retain_until = _utc(self.retain_until, "PROVIDER_RIGHTS_RETENTION_INVALID")
        if not valid_from < valid_until:
            raise ValueError("PROVIDER_RIGHTS_VALIDITY_WINDOW_INVALID")
        if not valid_from < retain_until <= valid_until:
            raise ValueError("PROVIDER_RIGHTS_RETENTION_WINDOW_INVALID")
        object.__setattr__(self, "valid_from", valid_from)
        object.__setattr__(self, "valid_until", valid_until)
        object.__setattr__(self, "retain_until", retain_until)

    def state(self, right: str) -> str:
        if right not in _RIGHTS:
            raise ValueError("PROVIDER_RIGHT_UNKNOWN")
        return dict(self.rights)[right]

    def require(self, *rights: str, evaluated_at: datetime) -> None:
        """Require explicit current grants without inferring adjacent rights."""
        evaluated_at = _utc(evaluated_at, "PROVIDER_RIGHTS_EVALUATED_AT_INVALID")
        if not self.valid_from <= evaluated_at < self.valid_until:
            raise ValueError("PROVIDER_RIGHTS_REVIEW_NOT_CURRENT")
        if evaluated_at >= self.retain_until:
            raise ValueError("PROVIDER_RIGHTS_RETENTION_EXPIRED")
        if not rights:
            raise ValueError("PROVIDER_RIGHTS_REQUIRED")
        for right in rights:
            state = self.state(right)
            if state != "GRANTED":
                raise ValueError(f"PROVIDER_RIGHT_{right}_{state}")

    def storage_authorization(
        self,
        *,
        include_backups: bool = False,
    ) -> MarketDataStorageAuthorization:
        """Compile only the storage subset into the existing ingestion gate.

        The storage receipt binds this exact market-specific review, not only
        the underlying provider correspondence.  The review digest itself
        transitively binds the opaque provider account identity, original
        decision receipt, contract, market, complete rights matrix, validity
        window and retention deadline.  No provider credential is stored.
        """
        if type(include_backups) is not bool:
            raise TypeError("PROVIDER_BACKUP_SCOPE_INVALID")
        required = ["MARKET_DATA_ACCESS", "RESEARCH_STORAGE", "EXCHANGE_LICENSING"]
        if include_backups:
            required.append("BACKUP_RETENTION")
        state = _permission_state(tuple(self.state(right) for right in required))
        return MarketDataStorageAuthorization(
            source=self.source,
            provider_contract_sha256=self.provider_contract_sha256,
            decision_receipt_sha256=provider_rights_review_sha256(self),
            permission_state=state,
            usage_scope="RESEARCH_STORAGE",
            valid_from=self.valid_from,
            valid_until=self.valid_until,
            retain_until=self.retain_until,
            display_permitted=self.state("PRIVATE_DASHBOARD_DISPLAY") == "GRANTED",
        )


def provider_rights_review_payload(review: ProviderRightsReview) -> dict[str, object]:
    if type(review) is not ProviderRightsReview:
        raise TypeError("PROVIDER_RIGHTS_REVIEW_REQUIRED")
    return {
        "schema": "hope.provider-rights-review.v2",
        "source": review.source,
        "market": review.market,
        "provider_account_sha256": review.provider_account_sha256,
        "provider_contract_sha256": review.provider_contract_sha256,
        "decision_receipt_sha256": review.decision_receipt_sha256,
        "rights": dict(review.rights),
        "valid_from": review.valid_from.isoformat(),
        "valid_until": review.valid_until.isoformat(),
        "retain_until": review.retain_until.isoformat(),
    }


def provider_rights_review_sha256(review: ProviderRightsReview) -> str:
    payload = provider_rights_review_payload(review)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_provider_rights_storage_authorization(
    review: ProviderRightsReview,
    authorization: MarketDataStorageAuthorization,
    *,
    include_backups: bool = False,
) -> None:
    """Require the exact storage receipt compiled from this reviewed decision.

    The storage receipt deliberately remains a small ingestion-facing contract.
    This contextual verifier prevents a caller from presenting a different
    market review, rights matrix, validity window or retention policy while
    reusing the same provider source and contract digest.
    """
    if type(review) is not ProviderRightsReview:
        raise TypeError("PROVIDER_RIGHTS_REVIEW_REQUIRED")
    if type(authorization) is not MarketDataStorageAuthorization:
        raise TypeError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRED")
    expected = review.storage_authorization(include_backups=include_backups)
    if not hmac.compare_digest(
        market_data_storage_authorization_sha256(expected),
        market_data_storage_authorization_sha256(authorization),
    ):
        raise ValueError("PROVIDER_RIGHTS_STORAGE_AUTHORIZATION_MISMATCH")


def require_provider_rights_use(
    review: ProviderRightsReview,
    authorization: MarketDataStorageAuthorization,
    *,
    market: str,
    rights: tuple[str, ...],
    evaluated_at: datetime,
) -> None:
    """Require an exact market review plus explicit grants for downstream use."""
    if market not in _MARKETS:
        raise ValueError("PROVIDER_RIGHTS_MARKET_INVALID")
    if review.market != market:
        raise ValueError("PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH")
    if type(rights) is not tuple or not rights:
        raise ValueError("PROVIDER_RIGHTS_REQUIRED")
    validate_provider_rights_storage_authorization(review, authorization)
    required = tuple(dict.fromkeys((*_FOUNDATIONAL_USE_RIGHTS, *rights)))
    review.require(*required, evaluated_at=evaluated_at)


def parse_provider_rights_review(payload: object) -> ProviderRightsReview:
    expected_fields = {
        "schema",
        "source",
        "market",
        "provider_account_sha256",
        "provider_contract_sha256",
        "decision_receipt_sha256",
        "rights",
        "valid_from",
        "valid_until",
        "retain_until",
    }
    if type(payload) is not dict or set(payload) != expected_fields:
        raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID")
    values = cast(dict[str, object], payload)
    if values["schema"] != "hope.provider-rights-review.v2":
        raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID")
    raw_rights = values["rights"]
    if type(raw_rights) is not dict or set(raw_rights) != set(_RIGHTS):
        raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID")
    timestamps: dict[str, datetime] = {}
    for field in ("valid_from", "valid_until", "retain_until"):
        raw = values[field]
        if type(raw) is not str:
            raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as error:
            raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID") from error
        if parsed.isoformat() != raw:
            raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID")
        timestamps[field] = parsed
    rights = cast(dict[str, object], raw_rights)
    try:
        return ProviderRightsReview(
            source=cast(str, values["source"]),
            market=cast(str, values["market"]),
            provider_account_sha256=cast(str, values["provider_account_sha256"]),
            provider_contract_sha256=cast(str, values["provider_contract_sha256"]),
            decision_receipt_sha256=cast(str, values["decision_receipt_sha256"]),
            rights=tuple((right, cast(str, rights[right])) for right in _RIGHTS),
            valid_from=timestamps["valid_from"],
            valid_until=timestamps["valid_until"],
            retain_until=timestamps["retain_until"],
        )
    except (TypeError, ValueError) as error:
        raise ValueError("PROVIDER_RIGHTS_REVIEW_INVALID") from error
