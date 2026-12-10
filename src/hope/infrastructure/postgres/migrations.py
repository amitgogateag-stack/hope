from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from pathlib import Path
import hashlib
import os
import re
import stat
from sqlalchemy import Connection, text

_O_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)
_O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)

PINNED_DIRECTORY_SUPPORTED = (
    os.open in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.scandir in os.supports_fd
    and all((_O_CLOEXEC, _O_DIRECTORY, _O_NOFOLLOW, _O_NONBLOCK))
)


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    name: str
    sql: str
    checksum: str


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _writable_by_untrusted_principal(info):
    return bool(info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def _owned_by_trusted_principal(info):
    """Accept immutable release files owned by root or the current runner."""
    return info.st_uid in {0, os.geteuid()}


def _migration_names(directory_fd):
    """Inspect only the accepted chain plus one lookahead entry."""
    with os.scandir(directory_fd) as entries:
        names = [entry.name for entry in islice(entries, 1000)]
    if not 0 < len(names) <= 999:
        raise MigrationError(
            'no migrations found; applied migrations may be missing from the '
            'migration directory, or inventory limit exceeded'
        )
    return sorted(names)


def _read_pinned_migration(directory_fd, name):
    """Read one stable regular file relative to a pinned migration directory."""
    before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not _owned_by_trusted_principal(before)
            or _writable_by_untrusted_principal(before)):
        raise MigrationError('migration source permissions unsafe')
    if before.st_size > 1024 * 1024:
        raise MigrationError('migration inventory byte limit exceeded')
    descriptor = os.open(
        name,
        os.O_RDONLY | _O_CLOEXEC | _O_NOFOLLOW | _O_NONBLOCK,
        dir_fd=directory_fd,
    )
    try:
        identity = _identity(before)
        if _identity(os.fstat(descriptor)) != identity:
            raise MigrationError('migration source changed during inventory')
        payload = bytearray()
        while len(payload) <= 1024 * 1024:
            block = os.read(
                descriptor, min(65536, 1024 * 1024 + 1 - len(payload)),
            )
            if not block:
                break
            payload.extend(block)
        if (len(payload) != before.st_size or len(payload) > 1024 * 1024
                or _identity(os.fstat(descriptor)) != identity
                or _identity(os.stat(
                    name, dir_fd=directory_fd, follow_symlinks=False,
                )) != identity):
            raise MigrationError('migration source changed during inventory')
        return bytes(payload), identity
    finally:
        os.close(descriptor)


def migration_inventory(directory: str | Path) -> tuple[Migration, ...]:
    """Bounded canonical complete chain; normalize newlines like the old runner."""
    directory = Path(directory)
    if not directory.is_dir() or directory.is_symlink():
        raise MigrationError('migration directory unavailable')
    if not PINNED_DIRECTORY_SUPPORTED:
        raise MigrationError('pinned migration directory unsupported')
    directory_info = directory.lstat()
    if (not _owned_by_trusted_principal(directory_info)
            or _writable_by_untrusted_principal(directory_info)):
        raise MigrationError('migration source permissions unsafe')
    directory_identity = _identity(directory_info)
    descriptor = os.open(
        directory,
        os.O_RDONLY | _O_CLOEXEC | _O_DIRECTORY | _O_NOFOLLOW,
    )
    try:
        if _identity(os.fstat(descriptor)) != directory_identity:
            raise MigrationError('migration source changed during inventory')
        names = _migration_names(descriptor)
        result = []
        identities = {}
        total = 0
        for number, name in enumerate(names, 1):
            if (not re.fullmatch(r'[0-9]{3}_[a-z0-9_]+\.sql', name)
                    or int(name[:3]) != number):
                raise MigrationError(
                    'migration inventory is missing, out-of-order or noncanonical'
                )
            payload, identity = _read_pinned_migration(descriptor, name)
            identities[name] = identity
            total += len(payload)
            if total > 16 * 1024 * 1024:
                raise MigrationError('migration inventory byte limit exceeded')
            try:
                sql = payload.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
            except UnicodeError:
                raise MigrationError('migration encoding invalid') from None
            if not sql.strip():
                raise MigrationError('empty migration refused')
            result.append(Migration(
                name, sql, hashlib.sha256(sql.encode('utf-8')).hexdigest(),
            ))
        final_identities = {
            name: _identity(os.stat(
                name, dir_fd=descriptor, follow_symlinks=False,
            ))
            for name in names
        }
        if (_migration_names(descriptor) != names
                or final_identities != identities
                or _identity(os.fstat(descriptor)) != directory_identity
                or _identity(directory.lstat()) != directory_identity):
            raise MigrationError('migration source changed during inventory')
        return tuple(result)
    finally:
        os.close(descriptor)


