"""CLI for a fail-closed, read-only market LAB compatibility report."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from sqlalchemy import create_engine

from hope.application.market_data.lab_compatibility import (
    inspect_market_lab_compatibility,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect canonical market LAB ingestion compatibility (read-only)"
    )
    parser.add_argument("--expected-database-name", required=True)
    parser.add_argument("--migrations-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    database_url = os.getenv("HOPE_MARKET_LAB_READONLY_DATABASE_URL", "")
    if not database_url:
        parser.exit(2, "MARKET_LAB_READONLY_DATABASE_CONFIGURATION_REQUIRED\n")

    engine = None
    try:
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_timeout=10,
            connect_args={
                "connect_timeout": 10,
                "options": "-c statement_timeout=15000 -c lock_timeout=1000",
            },
        )
        with engine.connect() as connection:
            with connection.begin():
                report = inspect_market_lab_compatibility(
                    connection,
                    expected_database_name=args.expected_database_name,
                    migrations_dir=args.migrations_dir,
                )
        print(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False))
        return 0 if report["canonical_schema_compatible"] is True else 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
