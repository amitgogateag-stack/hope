from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from hope.application.experiments.market_regime import RegimeConfig, RegimePanel, classify_regime
from hope.domain.market_data.models import MarketBar
from hope.domain.strategy_family import ResearchMarket

D = Decimal
CONFIG = RegimeConfig(2, 5, 2, 3600, D(".025"), D(".65"), D(".12"), D(".035"),
                      D(".3"), D(".5"), D("1.5"))
AS_OF = datetime(2026, 12, 4, 17, tzinfo=UTC)


def panel(prices, market=ResearchMarket.INDIA):
    sessions = tuple(AS_OF - timedelta(days=len(prices) - 1 - index) for index in range(len(prices)))
    bars = tuple(
        MarketBar(instrument_id=symbol, event_time=end, available_time=end, ingestion_time=end,
                  open=price, high=price, low=price, close=price, volume=100)
        for symbol in ("INDEX", "A", "B")
        for end, price in zip(sessions, prices, strict=True)
    )
    return RegimePanel(market, "INDEX", ("A", "B"), sessions, "a" * 64, bars)


@pytest.mark.parametrize(("prices", "label"), [
    ([100, 103, 106, 109, 112, 115, 118], "BULL_TREND"),
    ([118, 115, 112, 109, 106, 103, 100], "BEAR_TREND"),
    ([100] * 7, "SIDEWAYS"),
    ([120, 110, 93, 82, 83, 90, 97], "RECOVERY"),
    ([100, 103, 106, 109, 112, 115, 100], "UNKNOWN"),
])
@pytest.mark.parametrize("market", list(ResearchMarket))
def test_four_regimes_and_uncertainty(prices, label, market):
    decision = classify_regime(panel(prices, market), as_of=AS_OF, config=CONFIG)
    assert decision.label == label
    assert decision.market is market
    assert decision.disposition == ("NO_TRADE" if label == "UNKNOWN" else "RESEARCH_ONLY")
    assert decision.features is not None


def test_stale_insufficient_and_incomplete_data_fail_closed():
    fixture = panel([100] * 7)
    for candidate, clock, reason in [
        (fixture, AS_OF + timedelta(seconds=3601), "STALE_SESSION"),
        (panel([100] * 6), AS_OF, "INSUFFICIENT_SESSIONS"),
        (replace(fixture, bars=fixture.bars[:-1]), AS_OF, "INCOMPLETE_PANEL_COVERAGE"),
        (replace(fixture, bars=fixture.bars + fixture.bars[-1:]), AS_OF, "INCONSISTENT_PANEL_COVERAGE"),
    ]:
        decision = classify_regime(candidate, as_of=clock, config=CONFIG)
        assert (decision.label, decision.disposition, decision.reason) == ("UNKNOWN", "NO_TRADE", reason)
        assert decision.features is None
        assert decision.input_sha256 is None


@pytest.mark.parametrize("field", ["available_time", "ingestion_time", "effective_time"])
def test_observation_arriving_after_the_decision_is_refused(field):
    fixture = panel([100] * 7)
    future = AS_OF + timedelta(microseconds=1)
    updates = {field: future}
    if field == "available_time":
        updates["ingestion_time"] = future
    bar = fixture.bars[-1].model_copy(update=updates)
    candidate = replace(fixture, bars=(*fixture.bars[:-1], bar))
    decision = classify_regime(candidate, as_of=AS_OF, config=CONFIG)
    assert decision.reason == "OBSERVATION_UNAVAILABLE_AT_DECISION"
    assert decision.disposition == "NO_TRADE"


def test_reversal_requires_persistence_and_input_order_does_not_change_identity():
    fixture = panel([100, 100, 100, 100, 100, 106, 110])
    decision = classify_regime(fixture, as_of=AS_OF, config=CONFIG)
    permuted = replace(fixture, members=fixture.members[::-1], bars=fixture.bars[::-1])
    assert classify_regime(permuted, as_of=AS_OF, config=CONFIG) == decision
    changed = replace(fixture, market=ResearchMarket.USA)
    assert classify_regime(changed, as_of=AS_OF, config=CONFIG).input_sha256 != decision.input_sha256
    assert replace(CONFIG, trend_return=D(".03")).digest != CONFIG.digest

    reversing = panel([120, 115, 110, 105, 100, 97, 112])
    decision = classify_regime(reversing, as_of=AS_OF, config=CONFIG)
    assert decision.reason == "TRANSITION_PENDING"
    assert decision.disposition == "NO_TRADE"