def validate_history(inventory, rows) -> int:
    """Validate the entire prefix before executing any pending SQL."""
    if len(rows) > 999:
        raise MigrationError('migration history limit exceeded')
    expected = {item.name: item.checksum for item in inventory}
    applied = dict(rows)
    if len(applied) != len(rows):
        raise MigrationError('duplicate migration history')
    if set(applied) - set(expected):
        raise MigrationError('applied migrations are missing from the migration directory')
    if sorted(applied) != [item.name for item in inventory[:len(applied)]]:
        raise MigrationError('migration history is not a contiguous prefix')
    for name, checksum in applied.items():
        if checksum is None:
            raise MigrationError('migration checksum evidence required')
        if checksum != expected[name]:
            raise MigrationError('migration checksum mismatch for ' + name)
    return len(applied)


def apply_migrations(connection: Connection, migrations_dir: str | Path, *, schema: str | None = None) -> list[str]:
    """Transactional reviewed DDL; caller commits. Never repairs unverifiable history.

    PostgreSQL callers must use 16/17 READ COMMITTED and an existing transaction.
    A transaction advisory lock excludes competing runners. All SQL rolls back to
    a savepoint on failure even if the caller catches the exception and commits.
    This function is not deployment permission and has no network/host dispatch.
    """
    inventory = migration_inventory(migrations_dir)
    dialect = connection.dialect.name
    if dialect not in {'sqlite', 'postgresql'}:
        raise MigrationError('unsupported migration database')
    with connection.begin_nested():
        if dialect == 'postgresql':
            major = int(connection.execute(text('SHOW server_version_num')).scalar_one()) // 10000
            isolation: str = connection.execute(
                text('SHOW transaction_isolation')
            ).scalar_one()
            if major not in {16, 17} or isolation != 'read committed':
                raise MigrationError('PostgreSQL 16/17 READ COMMITTED required')
            if not connection.execute(text("SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtext('hope:schema-migrations')::bigint)")).scalar_one():
                raise MigrationError('concurrent migration runner refused')
            settings = connection.execute(text("SELECT name,setting::bigint FROM pg_catalog.pg_settings WHERE name IN ('statement_timeout','lock_timeout')")).all()
            for setting, milliseconds in settings:
                ceiling = {'statement_timeout':30000,'lock_timeout':5000}[setting]
                if milliseconds <= 0 or milliseconds > ceiling:
                    connection.execute(text(f"SET LOCAL {setting}='{ceiling}ms'"))
            selected = schema if schema is not None else connection.execute(text('SELECT pg_catalog.current_schema()')).scalar_one()
            if (not isinstance(selected,str) or re.fullmatch('[a-z_][a-z0-9_]{0,62}',selected) is None
                    or selected.startswith('pg_') or selected=='information_schema'):
                raise MigrationError('migration target schema invalid')
            connection.execute(text(f'SET LOCAL search_path="{selected}",pg_catalog,public,pg_temp'))
            table = selected+'.hope_schema_migrations'
            exists = connection.execute(text('SELECT pg_catalog.to_regclass(:table)'),{'table':table}).scalar_one() is not None
        else:
            if schema not in {None,'main'}:raise MigrationError('SQLite migration schema unsupported')
            table = 'hope_schema_migrations'
            exists = connection.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name='hope_schema_migrations'")).first() is not None
        if exists:
            try:
                rows = [tuple(row) for row in connection.execute(text(f'SELECT version,checksum FROM {table} ORDER BY version LIMIT 1000'))]
            except Exception:
                raise MigrationError('migration checksum evidence required') from None
        else:
            rows = []
        count = validate_history(inventory, rows)
        if not exists:
            timestamp = 'TEXT' if dialect == 'sqlite' else 'TIMESTAMPTZ'
            default = 'CURRENT_TIMESTAMP' if dialect == 'sqlite' else 'now()'
            connection.execute(text(f"CREATE TABLE {table} (version TEXT PRIMARY KEY, applied_at {timestamp} NOT NULL DEFAULT {default}, checksum CHAR(64))"))
        newly_applied = []
        for migration in inventory[count:]:
            connection.exec_driver_sql(migration.sql)
            connection.execute(text(f'INSERT INTO {table}(version,checksum) VALUES (:version,:checksum)'),
                               dict(version=migration.name,checksum=migration.checksum))
            newly_applied.append(migration.name)
        if migration_inventory(migrations_dir) != inventory:
            raise MigrationError('migration source changed during application')
        final = [tuple(row) for row in connection.execute(text(f'SELECT version,checksum FROM {table} ORDER BY version LIMIT 1000'))]
        if validate_history(inventory, final) != len(inventory):
            raise MigrationError('migration postcondition failed')
        return newly_applied
