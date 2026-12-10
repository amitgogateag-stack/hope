from pathlib import Path
from contextlib import nullcontext
import os
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from sqlalchemy import create_engine,text,event
from hope.infrastructure.postgres import migrations as module
from hope.infrastructure.postgres.migrations import apply_migrations,migration_inventory,validate_history,MigrationError


@pytest.fixture
def chain(tmp_path):
    for n in range(1,4):
        (tmp_path/f'{n:03}_step.sql').write_text(f'CREATE TABLE step{n}(id INTEGER);')
    return tmp_path


@pytest.mark.parametrize('fault',['gap','duplicate_number','noncanonical','empty','encoding','oversize',pytest.param('symlink',marks=pytest.mark.skipif(os.name!='posix',reason='Native no-follow link case runs on Linux CI'))])
def test_inventory_refuses_unreviewable_chains(chain,fault):
    if fault=='gap':(chain/'002_step.sql').unlink()
    elif fault=='duplicate_number':(chain/'001_other.sql').write_text('SELECT 1;')
    elif fault=='noncanonical':(chain/'004_BAD.sql').write_text('SELECT 1;')
    elif fault=='empty':(chain/'003_step.sql').write_text(' ')
    elif fault=='encoding':(chain/'003_step.sql').write_bytes(b'\xff')
    elif fault=='oversize':(chain/'003_step.sql').write_bytes(b'x'*(1024*1024+1))
    else:
        (chain/'003_step.sql').unlink();(chain/'003_step.sql').symlink_to(chain/'001_step.sql')
    with pytest.raises(MigrationError):migration_inventory(chain)


@pytest.mark.parametrize('fault',['hole','unknown','duplicate','unsigned','tampered','overflow'])
def test_complete_history_is_checked_before_any_pending_sql(chain,fault):
    inventory=migration_inventory(chain);rows=[(v.name,v.checksum) for v in inventory[:2]]
    if fault=='hole':rows.pop(0)
    elif fault=='unknown':rows.append(('004_unknown.sql','a'*64))
    elif fault=='duplicate':rows.append(rows[0])
    elif fault=='unsigned':rows[1]=(rows[1][0],None)
    elif fault=='tampered':rows[1]=(rows[1][0],'a'*64)
    else:rows=rows*500
    with pytest.raises(MigrationError):validate_history(inventory,rows)


def test_invalid_late_checksum_cannot_apply_earlier_missing_sql(chain):
    engine=create_engine('sqlite://')
    with engine.begin() as connection:
        apply_migrations(connection,chain)
        connection.execute(text("DELETE FROM hope_schema_migrations WHERE version='002_step.sql'"))
        connection.execute(text('DROP TABLE step2'))
        connection.execute(text("UPDATE hope_schema_migrations SET checksum='invalid' WHERE version='003_step.sql'"))
        with pytest.raises(MigrationError):apply_migrations(connection,chain)
        assert connection.execute(text("SELECT name FROM sqlite_master WHERE name='step2'")).first() is None
    engine.dispose()


def test_failed_batch_cannot_be_committed_by_a_catching_caller(chain):
    engine=create_engine('sqlite://')
    (chain/'003_step.sql').write_text('SELECT * FROM missing_table;')
    with engine.begin() as connection:
        with pytest.raises(Exception):apply_migrations(connection,chain)
        assert connection.execute(text("SELECT name FROM sqlite_master WHERE name IN ('step1','step2','hope_schema_migrations')")).all()==[]
    engine.dispose()


def test_source_replacement_after_sql_rolls_back_the_whole_batch(chain):
    engine=create_engine('sqlite://');changed=[]
    @event.listens_for(engine,'after_cursor_execute')
    def alter_source(conn,cursor,statement,parameters,context,executemany):
        if statement.startswith('CREATE TABLE step2'):
            (chain/'001_step.sql').write_text('SELECT 77;');changed.append(True)
    with engine.begin() as connection:
        with pytest.raises(MigrationError,match='source changed'):apply_migrations(connection,chain)
        assert connection.execute(text("SELECT name FROM sqlite_master WHERE name='step1'")).first() is None
    assert changed;engine.dispose()


def test_inventory_stops_after_bounded_lookahead(chain,monkeypatch):
    pulled=[]
    class Entry:
        def __init__(self,name):self.name=name
    def entries():
        for index in range(1050):
            pulled.append(index)
            yield Entry(f'{index:03d}_migration.sql')
    monkeypatch.setattr(os,'scandir',lambda _fd:nullcontext(entries()))
    with pytest.raises(MigrationError,match='inventory limit exceeded'):
        migration_inventory(chain)
    assert len(pulled)==1000


