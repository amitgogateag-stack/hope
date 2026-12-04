"""Track one disposable database at a time under the refresh writer lock."""

import json
import re
import time
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

OWNER = "hope_synth_next_runner"
# Session lock serializes recovery with a CREATE still running after client death.
DDL_LOCK = 325531085826844342
NAME = re.compile(r"hope_lab_chain_[0-9a-f]{32}")


def event(state, **fields):
    print(json.dumps({"lifecycle": state, **fields}), flush=True)


def inspect(connection, database):
    return connection.execute(text(
        "SELECT oid::bigint, pg_get_userbyid(datdba), datistemplate "
        "FROM pg_database WHERE datname=:database"
    ), {"database": database}).one_or_none()


class DatabaseLifecycle:
    def __init__(self, path, url):
        self.path = Path(path)
        self.engine = create_engine(
            url, isolation_level="AUTOCOMMIT", poolclass=NullPool,
            connect_args={"connect_timeout": 4,
                          "options": "-c statement_timeout=1500 -c lock_timeout=1000"},
        )

    def locked_connection(self):
        connection = self.engine.connect()
        try:
            identity = connection.exec_driver_sql(
                "SELECT current_database(), session_user, inet_server_addr(), "
                "current_setting('listen_addresses'), current_setting('port')"
            ).one()
            if tuple(identity[:4]) != ("hope_research_fixture_control", OWNER, None, "") or identity[4] not in {"55439", "5432"}:
                raise ValueError("unexpected cleanup database identity")
            if not connection.execute(text("SELECT pg_try_advisory_lock(:key)"),
                                      {"key": DDL_LOCK}).scalar_one():
                raise ValueError("synthetic database DDL still in progress")
        except BaseException:
            connection.close()
            raise
        return connection

    def create(self, database):
        from runtime import atomic_publish

        if not NAME.fullmatch(database) or self.path.exists():
            raise ValueError("invalid or outstanding synthetic database reservation")
        with self.locked_connection() as connection:
            if inspect(connection, database) is not None:
                raise ValueError("synthetic database name already exists")
            # Commit the reservation before issuing autocommit DDL. The dedicated
            # runner is the exclusive creator of names in this reserved namespace.
            atomic_publish(self.path, {"database": database, "owner": OWNER, "oid": None})
            event("RESERVED", database=database)
            connection.exec_driver_sql(f'CREATE DATABASE "{database}" OWNER "{OWNER}"')
            oid, _, _ = inspect(connection, database)
            atomic_publish(self.path, {"database": database, "owner": OWNER, "oid": oid})
            event("CREATED", database=database, oid=oid)

    def cleanup(self, *, recovery=False, expected=None):
        from runtime import trusted_file

        try:
            record = json.loads(trusted_file(self.path, 1024))
        except FileNotFoundError:
            return
        if type(record) is not dict or set(record) != {"database", "owner", "oid"}:
            raise ValueError("invalid synthetic database reservation")
        database = record.get("database")
        if expected is not None and database != expected:
            raise ValueError("synthetic database reservation mismatch")
        oid = record.get("oid")
        if (type(database) is not str or not NAME.fullmatch(database)
                or record.get("owner") != OWNER
                or (oid is not None and (type(oid) is not int or oid <= 0))):
            raise ValueError("invalid synthetic database reservation")
        try:
            with self.locked_connection() as connection:
                current = inspect(connection, database)
                if current is not None:
                    if tuple(current[1:]) != (OWNER, False) or (oid is not None and current[0] != oid):
                        raise ValueError("synthetic database identity mismatch")
                    for attempt in range(3):
                        try:
                            # PostgreSQL atomically checks for other sessions.
                            connection.exec_driver_sql(f'DROP DATABASE "{database}"')
                            break
                        except DBAPIError as error:
                            if getattr(error.orig, "sqlstate", None) not in {"55006", "55P03"} or attempt == 2:
                                raise
                            time.sleep(0.25)
            self.path.unlink()
        except (OSError, ValueError, DBAPIError) as error:
            event("CLEANUP_FAILED", database=database, recovery=recovery,
                  reason=getattr(getattr(error, "orig", None), "sqlstate", None) or type(error).__name__)
            raise
        event("RECOVERED" if recovery else "CLEANED", database=database)
