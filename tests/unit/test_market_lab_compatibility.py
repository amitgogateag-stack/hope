from __future__ import annotations

from hope.application.market_data.lab_compatibility import (
    _CANONICAL_COLUMNS,
    _CANONICAL_COLUMN_TYPES,
    _CANONICAL_CONSTRAINTS,
    _CANONICAL_NULLABLE_COLUMNS,
    _CANONICAL_TRIGGERS,
    _invalid_column_nullability,
    _invalid_column_types,
    _missing_columns,
    _missing_named_objects,
)


def test_type_contract_covers_every_required_canonical_column():
    assert {
        table: frozenset(columns)
        for table, columns in _CANONICAL_COLUMN_TYPES.items()
    } == _CANONICAL_COLUMNS
    assert all(
        table in _CANONICAL_COLUMNS and column in _CANONICAL_COLUMNS[table]
        for table, column in _CANONICAL_NULLABLE_COLUMNS
    )


def test_missing_columns_requires_every_canonical_ingestion_relation():
    assert _missing_columns([]) == {
        "instruments": ["canonical_symbol", "exchange", "instrument_id", "status"],
        "identity_mappings": ["canonical_instrument_id", "source_symbol", "status"],
        "datasets": ["dataset_id", "name", "pit_certified", "source"],
        "dataset_versions": [
            "dataset_id",
            "dataset_version_id",
            "immutable",
            "version",
            "vintage_label",
        ],
        "universes": ["name", "universe_id"],
        "universe_versions": [
            "pit_certified",
            "universe_id",
            "universe_version_id",
            "version",
        ],
        "universe_members": [
            "instrument_id",
            "universe_version_id",
            "valid_from",
            "valid_to",
        ],
        "market_bars": [
            "available_time",
            "close",
            "dataset_version_id",
            "effective_time",
            "event_time",
            "high",
            "ingestion_time",
            "instrument_id",
            "low",
            "open",
            "volume",
        ],
        "market_data_coverage_manifests": [
            "dataset_version_id",
            "manifest",
            "manifest_hash",
            "universe_version_id",
        ],
    }


def test_exploratory_names_never_satisfy_canonical_contract():
    rows = [
        ("source_batches", "source_batch_id"),
        ("daily_bars", "event_date"),
        ("market_bars", "close"),
    ]
    missing = _missing_columns(rows)
    assert "datasets" in missing
    assert "market_bars" in missing
    assert "close" not in missing["market_bars"]


def test_wrong_canonical_column_types_are_bounded_and_fail_closed():
    assert _invalid_column_types(
        [
            ("datasets", "dataset_id", "uuid"),
            ("datasets", "source", "varchar"),
            ("market_bars", "close", "float8"),
            ("daily_bars", "close", "numeric"),
        ]
    ) == {
        "datasets": {
            "source": {"expected": "text", "actual": "varchar"},
        },
        "market_bars": {
            "close": {"expected": "numeric", "actual": "float8"},
        },
    }


def test_wrong_canonical_nullability_is_bounded_and_fail_closed():
    assert _invalid_column_nullability(
        [
            ("datasets", "source", "YES"),
            ("market_bars", "effective_time", "NO"),
            ("market_bars", "close", "NO"),
            ("daily_bars", "close", "YES"),
        ]
    ) == {
        "datasets": {
            "source": {"expected": "NO", "actual": "YES"},
        },
        "market_bars": {
            "effective_time": {"expected": "YES", "actual": "NO"},
        },
    }


def test_missing_named_integrity_objects_are_bounded_and_fail_closed():
    constraints = [
        (table, name)
        for table, names in _CANONICAL_CONSTRAINTS.items()
        for name in names
        if name != "ck_market_bars_close_finite"
    ]
    triggers = [
        (table, name)
        for table, names in _CANONICAL_TRIGGERS.items()
        for name in names
        if name != "trg_market_bars_immutable"
    ]

    assert _missing_named_objects(constraints, _CANONICAL_CONSTRAINTS) == {
        "market_bars": ["ck_market_bars_close_finite"]
    }
    assert _missing_named_objects(triggers, _CANONICAL_TRIGGERS) == {
        "market_bars": ["trg_market_bars_immutable"]
    }