def test_weak_participation_or_expanded_range_prevents_classification():
    fixture = panel([100] * 7)
    for update in ({"volume": D(10)}, {"high": D(101)}):
        bars = tuple(
            bar.model_copy(update=update)
            if bar.instrument_id == "INDEX" and bar.event_time == AS_OF else bar
            for bar in fixture.bars
        )
        result = classify_regime(replace(fixture, bars=bars), as_of=AS_OF, config=CONFIG)
        assert result.reason == "AMBIGUOUS_FEATURES"

@pytest.mark.parametrize(("market", "exchange"), [(ResearchMarket.INDIA, "NSE"), (ResearchMarket.USA, "NASDAQ")])
def test_certified_adapter_validates_scope_market_and_pit_coverage(monkeypatch, market, exchange):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from hope.application.market_data.calendar import MarketSessionCalendar
    from hope.domain.market_data.context import build_pit_market_context
    from hope.infrastructure import certified_regime

    fixture = panel([100, 103, 106, 109, 112, 115, 118], market)
    ids = {symbol: uuid4() for symbol in ("INDEX", "A", "B")}
    dates = (*fixture.completed_session_ends, AS_OF + timedelta(days=1))
    scope = certified_regime.RegimeResearchScope(
        market, uuid4(), uuid4(), ids["INDEX"],
        MarketSessionCalendar(tuple((end - timedelta(hours=5), end) for end in dates)),
        fixture.completed_session_ends[0] - timedelta(days=1), CONFIG,
    )
    get_universe = Mock(return_value=SimpleNamespace(
        version=SimpleNamespace(pit_certified=True),
        active_instrument_ids=Mock(return_value=tuple(ids.values())),
    ))
    monkeypatch.setattr(certified_regime, "UniverseSnapshotRepository", Mock(return_value=Mock(get=get_universe)))
    bars = tuple(bar.model_copy(update={"instrument_id": str(ids[bar.instrument_id])}) for bar in fixture.bars)
    reader = Mock(manifest_hash=Mock(return_value="a" * 64))
    reader.get.return_value = build_pit_market_context(bars, AS_OF)
    monkeypatch.setattr(certified_regime, "PITMarketContextRepository", Mock(return_value=reader))
    connection = Mock()
    connection.execute.return_value.all.return_value = [
        SimpleNamespace(instrument_id=item, exchange=exchange) for item in ids.values()
    ]

    def classify(expected_sha256=scope.digest, scoped=scope, **permissions):
        return certified_regime.classify_certified_regime(
            connection, scope=scoped, expected_scope_sha256=expected_sha256, as_of=AS_OF,
            **permissions,
        )

    assert classify("0" * 64).reason == "SCOPE_PREDECLARATION_MISMATCH"
    assert not get_universe.called
    assert classify(storage_authorization=Mock()).reason == "PROVIDER_RIGHTS_REQUIRED"
    assert not get_universe.called
    late_scope = replace(scope, calendar_known_at=AS_OF + timedelta(seconds=1))
    assert classify(late_scope.digest, late_scope).reason == "CALENDAR_UNAVAILABLE_AT_DECISION"
    assert not get_universe.called
    assert classify().label == "BULL_TREND"
    reader.manifest_hash.assert_called_once_with(
        scope.dataset_version_id, universe_version_id=scope.universe_version_id,
        required_interval_seconds=86400,
    )
    reader.get.assert_called_once_with(
        scope.dataset_version_id, as_of=AS_OF, universe_version_id=scope.universe_version_id,
        instrument_ids=tuple(ids.values()), storage_authorization=None,
    )

    late = bars[-1].model_copy(update={"ingestion_time": AS_OF + timedelta(seconds=1)})
    reader.get.return_value = build_pit_market_context((*bars[:-1], late), AS_OF)
    assert classify().reason == "INCOMPLETE_PANEL_COVERAGE"

    get_universe.return_value.active_instrument_ids.side_effect = [
        tuple(ids.values()), tuple(ids.values())[:-1],
    ]
    assert classify().reason == "UNIVERSE_MEMBERSHIP_CHANGED"
    get_universe.return_value.active_instrument_ids.side_effect = None

    reader.get.side_effect = ValueError("MARKET_DATA_STORAGE_RETENTION_EXPIRED")
    assert classify().reason == "CERTIFIED_DATA_REFUSED"
    calls = reader.get.call_count
    connection.execute.return_value.all.return_value[-1].exchange = "BSE" if market is ResearchMarket.USA else "NYSE"
    assert classify().reason == "INSTRUMENT_MARKET_MISMATCH"
    assert reader.get.call_count == calls

