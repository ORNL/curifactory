"""Functions to manage/create/update curifactory store database tables."""

import os
import shutil

import duckdb

import curifactory.experimental as cf

SCHEMA_VERSION = 20261220

SCHEMAS = {
    "cf_run": [
        "id UUID",
        "reference VARCHAR",
        "pipeline_class VARCHAR",
        "pipeline_name VARCHAR",
        "run_number INTEGER",
        "start_time TIMESTAMP",
        "end_time TIMESTAMP",
        "succeeded BOOLEAN",
        "exception VARCHAR",
        "exception_stack VARCHAR",
        "commit VARCHAR",
        "dirty BOOLEAN",
        "hostname VARCHAR",
        "user VARCHAR",
        "notes VARCHAR",
        "hash VARCHAR",
        "params JSON",
        "target_id UUID",
        "host_env JSON",
        "conda_env VARCHAR",
        "pip_env VARCHAR",
        "git_diff VARCHAR",
        "cli VARCHAR",
        "global_config JSON",
        "PRIMARY KEY (id)",
    ],
    "cf_stage": [
        "id UUID",
        "run_id UUID",
        "func_name VARCHAR",
        "start_time TIMESTAMP",
        "end_time TIMESTAMP",
        "params JSON",
        "hash VARCHAR",
        "hash_details VARCHAR",
        "func_module VARCHAR",
        "docstring VARCHAR",
        "PRIMARY KEY (id)",
    ],
    "cf_artifact": [
        "id UUID",
        "stage_id UUID",
        "run_id UUID",
        "name VARCHAR",
        "hash VARCHAR",
        "generated_time TIMESTAMP",
        "artifact_type VARCHAR",
        "cacher_type VARCHAR",
        "cacher_module VARCHAR",
        "cacher_params JSON",
        "reportable BOOLEAN",
        "extra_metadata JSON",
        "repr VARCHAR",
        "is_list BOOLEAN",
        "PRIMARY KEY (id)",
    ],
    "cf_run_stage": [
        "run_id UUID",
        "stage_id UUID",
        "PRIMARY KEY (run_id, stage_id)",
    ],
    "cf_stage_input": [
        "stage_id UUID",
        "artifact_id UUID",
        "arg_index INTEGER",
        "arg_name VARCHAR",
        "stage_dependency_id UUID",
        "PRIMARY KEY (stage_id, artifact_id)",
    ],
    "cf_stage_input_stage": [
        "stage_id UUID",
        "stage_dependency_id UUID",
        "PRIMARY KEY (stage_id, stage_dependency_id)",
    ],
    "cf_run_artifact": [
        "run_id UUID",
        "artifact_id UUID",
        "PRIMARY KEY (run_id, artifact_id)",
    ],
    "cf_meta": ["schema_version INTEGER"],
}


def ensure_tables(db, prefix: str = ""):
    for table, cols in SCHEMAS.items():
        cols_str = ",\n".join(cols)
        db.sql(
            f"""
            CREATE TABLE IF NOT EXISTS {prefix}{table} (
                {cols_str}
            );
        """
        )
    if get_schema_version(db) == 0:
        db.sql(f"INSERT INTO cf_meta (schema_version) VALUES ({SCHEMA_VERSION})")


