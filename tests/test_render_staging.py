"""Local tests for staging isolation and the Render service contract."""
import pytest
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from waitress.adjustments import Adjustments

from app import create_app
from config import settings
from extensions import db
from models import ClinicalWorkflow, IntakeCase, IntakeSubmission


@pytest.fixture
def staging_settings(monkeypatch):
    ref = 's' * 20
    password = 'synthetic-staging-only'
    url = URL.create(
        'postgresql', username=f'ramosolo_staging_web.{ref}', password=password,
        host='aws-0-eu-west-1.pooler.supabase.com', port=5432, database='postgres',
        query={'sslmode': 'verify-full', 'sslrootcert': '/etc/secrets/supabase-staging-ca.crt'},
    ).render_as_string(hide_password=False)
    env = {
        'APP_ENV': 'production', 'RAMOSOLO_STAGING': '1', 'PUBLIC_INSTITUTION_ID': '17',
        'FLASK_SECRET_KEY': 'synthetic-key-long-enough-for-this-test', 'FLASK_DEBUG': '0',
        'STAGING_SUPABASE_PROJECT_REF': ref, 'PRACTICE_SUPABASE_PROJECT_REF': 'p' * 20,
        'DATABASE_URL': url, 'SUPABASE_DB_URL': url, 'DB_SCHEMA': 'ramosolo',
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


def test_staging_accepts_an_explicit_restricted_tls_session_pooler(staging_settings):
    config = settings()
    assert config['RAMOSOLO_STAGING'] and config['PRODUCTION']
    assert config['SQLALCHEMY_DATABASE_URI'].startswith('postgresql+psycopg://ramosolo_staging_web.')


@pytest.mark.parametrize('setting,value', [
    ('DATABASE_URL', ''),
    ('PRACTICE_SUPABASE_PROJECT_REF', 's' * 20),
    ('STAGING_SUPABASE_PROJECT_REF', 'p' * 20),
    ('PUBLIC_INSTITUTION_ID', ''),
    ('APP_ENV', 'test'),
])
def test_staging_refuses_unsafe_or_missing_configuration(staging_settings, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    with pytest.raises(RuntimeError) as failure:
        settings()
    assert 'synthetic-staging-only' not in str(failure.value)


@pytest.mark.parametrize('old,new', [
    ('ramosolo_staging_web.', 'postgres.'),
    (':5432/', ':6543/'),
    ('verify-full', 'require'),
    ('verify-full', 'verify-full&hostaddr=192.0.2.2'),
    ('sslrootcert=', 'other='),
    ('pooler.supabase.com', 'pooler.example.test'),
])
def test_staging_rejects_mismatched_dsn_without_printing_it(staging_settings, monkeypatch, old, new):
    monkeypatch.setenv('DATABASE_URL', staging_settings['DATABASE_URL'].replace(old, new))
    with pytest.raises(RuntimeError, match='restricted staging session-pooler') as failure:
        settings()
    assert 'synthetic-staging-only' not in str(failure.value)


def test_staging_notice_errors_and_schema_baseline_use_synthetic_database():
    app = create_app({'TESTING': True, 'RAMOSOLO_STAGING': True,
                      'SQLALCHEMY_DATABASE_URI': 'sqlite://', 'SQLALCHEMY_ENGINE_OPTIONS': {}})
    @app.get('/synthetic-database-failure')
    def database_failure():
        raise SQLAlchemyError('synthetic database failure')

    client = app.test_client()
    for path, status in [('/', 200), ('/book', 200), ('/auth/login', 200), ('/unavailable-page', 404),
                         ('/synthetic-database-failure', 503)]:
        response = client.get(path)
        assert response.status_code == status and 'Staging — synthetic data only' in response.text
        assert response.headers['X-Robots-Tag'] == 'noindex, nofollow'
    with app.app_context():
        db.create_all()
        for model in (ClinicalWorkflow, IntakeCase, IntakeSubmission):
            model.__table__.drop(db.engine)
        assert app.test_cli_runner().invoke(args=['check-connections']).exit_code == 0
        app.config['PATIENT_INTAKE_ENABLED'] = True
        required = app.test_cli_runner().invoke(args=['check-connections'])
        assert required.exit_code != 0 and 'intake_cases (table)' in required.output


def test_misconfigured_staging_does_not_load_dotenv(staging_settings, monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    monkeypatch.setattr('app.load_dotenv', lambda: pytest.fail('Staging attempted to load dotenv.'))
    with pytest.raises(RuntimeError, match='Staging requires production settings'):
        create_app()


def test_waitress_understands_render_proxy_options():
    options, _ = Adjustments.parse_args([
        '--listen=0.0.0.0:10000', '--trusted-proxy=*', '--trusted-proxy-count=1',
        '--trusted-proxy-headers=x-forwarded-for x-forwarded-proto', '--call',
        'wsgi:create_production_app',
    ])
    options.pop('call')
    options.pop('help')
    config = Adjustments(**options)
    assert [address[-1] for address in config.listen] == [('0.0.0.0', 10000)]
    assert config.trusted_proxy_count == 1
    assert config.trusted_proxy_headers == {'x-forwarded-for', 'x-forwarded-proto'}


def test_production_staging_requires_an_authenticator_key():
    with pytest.raises(RuntimeError, match='Configure a valid AUTH_MFA_KEY'):
        create_app({'PRODUCTION': True, 'RAMOSOLO_STAGING': True, 'AUTH_MFA_KEY': '',
                    'TRUSTED_HOSTS': ['staging.example.test']})
