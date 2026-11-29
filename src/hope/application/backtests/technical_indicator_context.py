"""Point-in-time technical-indicator features for deterministic backtests."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from hope.application.market_data.technical_indicators import (
    TechnicalIndicatorConfig,
    TechnicalIndicatorSnapshot,
    calculate_technical_indicators,
)
from hope.domain.market_data.context import PITMarketContext

_DEFAULT_CONFIG = TechnicalIndicatorConfig()


@dataclass(frozen=True)
class PITTechnicalIndicatorContext:
    """Latest indicator snapshot for every instrument visible at ``as_of``.

    The context digest binds the decision clock, configuration, instrument order,
    and each instrument's exact prefix digest. It is research evidence only and
    does not create signals, risk approval, orders, or execution authority.
    """

    as_of: datetime
    snapshots: tuple[TechnicalIndicatorSnapshot, ...]
    inputs_sha256: str

    def for_instrument(self, instrument_id: str) -> TechnicalIndicatorSnapshot | None:
        return next(
            (
                snapshot
                for snapshot in self.snapshots
                if snapshot.instrument_id == instrument_id
            ),
            None,
        )


def build_pit_technical_indicator_context(
    market_context: PITMarketContext,
    *,
    config: TechnicalIndicatorConfig = _DEFAULT_CONFIG,
) -> PITTechnicalIndicatorContext:
    """Derive latest indicators from exactly the bars visible in a PIT context."""
    if type(market_context) is not PITMarketContext:
        raise TypeError("PIT_TECHNICAL_INDICATOR_MARKET_CONTEXT_REQUIRED")
    if type(config) is not TechnicalIndicatorConfig:
        raise TypeError("PIT_TECHNICAL_INDICATOR_CONFIG_REQUIRED")

    snapshots = tuple(
        calculate_technical_indicators(
            market_context.for_instrument(instrument_id),
            config=config,
        )[-1]
        for instrument_id in sorted({bar.instrument_id for bar in market_context.bars})
    )
    digest_payload = {
        "as_of": market_context.as_of.astimezone(UTC).isoformat(),
        "config": asdict(config),
        "instruments": [
            {
                "input_count": snapshot.input_count,
                "inputs_sha256": snapshot.inputs_sha256,
                "instrument_id": snapshot.instrument_id,
            }
            for snapshot in snapshots
        ],
        "schema": "hope.pit-technical-indicator-context.v1",
    }
    digest = hashlib.sha256(
        json.dumps(
            digest_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return PITTechnicalIndicatorContext(
        as_of=market_context.as_of,
        snapshots=snapshots,
        inputs_sha256=digest,
    )