def verify_schemas(db):
    broken = False
    errors = {}
    table_names = db.sql("SHOW TABLES;").df().name.tolist()
    for table, cols in SCHEMAS.items():

        if table not in table_names:
            broken = True
            if table not in errors:
                errors[table] = []
            errors[table].append((table, "missing table"))
            continue

        existing_cols = (
            db.sql(f"SELECT column_name, column_type, key FROM (DESCRIBE {table})").df()
            # .column_name.values
        )
        existing_col_names = existing_cols.column_name.tolist()
        existing_col_types = existing_cols.column_type.tolist()
        for col in cols:
            if col.startswith("PRIMARY KEY"):
                schema_keys_str = col[col.index("(") + 1 : col.index(")")]
                schema_keys = [key.strip() for key in schema_keys_str.split(",")]
                for key in schema_keys:
                    rows = existing_cols[existing_cols.column_name == key]
                    if len(rows) > 0 and rows["key"].tolist()[0] != "PRI":
                        if table not in errors:
                            errors[table] = []
                        errors[table].append((key, "missing primary key"))
                        broken = True
                for name in existing_cols[
                    existing_cols.key == "PRI"
                ].column_name.tolist():
                    if name not in schema_keys:
                        if table not in errors:
                            errors[table] = []
                        errors[table].append((name, "extra primary key"))
                        broken = True
            else:
                col_name = col[: col.index(" ")]
                col_type = col[col.index(" ") + 1 :]
                if col_name not in existing_col_names:
                    if table not in errors:
                        errors[table] = []
                    errors[table].append((col_name, "missing"))
                    broken = True
                else:
                    current_type = existing_col_types[
                        existing_col_names.index(col_name)
                    ]
                    if col_type != current_type:
                        if table not in errors:
                            errors[table] = []
                        errors[table].append(
                            (col_name, "type_mismatch", f"{current_type}!={col_type}")
                        )
                        broken = True
    return broken, errors


def intervention_add_missing_columns(db):
    broken, errors = verify_schemas(db)
    if not broken:
        return
    for table in errors:
        for error in errors[table]:
            if error[1] == "missing":
                col_name = error[0]
                # find the column in schema
                for col in SCHEMAS[table]:
                    if col[: col.index(" ")] == col_name:
                        print(f"\tAdding missing column {col}")
                        db.sql(f"ALTER TABLE {table} ADD COLUMN {col}")


def intervention_update_incorrect_types(db):
    broken, errors = verify_schemas(db)
    if not broken:
        return
    for table in errors:
        for error in errors[table]:
            if error[1] == "type_mismatch":
                col_name = error[0]
                type_switcher = error[2]
                target_type = type_switcher[type_switcher.index("!=") + 2 :]
                print(f"\tCasting column {col_name} type to {target_type}")
                db.sql(f"ALTER TABLE {table} ALTER {col_name} TYPE {target_type}")


# TODO: intervention for setting primary keys


def get_schema_version(db) -> int:
    try:
        schema_version = (
            db.sql("SELECT MAX(schema_version) FROM cf_meta").limit(1).fetchall()[0][0]
        )
    except duckdb.CatalogException:
        schema_version = 1
    if schema_version is None:
        schema_version = 0
    return schema_version


def run_migrations(db):
    from curifactory.experimental import db_migrations

    starting_version = get_schema_version(db)
    for migration_version, migration in db_migrations.MIGRATIONS.items():
        if migration_version > starting_version:
            _run_migration(db, migration, migration_version)


def _run_migration(db, migration, migration_version):
    """Run a migration _safely_ by backing up the database beforehand and restoring on any errors."""
    # this function is separate to make it easier to test
    db_names = db.sql("SHOW DATABASES;").df().database_name.tolist()
    db_name = db_names[0]  # it should just be the main store
    bak_path = f"{cf.get_manager().database_path}_bak_pre_{migration_version}"
    db.execute(
        f"""
        ATTACH '{bak_path}' as backup;
        COPY FROM DATABASE {db_name} TO backup;
        DETACH backup;
    """
    )

    try:
        cf.get_manager().logger.info(f"Running migration {migration_version}...")
        migration(db)
    except:  # noqa:E722
        cf.get_manager().logger.error("Migration failed, restoring backup")
        cf.get_manager().logger.error(
            f"Copying {bak_path} to {cf.get_manager().database_path}"
        )
        os.remove(f"{cf.get_manager().database_path}")
        shutil.copy(bak_path, cf.get_manager().database_path)
        if os.path.exists(f"{cf.get_manager().database_path}.wal"):
            os.remove(f"{cf.get_manager().database_path}.wal")
        raise


FIXES = {
    "add_missing_columns": intervention_add_missing_columns,
    "update_incorrect_types": intervention_update_incorrect_types,
}
