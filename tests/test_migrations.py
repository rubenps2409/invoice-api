"""Every migration applies to an empty database, reverses cleanly and matches the models.

Uses a scratch database of its own (created and dropped here), never the test or dev ones.
"""

import io
import logging
import os

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from invoice_api.config import settings
from invoice_api.models import Base

SCRATCH = f"invoice_migration_scratch_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"


def _url(database: str) -> str:
    return (
        make_url(settings.DATABASE_URL)
        .set(database=database)
        .render_as_string(hide_password=False)
    )


@pytest.fixture
def scratch(monkeypatch):
    admin = create_engine(_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH}"'))
        conn.execute(text(f'CREATE DATABASE "{SCRATCH}"'))
    # migrations/env.py reads this setting each time a command runs.
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", _url(SCRATCH))
    engine = create_engine(_url(SCRATCH))
    yield engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def config() -> Config:
    return Config("alembic.ini")


def test_there_is_a_single_head(config):
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1


def test_the_whole_chain_goes_up_down_and_up_again(scratch, config):
    command.upgrade(config, "head")
    tables_at_head = set(inspect(scratch).get_table_names())

    command.downgrade(config, "base")
    assert set(inspect(scratch).get_table_names()) <= {"alembic_version"}

    command.upgrade(config, "head")
    assert set(inspect(scratch).get_table_names()) == tables_at_head


def test_every_revision_can_be_reversed_one_step_at_a_time(scratch, config):
    script = ScriptDirectory.from_config(config)
    revisions = [r.revision for r in script.walk_revisions()][::-1]  # oldest first

    for revision in revisions:
        command.upgrade(config, revision)
    for revision in reversed(revisions[:-1]):
        command.downgrade(config, revision)
    command.downgrade(config, "base")


def test_the_migrated_schema_matches_the_models(scratch, config):
    command.upgrade(config, "head")

    with scratch.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)

    assert diff == []


def test_the_database_checks_exist_after_migrating(scratch, config):
    command.upgrade(config, "head")

    checks = {c["name"] for c in inspect(scratch).get_check_constraints("invoices")}

    assert {"ck_invoices_totals_add_up", "ck_invoices_currency_is_iso_shaped"} <= checks


def test_running_a_migration_leaves_the_application_loggers_on(scratch, config):
    logger = logging.getLogger("invoice_api.request")
    command.upgrade(config, "head")

    assert logger.disabled is False


def test_a_percent_sign_in_the_address_is_accepted(monkeypatch, config):
    """Passwords are written percent-encoded there, and the error showed the whole address."""
    address = "postgresql+psycopg://owner:p%40ss@db.example/invoices"
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", address)
    config.output_buffer = io.StringIO()

    command.upgrade(config, "head", sql=True)  # writes the SQL, connects to nothing

    assert config.get_main_option("sqlalchemy.url") == address
    assert "CREATE TABLE" in config.output_buffer.getvalue()