def test_inventory_fails_closed_without_required_descriptor_flags(chain,monkeypatch):
    monkeypatch.setattr(module,'PINNED_DIRECTORY_SUPPORTED',False)
    with pytest.raises(MigrationError,match='pinned migration directory unsupported'):
        migration_inventory(chain)


@pytest.mark.skipif(os.name!='posix',reason='POSIX migration source permissions')
@pytest.mark.parametrize('fault',['writable_directory','writable_file','hard_link'])
def test_inventory_refuses_mutable_or_aliased_sources(chain,fault):
    if fault=='writable_directory':
        chain.chmod(0o770)
    elif fault=='writable_file':
        (chain/'002_step.sql').chmod(0o664)
    else:
        os.link(chain/'002_step.sql',chain.parent/'migration-alias.sql')
    with pytest.raises(MigrationError,match='source permissions unsafe'):
        migration_inventory(chain)


def test_migration_source_owner_policy_accepts_only_root_or_runner(monkeypatch):
    monkeypatch.setattr(module.os,'geteuid',lambda:1234)
    assert module._owned_by_trusted_principal(SimpleNamespace(st_uid=0))
    assert module._owned_by_trusted_principal(SimpleNamespace(st_uid=1234))
    assert not module._owned_by_trusted_principal(SimpleNamespace(st_uid=1235))


@pytest.mark.parametrize('fault',['directory','file'])
def test_inventory_refuses_foreign_owned_sources(chain,monkeypatch,fault):
    foreign_inode=(chain if fault=='directory' else chain/'002_step.sql').stat().st_ino
    trusted=module._owned_by_trusted_principal
    monkeypatch.setattr(
        module,'_owned_by_trusted_principal',
        lambda info: info.st_ino!=foreign_inode and trusted(info),
    )
    with pytest.raises(MigrationError,match='source permissions unsafe'):
        migration_inventory(chain)


@pytest.mark.skipif(os.name!='posix',reason='Native POSIX directory descriptor')
def test_inventory_rejects_path_replacement_after_pinned_scan(chain,monkeypatch):
    original=module._migration_names
    calls=[]
    def replacing(directory_fd):
        names=original(directory_fd)
        calls.append(True)
        if len(calls)==1:
            chain.rename(chain.parent/'original')
            chain.mkdir()
            for number in range(1,4):
                (chain/f'{number:03d}_step.sql').write_text('SELECT 77;')
        return names
    monkeypatch.setattr(module,'_migration_names',replacing)
    with pytest.raises(MigrationError,match='source changed'):
        migration_inventory(chain)
    assert calls==[True,True]


def test_inventory_rejects_earlier_file_change_during_later_read(chain,monkeypatch):
    original=module._read_pinned_migration
    def changing(directory_fd,name):
        result=original(directory_fd,name)
        if name=='002_step.sql':
            (chain/'001_step.sql').write_text('SELECT 77;')
        return result
    monkeypatch.setattr(module,'_read_pinned_migration',changing)
    with pytest.raises(MigrationError,match='source changed'):
        migration_inventory(chain)


def test_newline_normalization_preserves_existing_checksums(chain):
    before=migration_inventory(chain)
    for path in chain.glob('*.sql'):path.write_bytes(path.read_bytes().replace(b';',b';\r\n'))
    after=migration_inventory(chain)
    # Added newlines really change source; converting the same newlines does not.
    assert before!=after
    for path in chain.glob('*.sql'):path.write_bytes(path.read_bytes().replace(b'\r\n',b'\n'))
    assert migration_inventory(chain)==after


@pytest.mark.parametrize('major,isolation,lock',[(15,'read committed',True),(16,'serializable',True),(17,'read committed',False)])
def test_postgres_version_snapshot_and_concurrent_runner_fail_before_ddl(chain,major,isolation,lock):
    from unittest.mock import MagicMock
    connection=MagicMock();connection.dialect.name='postgresql'
    connection.execute.side_effect=lambda statement:Mock(scalar_one=lambda:major*10000 if str(statement)=='SHOW server_version_num' else isolation if str(statement)=='SHOW transaction_isolation' else lock)
    with pytest.raises(MigrationError):apply_migrations(connection,chain)
    connection.exec_driver_sql.assert_not_called()
