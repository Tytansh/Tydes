"""Safety guards and the separately gated disposable-database recovery drill."""
import json
import os
import subprocess
import sys

import pytest

from tool import recovery_drill as drill

TEST_URL = 'postgresql://tydes_test:test-only-password@127.0.0.1:5432/tydes_test'


@pytest.mark.parametrize('url', [
    '', 'not a URL',
    'postgresql://tydes_test:test-only-password@production.example.com/tydes_test',
    'postgresql://tydes_test:test-only-password@localhost/production',
    'postgresql://postgres:test-only-password@localhost/tydes_test',
    'postgresql://tydes_test@localhost/tydes_test',
    TEST_URL+'?options=-csearch_path=customer_data',
    TEST_URL+'?hostaddr=8.8.8.8',
    TEST_URL+'?service=production',
    'host=localhost dbname=tydes_test user=tydes_test password=fake port=0',
    'host=localhost dbname=tydes_test user=tydes_test password=fake port=65536',
])
def test_non_disposable_connections_are_rejected_without_disclosing_input(url):
    with pytest.raises(drill.DrillError) as error:
        drill.test_connection(url)
    assert 'test-only-password' not in str(error.value)
    assert 'production.example.com' not in str(error.value)


@pytest.mark.parametrize('host',['localhost','127.0.0.1','::1'])
def test_only_explicit_loopback_test_parameters_are_allowed(host):
    info = drill.test_connection(f'host={host} dbname=tydes_test user=tydes_test password=fake')
    assert info['host'] == host
    assert info['port'] == '5432'


def test_client_process_does_not_inherit_production_configuration(monkeypatch):
    for key in ('DATABASE_URL','BUNNY_STREAM_API_KEY','PGSERVICE','PGOPTIONS','PGHOSTADDR'):
        monkeypatch.setenv(key,'DO-NOT-INHERIT')
    env = drill.client_environment(drill.test_connection(TEST_URL),'tydes_drill_source_'+'a'*32)
    assert 'DO-NOT-INHERIT' not in str(env)
    assert 'DATABASE_URL' not in env and 'BUNNY_STREAM_API_KEY' not in env
    assert env['PGHOSTADDR'] == '127.0.0.1'
    assert env['PGPASSWORD'] == 'test-only-password'


def test_ambient_application_database_refuses_before_connecting(monkeypatch):
    monkeypatch.setenv('DATABASE_URL','postgresql://private-value-must-not-appear')
    monkeypatch.setattr(drill,'test_connection',lambda *_: pytest.fail('Must not even parse/connect'))
    with pytest.raises(drill.DrillError,match='Unset DATABASE_URL'):
        drill.run_drill(TEST_URL)


def test_client_failure_is_bounded_and_never_prints_stderr_or_password(monkeypatch):
    def fail(arguments,**kwargs):
        assert kwargs['timeout'] == 90
        assert kwargs['capture_output'] is True
        assert 'test-only-password' not in str(arguments)
        raise subprocess.CalledProcessError(1,arguments,stderr='test-only-password private error')
    monkeypatch.setattr(subprocess,'run',fail)
    with pytest.raises(drill.DrillError) as error:
        drill.run_client(['pg_dump','--format=custom'],drill.client_environment(drill.test_connection(TEST_URL),'synthetic'))
    assert 'test-only-password' not in str(error.value)
    assert 'private error' not in str(error.value)


def test_synthetic_seed_builds_valid_real_models_without_any_provider_or_database(monkeypatch):
    from app.core import community, direct_messages, media_uploads, postgres_auth, postgres_social, postgres_planning
    posts, alerts, trips, accounts, reservations = [], [], [], [], []
    class FakeRepository:
        def __init__(self,*_,**kw): pass
        def create_account(self,email,password_hash,user_payload):
            accounts.append(user_payload)
            return True
        def create_session_hash(self,*_): pass
        def membership(self,*_,**kw): pass
        def send(self,*_): pass
        def set_post_like(self,*_): pass
        def save_post(self,post): posts.append(post)
        def save_alert(self,alert): alerts.append(alert)
        def save_trip(self,trip): trips.append(trip)
        def reserve(self,reservation,limits): reservations.append(reservation)
        def ensure_thread(self,*_): return {'id':'synthetic_thread'}
    for module,name in ((community,'PostgresCommunityRepository'),
            (direct_messages,'PostgresDirectMessageRepository'),(media_uploads,'MediaUploadLedger'),
            (postgres_auth,'PostgresAuthRepository'),(postgres_social,'PostgresSocialRepository'),
            (postgres_planning,'PostgresPlanningRepository')):
        monkeypatch.setattr(module,name,FakeRepository)
    drill.seed_synthetic('never-connect-to-this')
    assert len(accounts) == 2 and posts[0].post_type == 'general'
    assert trips[0].user_id == accounts[0]['id']
    assert alerts[0].enabled is False
    assert reservations[0].scope_type == 'community' and reservations[0].public_url == ''


