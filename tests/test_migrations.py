import sqlite3
from contextlib import closing

import pytest

from stability_hub import migrations, platform_catalog
from stability_hub.storage import Store


@pytest.mark.parametrize("version,application", [(1, 0), (23, 0), (0, 0), (99, migrations.APPLICATION_ID)])
def test_previous_or_future_database_is_rejected_without_changes(tmp_path, version, application):
    database = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE sample_test_data(filename TEXT)")
        conn.execute("INSERT INTO sample_test_data VALUES ('original.xlsx')")
        conn.execute(f"PRAGMA user_version={version}")
        conn.execute(f"PRAGMA application_id={application}")
        conn.execute("PRAGMA journal_mode=WAL").fetchone()
    initial_bytes = database.read_bytes()

    with pytest.raises(ValueError, match="请选择新的数据目录"):
        Store(tmp_path)

    assert database.read_bytes() == initial_bytes
    assert set(tmp_path.iterdir()) == {database}


def test_failed_initialization_rolls_back_schema_and_can_retry(tmp_path, monkeypatch):
    def fail(_connection):
        raise sqlite3.OperationalError("test seed failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(platform_catalog, "seed_platform_catalog", fail)
        with pytest.raises(sqlite3.OperationalError, match="test seed failure"):
            Store(tmp_path)

    database = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("PRAGMA application_id").fetchone()[0] == 0
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []
    assert not (tmp_path / "sources").exists()
    Store(tmp_path)


def test_fresh_database_contains_only_current_platform_defaults_and_reopens(tmp_path):
    created = Store(tmp_path)
    store = Store(tmp_path)
    assert created.db == store.db
    with store.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == migrations.CURRENT_VERSION
        assert conn.execute("PRAGMA application_id").fetchone()[0] == migrations.APPLICATION_ID
        assert [row[0] for row in conn.execute("SELECT version FROM schema_migrations")] == [migrations.CURRENT_VERSION]
        assert conn.execute("SELECT COUNT(*) FROM workflow_projects").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM platform_categories").fetchone()[0] == 6
        assert conn.execute("SELECT sequence FROM workflow_result_clock").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO effective VALUES ('slot', 'missing-observation')")
