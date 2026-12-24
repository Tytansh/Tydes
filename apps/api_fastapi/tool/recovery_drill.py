"""Synthetic PostgreSQL recovery drill. Never accepts a production source/backup.

Only TYDES_TEST_POSTGRES_URL on a loopback host and database tydes_test is
accepted. Two uniquely named databases are created, seeded/restored, compared,
then removed. No provider, push worker, application server or real media runs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import monotonic
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class DrillError(RuntimeError):
    """A deliberately non-sensitive operator error."""


def test_connection(raw: str) -> dict:
    from psycopg.conninfo import conninfo_to_dict
    try:
        info = conninfo_to_dict(raw)
    except Exception:
        raise DrillError('Invalid disposable-test connection; connection details withheld.') from None
    allowed = {'host', 'port', 'user', 'password', 'dbname'}
    if (not raw or set(info)-allowed or info.get('host') not in {'localhost','127.0.0.1','::1'}
            or info.get('dbname') != 'tydes_test' or info.get('user') != 'tydes_test'
            or not info.get('password') or not re.fullmatch(r'[0-9]{1,5}', info.get('port','5432'))
            or not 1 <= int(info.get('port','5432')) <= 65535):
        raise DrillError('Only loopback tydes_test database/user connections are allowed.')
    return dict(info, port=info.get('port','5432'))


def database_connection_info(info: dict, database: str) -> str:
    from psycopg.conninfo import make_conninfo
    return make_conninfo(**dict(info, dbname=database, sslmode='disable',
        hostaddr='::1' if info['host'] == '::1' else '127.0.0.1', connect_timeout='5',
        options='-c statement_timeout=30000 -c lock_timeout=5000'))


def client_environment(info: dict, database: str) -> dict:
    # No inherited production URL, provider secret, PG service/options, passfile
    # or startup script. The test password travels in process env, not argv/logs.
    return {
        'PATH': os.environ.get('PATH',os.defpath), 'LANG': 'C.UTF-8',
        'PGHOST': info['host'], 'PGHOSTADDR': '::1' if info['host']=='::1' else '127.0.0.1',
        'PGPORT': info['port'], 'PGUSER': info['user'], 'PGPASSWORD': info['password'],
        'PGDATABASE': database, 'PGCONNECT_TIMEOUT':'5', 'PGSSLMODE':'disable',
        'PGPASSFILE':os.devnull, 'PGSERVICEFILE':os.devnull,
        'PGOPTIONS':'-c statement_timeout=30000 -c lock_timeout=5000',
    }


def run_client(arguments: list[str], environment: dict) -> None:
    try:
        subprocess.run(arguments, env=environment, check=True, capture_output=True, timeout=90)
    except (OSError, subprocess.SubprocessError):
        # Client errors can contain connection strings. Never print stderr/argv.
        raise DrillError('PostgreSQL backup/restore command failed; details withheld.') from None


def seed_synthetic(conninfo: str) -> None:
    from datetime import date, datetime, timedelta, timezone
    from types import SimpleNamespace
    from psycopg.types.json import Jsonb
    from app.core.community import PostgresCommunityRepository
    from app.core.direct_messages import PostgresDirectMessageRepository
    from app.core.media_uploads import MediaUploadLedger, UploadLimits, UploadReservation
    from app.core.models import Alert, SocialPost, Trip, User
    from app.core.postgres_auth import PostgresAuthRepository
    from app.core.postgres_planning import PostgresPlanningRepository
    from app.core.postgres_social import PostgresSocialRepository
    from app.core.database import database_connection

    auth = PostgresAuthRepository(conninfo)
    social = PostgresSocialRepository(conninfo)
    planning = PostgresPlanningRepository(conninfo)
    community = PostgresCommunityRepository(conninfo)
    # DM transactions need non-autocommit connections, not a live app/global store.
    direct = PostgresDirectMessageRepository(SimpleNamespace(
        _connect=lambda: database_connection(conninfo,autocommit=False), _jsonb=Jsonb))
    ledger = MediaUploadLedger(conninfo)
    now = datetime.now(timezone.utc)
    users = [User(id='drill_'+name,email=name+'@example.com',handle='drill_'+name,
        display_name='Synthetic '+name,home_region='test only',locale='en',email_verified=True)
        for name in ('host','guest')]
    for user in users:
        if not auth.create_account(user.email,'synthetic-unusable-password',user.model_dump(mode='json')):
            raise DrillError('Synthetic account creation failed.')
        auth.create_session_hash('synthetic-session-'+user.id,user.email)
        community.membership('uluwatu',user.id,True,email=user.email)
    social.save_post(SocialPost(id='drill_post',user_id=users[0].id,author_name='Synthetic host',
        post_type='general',body='Synthetic recovery fixture — never published',created_at=now))
    social.set_post_like(users[1].id,'drill_post',True)
    thread = direct.ensure_thread(users[0].id,users[1].id,True)['id']
    direct.send(thread,users[0].id,'Synthetic DM','drill_dm',None,100)
    community.send('uluwatu',users[0],'Synthetic community message','drill_room')
    planning.save_trip(Trip(id='drill_trip',user_id=users[0].id,title='Synthetic trip',
        destination='Fixture',start_date=date.today(),end_date=date.today()+timedelta(days=1)))
    planning.save_alert(Alert(id='drill_alert',user_id=users[0].id,spot_id='synthetic_spot',
        enabled=False,next_check_at=now+timedelta(days=1)))
    # Object pointer/quota state only: no object exists and no storage API is called.
    ledger.reserve(UploadReservation(id='drill_media',user_id=users[0].id,
        client_ip_hash='synthetic',media_type='photo',content_type='image/jpeg',
        thumbnail_content_type=None,expected_bytes=10,expected_thumbnail_bytes=0,
        pending_name='synthetic/pending',final_name='synthetic/final',
        pending_thumbnail_name=None,final_thumbnail_name=None,public_url='',thumbnail_public_url='',
        status='pending',created_at=now,expires_at=now+timedelta(minutes=5),
        storage_provider='chat_r2',purpose='chat',scope_type='community',scope_id='uluwatu'),
        UploadLimits.from_env())


def snapshot(conninfo: str) -> dict:
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    with psycopg.connect(conninfo,row_factory=dict_row) as c:
        tables = [r['tablename'] for r in c.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").fetchall()]
        rows = {}
        for table in tables:
            values = c.execute(sql.SQL('SELECT * FROM public.{}').format(sql.Identifier(table))).fetchall()
            rows[table] = sorted(json.dumps(dict(row),sort_keys=True,default=str) for row in values)
        return {
            'rows': rows,
            'columns': [dict(r) for r in c.execute("""SELECT table_name,column_name,data_type,
                is_nullable,column_default FROM information_schema.columns WHERE table_schema='public'
                ORDER BY table_name,ordinal_position""").fetchall()],
            'constraints': [dict(r) for r in c.execute("""SELECT t.relname AS table_name,
                con.conname,pg_get_constraintdef(con.oid) AS definition FROM pg_constraint con
                JOIN pg_class t ON t.oid=con.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
                WHERE n.nspname='public' ORDER BY t.relname,con.conname""").fetchall()],
            'indexes': [dict(r) for r in c.execute("""SELECT tablename,indexname,indexdef FROM pg_indexes
                WHERE schemaname='public' ORDER BY tablename,indexname""").fetchall()],
            'sequences': [dict(r) for r in c.execute("""SELECT sequencename,last_value FROM pg_sequences
                WHERE schemaname='public' ORDER BY sequencename""").fetchall()],
        }


def verify_restored(conninfo: str) -> None:
    import psycopg
    from app.core.community import PostgresCommunityRepository
    from app.core.models import User
    from app.core.postgres_auth import PostgresAuthRepository
    user = User(id='drill_host',email='host@example.com',display_name='Synthetic host',
        handle='drill_host',home_region='test only',locale='en',email_verified=True)
    room = PostgresCommunityRepository(conninfo)
    row = room.send('uluwatu',user,'After restore','drill_after_restore')
    if row['sequence'] <= 1:
        raise DrillError('Restored message sequence did not advance.')
    # The restored FK must still reject nonexistent accounts.
    try:
        room.membership('uluwatu','missing-account',True,email='missing@example.com')
    except psycopg.errors.ForeignKeyViolation:
        pass
    else:
        raise DrillError('Restored account FK was not enforced.')
    account = PostgresAuthRepository(conninfo).get_account(user.email)
    if not account or account['user']['id'] != user.id:
        raise DrillError('Restored account lookup failed.')


def run_drill(raw: str) -> dict:
    # Refuse ambient production configuration BEFORE importing app repositories.
    if os.environ.get('DATABASE_URL'):
        raise DrillError('Unset DATABASE_URL; this drill accepts only TYDES_TEST_POSTGRES_URL.')
    info = test_connection(raw)
    for client in ('pg_dump','pg_restore'):
        if not shutil.which(client):
            raise DrillError('Install matching PostgreSQL test client tools before running the drill.')
    import psycopg
    from psycopg import sql
    identifier = uuid4().hex
    source, target = 'tydes_drill_source_'+identifier, 'tydes_drill_restore_'+identifier
    created = []
    started = monotonic()
    result = None
    phase = 'creating disposable databases'
    with psycopg.connect(database_connection_info(info,'tydes_test'),autocommit=True) as control:
        try:
            for name in (source,target):
                control.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(name)))
                created.append(name)
            source_info, target_info = (database_connection_info(info,name) for name in (source,target))
            phase = 'seeding synthetic application schemas'
            seed_synthetic(source_info)
            phase = 'snapshotting synthetic source'
            expected = snapshot(source_info)
            with tempfile.TemporaryDirectory(prefix='tydes-synthetic-recovery-') as temporary:
                archive = str(Path(temporary)/'synthetic.dump')
                phase = 'dumping synthetic source'
                run_client(['pg_dump','--format=custom','--no-owner','--no-privileges','--file',archive],
                           client_environment(info,source))
                restore_start = monotonic()
                phase = 'restoring disposable target'
                run_client(['pg_restore','--clean','--if-exists','--no-owner','--no-privileges','--exit-on-error','--dbname',target,archive],
                           client_environment(info,target))
                restore_seconds = round(monotonic()-restore_start,3)
                phase = 'comparing restored state'
                if snapshot(target_info) != expected:
                    raise DrillError('Restored rows/schema/indexes/sequences differ from the synthetic source.')
                verify_restored(target_info)
                result = {'kind':'synthetic_postgres_recovery_not_production',
                    'passed':True,'tables_compared':len(expected['rows']),
                    'rows_compared':sum(map(len,expected['rows'].values())),
                    'constraints_compared':len(expected['constraints']),
                    'indexes_compared':len(expected['indexes']),
                    'restore_seconds':restore_seconds,'total_seconds':round(monotonic()-started,3),
                    'production_backup_verified':False,'external_media_verified':False}
        except DrillError:
            raise
        except Exception as error:
            # A controlled stage/type is useful without exception values, SQL,
            # data rows, credentials, provider URLs or connection strings.
            raise DrillError(f'Synthetic recovery failed while {phase} ({type(error).__name__}); details withheld.') from None
        finally:
            from app.core.database import close_database_pools
            cleanup_failed = False
            try:
                close_database_pools()
            finally:
                # Only exact UUID databases successfully created by this invocation.
                # Never drop the control database or any pre-existing target.
                for name in reversed(created):
                    try:
                        control.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
                    except Exception:
                        cleanup_failed = True
                if cleanup_failed:
                    raise DrillError('Temporary database cleanup incomplete; inspect only this drill server.') from None
    if result is None:
        raise DrillError('Drill did not finish.')
    return dict(result,temporary_databases_removed=True,temporary_dump_removed=True)


def main() -> int:
    try:
        report = run_drill(os.environ.get('TYDES_TEST_POSTGRES_URL',''))
    except Exception as error:
        print(json.dumps({'passed':False,'error':str(error) if isinstance(error,DrillError)
            else 'Synthetic recovery drill failed; database details withheld.'}))
        return 1
    print(json.dumps(report,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