def test_cli_rejects_missing_test_config_even_with_an_ambient_production_url():
    env = dict(os.environ,DATABASE_URL='postgresql://do-not-contact.invalid/production')
    env.pop('TYDES_TEST_POSTGRES_URL',None)
    result = subprocess.run([sys.executable,'tool/recovery_drill.py'],env=env,
        capture_output=True,text=True,timeout=20)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report['passed'] is False
    assert 'do-not-contact' not in result.stdout+result.stderr


@pytest.mark.parametrize('cleanup_failure',[False,True])
def test_failed_dump_still_attempts_both_owned_database_cleanups(monkeypatch,cleanup_failure):
    import psycopg
    from app.core import database
    monkeypatch.delenv('DATABASE_URL',raising=False)
    commands = []
    class Control:
        def __enter__(self): return self
        def __exit__(self,*_): return False
        def execute(self,query):
            statement = query.as_string()
            commands.append(statement)
            if cleanup_failure and statement.startswith('DROP DATABASE "tydes_drill_restore_'):
                raise RuntimeError('private database details')
    monkeypatch.setattr(psycopg,'connect',lambda *_,**kw: Control())
    monkeypatch.setattr(drill.shutil,'which',lambda name: '/test-only/'+name)
    monkeypatch.setattr(drill,'seed_synthetic',lambda _: None)
    monkeypatch.setattr(drill,'snapshot',lambda _: {'rows':{}})
    closed = []
    monkeypatch.setattr(database,'close_database_pools',lambda: closed.append(True))
    def fail(*_): raise drill.DrillError('Synthetic dump failed')
    monkeypatch.setattr(drill,'run_client',fail)
    with pytest.raises(drill.DrillError,match='cleanup incomplete' if cleanup_failure else 'dump failed'):
        drill.run_drill(TEST_URL)
    created = [q.split('"')[1] for q in commands if q.startswith('CREATE DATABASE')]
    removed = [q.split('"')[1] for q in commands if q.startswith('DROP DATABASE')]
    assert len(created) == 2 and removed == list(reversed(created))
    assert 'tydes_test' not in removed
    assert closed == [True]


def test_actual_synthetic_dump_restore_and_cleanup():
    url = os.getenv('TYDES_TEST_POSTGRES_URL','')
    if not url:
        pytest.skip('Requires disposable loopback PostgreSQL plus matching pg_dump/pg_restore')
    info = drill.test_connection(url)
    import psycopg
    control = drill.database_connection_info(info,'tydes_test')
    def databases():
        with psycopg.connect(control) as c:
            return {r[0] for r in c.execute("SELECT datname FROM pg_database WHERE datname LIKE 'tydes_drill_%'")}
    before = databases()
    env = dict(os.environ)
    env.pop('DATABASE_URL',None)
    result = subprocess.run([sys.executable,'tool/recovery_drill.py'],env=env,
        capture_output=True,text=True,timeout=180)
    assert result.returncode == 0, result.stdout
    report = json.loads(result.stdout)
    assert report['kind'] == 'synthetic_postgres_recovery_not_production'
    assert report['passed'] is True and report['tables_compared'] >= 15
    assert report['rows_compared'] >= 10
    assert report['constraints_compared'] >= 5 and report['indexes_compared'] >= 10
    assert report['temporary_databases_removed'] and report['temporary_dump_removed']
    assert report['production_backup_verified'] is False
    assert report['external_media_verified'] is False
    assert databases() == before
