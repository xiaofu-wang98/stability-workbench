"""Initialize the supported database schema and identify delivery databases."""

import sqlite3
from contextlib import closing
from importlib.resources import files
from pathlib import Path

CURRENT_VERSION = 23
APPLICATION_ID = 0x5357424B  # SWBK


def _is_initialized(conn: sqlite3.Connection) -> bool:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    application = conn.execute("PRAGMA application_id").fetchone()[0]
    if (version, application) == (CURRENT_VERSION, APPLICATION_ID):
        return True
    if (version, application) == (0, 0) and not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone():
        return False
    raise ValueError(
        f"Unsupported workbench database (schema {version}). "
        "请选择新的数据目录。此交付版从空库初始化。"
    )


def validate_existing_database(database: Path) -> None:
    """Check existing format before the launcher enables WAL or creates source directories."""
    if not database.exists():
        return
    # The format marker is written before WAL is enabled. Read it without creating WAL sidecars.
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
        _is_initialized(conn)


def initialize_database(conn: sqlite3.Connection) -> None:
    from .platform_catalog import seed_platform_catalog

    conn.execute("BEGIN IMMEDIATE")
    try:
        if not _is_initialized(conn):
            # execute() keeps DDL inside this transaction. executescript() would commit it first.
            text = files("stability_hub").joinpath("schema.sql").read_text(encoding="utf-8")
            pending = ""
            for line in text.splitlines(keepends=True):
                pending += line
                if sqlite3.complete_statement(pending):
                    conn.execute(pending)
                    pending = ""
            if pending.strip():
                raise ValueError("Incomplete SQLite schema statement")
            conn.execute("INSERT INTO workflow_result_clock(singleton, sequence) VALUES (1, 0)")
            conn.execute(
                "INSERT INTO schema_migrations(version, description) VALUES (?, ?)",
                (CURRENT_VERSION, "Workbench delivery schema"),
            )
            seed_platform_catalog(conn)
            conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version={CURRENT_VERSION}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