@pytest.mark.parametrize("market", list(ResearchMarket))
def test_holdout_counts_agreement_abstention_and_unavailable_outcomes(market):
    from hope.application.experiments.regime_holdout import (
        HoldoutObservation, RegimeHoldout, evaluate_regime_holdout,
    )

    starts = tuple(AS_OF + timedelta(days=8 * index) for index in range(3))
    endpoints = tuple((start, start + timedelta(days=1)) for start in starts)
    protocol = RegimeHoldout(market, "INDEX", CONFIG, AS_OF - timedelta(days=1), endpoints, D(".01"), 2)
    fixtures = []
    for (start, end), prices, later in zip(endpoints, (
        [100, 103, 106, 109, 112, 115, 118],
        [118, 115, 112, 109, 106, 103, 100],
        [100, 103, 106, 109, 112, 115, 100],
    ), (124, 95, 101), strict=True):
        base = panel(prices, market)
        delta = start - AS_OF
        shifted = tuple(bar.model_copy(update={field: getattr(bar, field) + delta for field in
                         ("event_time", "available_time", "ingestion_time")}) for bar in base.bars)
        base = replace(base, bars=shifted, completed_session_ends=tuple(x + delta for x in base.completed_session_ends))
        later_bar = MarketBar(instrument_id="INDEX", event_time=end, available_time=end, ingestion_time=end,
                              open=later, high=later, low=later, close=later, volume=100)
        fixtures.append(HoldoutObservation(base, later_bar))
    cutoff = endpoints[-1][1]
    result = evaluate_regime_holdout(protocol, tuple(fixtures),
                                    expected_protocol_sha256=protocol.digest, evaluated_at=cutoff)
    assert (result.scheduled, result.classified, result.mature, result.scored, result.agreed) == (3, 2, 3, 2, 2)
    assert result.sample_sufficient
    assert {regime.value: (scored, agreed) for regime, scored, agreed in result.agreement_by_regime} == {
        "BULL_TREND": (1, 1), "BEAR_TREND": (1, 1), "SIDEWAYS": (0, 0), "RECOVERY": (0, 0),
    }
    late_outcome = fixtures[1].outcome_bar.model_copy(update={"ingestion_time": cutoff + timedelta(seconds=1)})
    missing = replace(fixtures[1], outcome_bar=late_outcome)
    sparse = evaluate_regime_holdout(protocol, (fixtures[0], missing, fixtures[2]),
                                    expected_protocol_sha256=protocol.digest, evaluated_at=cutoff)
    assert (sparse.classified, sparse.mature, sparse.scored, sparse.agreed) == (2, 2, 1, 1)
    assert not sparse.sample_sufficient
    assert sparse.evidence_sha256 != result.evidence_sha256

    with pytest.raises(ValueError, match="OVERLAPPING_WINDOWS"):
        replace(protocol, endpoints=(endpoints[0], (starts[0] + timedelta(hours=12), endpoints[1][1])))
    with pytest.raises(ValueError, match="PROTOCOL_MISMATCH"):
        evaluate_regime_holdout(protocol, tuple(fixtures), expected_protocol_sha256="0" * 64, evaluated_at=cutoff)
    contaminated = replace(fixtures[0], outcome_bar=fixtures[1].outcome_bar)
    with pytest.raises(ValueError, match="OUTCOME_IDENTITY_MISMATCH"):
        evaluate_regime_holdout(protocol, (contaminated, *fixtures[1:]),
                                expected_protocol_sha256=protocol.digest, evaluated_at=cutoff)
