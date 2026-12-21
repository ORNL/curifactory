import os
import sys
from test.experimental.pipelines.example import add_things

import duckdb
import pytest

from curifactory.experimental import db_tables
from curifactory.experimental.cli import main


def test_db_not_broken_after_failed_pipeline(clear_filesystem, test_manager, capfd):
    """A failed pipeline shouldn't cripple the database with null IDs etc."""

    sys.argv = ["cf", "run", "test.experimental.pipelines.notindefault.invalid_default"]
    main()
    out, err = capfd.readouterr()
    print(out)

    sys.argv = ["cf", "run", "test.experimental.pipelines.notindefault.valid_default"]
    main()
    out, err = capfd.readouterr()
    print(out)

    assert "Execution completed" in out
    assert not test_manager.runs.iloc[0].succeeded
    assert test_manager.runs.iloc[1].succeeded


def test_verify_schemas(clear_filesystem, test_manager):
    """Basic verification should pass."""
    with test_manager.db_connection() as db:
        broken, errors = db_tables.verify_schemas(db)
    assert not broken


def test_verify_schemas_fails_on_wrong_version(base_old_manager):
    """If the database schema isn't the current one, the verify should indicate"""
    with base_old_manager.db_connection() as db:
        broken, errors = db_tables.verify_schemas(db)
    assert broken
    assert len(errors) > 0


def test_migrations_run(base_old_manager):
    """Running database migrations should upgrade the version and db tables should be correct."""
    with base_old_manager.db_connection() as db:
        assert db_tables.get_schema_version(db) == 0
        db_tables.run_migrations(db)
        assert db_tables.get_schema_version(db) == db_tables.SCHEMA_VERSION
        broken, errors = db_tables.verify_schemas(db)
        assert not broken


def test_add_missing_columns_intervention(clear_filesystem, test_manager):
    """Make sure adding missing columns works"""
    with test_manager.db_connection() as db:
        db.sql("ALTER TABLE cf_run DROP COLUMN reference")
        broken, errors = db_tables.verify_schemas(db)
        assert broken
        db_tables.intervention_add_missing_columns(db)
        broken, errors = db_tables.verify_schemas(db)
        assert not broken


def test_update_col_types_intervention(clear_filesystem, test_manager):
    """Make sure updating columns works"""
    with test_manager.db_connection() as db:
        db.sql("ALTER TABLE cf_stage ALTER hash_details TYPE JSON")
        broken, errors = db_tables.verify_schemas(db)
        assert broken
        db_tables.intervention_update_incorrect_types(db)
        broken, errors = db_tables.verify_schemas(db)
        assert not broken


def test_restore_backup_on_failed_migration(clear_filesystem, test_manager):
    # p1 = add_things("p1", num1=2, num2=7)
    # p1.run()

    def failing_migration(db):
        db.sql("DROP TABLE cf_run;")
        return 5 / 0

    with test_manager:
        with test_manager.db_connection() as db:
            with pytest.raises(ZeroDivisionError):
                db_tables._run_migration(db, failing_migration, "failing_migration")

        assert os.path.exists(f"{test_manager.database_path}_bak_pre_failing_migration")

        with duckdb.connect(
            f"{test_manager.database_path}_bak_pre_failing_migration"
        ) as db:
            table_names = db.sql("SHOW TABLES;").df().name.tolist()
            assert "cf_run" in table_names

        with test_manager.db_connection() as db:
            table_names = db.sql("SHOW TABLES;").df().name.tolist()
            assert "cf_run" in table_names
