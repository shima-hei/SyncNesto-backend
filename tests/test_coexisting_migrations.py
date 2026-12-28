"""公開前migrationも通常とデモの接続を取り違えない。"""

from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy.exc import InternalError

from scripts import migrate_production as migration

NORMAL = "postgresql://syncnesto_owner:test@ep-normal.neon.tech/syncnesto?sslmode=verify-full"
DEMO = (
    "postgresql://syncnesto_owner:test@ep-demo.neon.tech/syncnesto?sslmode=verify-full"
)


@pytest.mark.no_db
def test_normal_target_is_preserved_and_demo_is_added_when_configured():
    env = {"MIGRATION_DATABASE_URL": NORMAL, "DEMO_MIGRATION_DATABASE_URL": DEMO}
    assert migration.migration_targets(env, {}) == [("normal", NORMAL)]
    assert migration.migration_targets(env, {"DEMO_MODE": "true"}) == [
        ("normal", NORMAL),
        ("demo", DEMO),
    ]
    assert migration.migration_targets(
        env, {"DEMO_MODE": "false", "DEMO_DATA_ISOLATED": "true"}
    ) == [("normal", NORMAL), ("demo", DEMO)]


@pytest.mark.no_db
@pytest.mark.parametrize(
    "demo",
    [
        "",
        NORMAL,
        DEMO.replace("verify-full", "require"),
        DEMO.replace("ep-demo", "ep-demo-pooler"),
        DEMO.replace("syncnesto_owner", "syncnesto_app"),
    ],
)
def test_invalid_demo_target_stops_before_any_migration(demo, monkeypatch):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", NORMAL)
    monkeypatch.setenv("DEMO_MIGRATION_DATABASE_URL", demo)
    monkeypatch.setattr(migration, "dotenv_values", lambda _: {"DEMO_MODE": "true"})
    monkeypatch.setattr(
        migration, "migrate", lambda _: pytest.fail("Must validate both targets first")
    )
    assert migration.main() == 2


@pytest.mark.no_db
def test_both_database_revisions_are_checked_before_any_migration(monkeypatch, capsys):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", NORMAL)
    monkeypatch.setenv("DEMO_MIGRATION_DATABASE_URL", DEMO)
    monkeypatch.setattr(migration, "dotenv_values", lambda _: {"DEMO_MODE": "true"})
    known = "c71a8d9320ef"
    events = []

    def read(uri):
        events.append(("read", uri))
        return (known,) if uri == NORMAL else ("d15c0badcafe",)

    monkeypatch.setattr(migration, "current_revisions", read)
    monkeypatch.setattr(
        migration, "migrate", lambda uri: events.append(("migrate", uri))
    )
    assert migration.main() == 2
    assert events == [("read", NORMAL), ("read", DEMO)]
    messages = capsys.readouterr()
    assert f"normal migration preflight: {known}" in messages.out
    assert (
        "demo migration preflight found unknown revisions: d15c0badcafe" in messages.err
    )
    assert "neon.tech" not in messages.out + messages.err


@pytest.mark.no_db
def test_database_connection_failure_keeps_raw_driver_error_private(
    monkeypatch, capsys
):
    def fail(_):
        raise migration.OperationalError(
            "private endpoint", None, Exception("driver error")
        )

    monkeypatch.setattr(migration, "current_revisions", fail)
    assert migration.check_target("normal", NORMAL, set()) is False
    assert (
        capsys.readouterr().err
        == "normal migration preflight failed to connect or read.\n"
    )


@pytest.mark.no_db
def test_repository_history_loads_without_application_environment(monkeypatch):
    for key in ("DATABASE_URL", "SECRET_KEY", "BFF_SHARED_SECRET"):
        monkeypatch.delenv(key, raising=False)
    assert {"c71a8d9320ef", "7d85a4c319be"} <= migration.repository_revisions(
        Path.cwd()
    )


@pytest.mark.no_db
@pytest.mark.parametrize("remaining", [NORMAL, DEMO, None])
def test_no_database_is_migrated_while_any_open_issue_remains(
    remaining, monkeypatch, capsys
):
    """デモ側だけに残っていても、通常DBの廃止を始めない。"""
    monkeypatch.setenv("MIGRATION_DATABASE_URL", NORMAL)
    monkeypatch.setenv("DEMO_MIGRATION_DATABASE_URL", DEMO)
    monkeypatch.setattr(migration, "dotenv_values", lambda _: {"DEMO_MODE": "true"})
    monkeypatch.setattr(migration, "repository_revisions", lambda _: {"c71a8d9320ef"})
    monkeypatch.setattr(migration, "current_revisions", lambda _: ("c71a8d9320ef",))
    monkeypatch.setattr(migration, "read_engine", StubEngine)
    monkeypatch.setattr(migration, "begin_read_only", lambda _: None)
    monkeypatch.setattr(
        migration, "count_unmigrated_open_issues", lambda uri: int(uri == remaining)
    )
    migrated = []
    monkeypatch.setattr(migration, "migrate", lambda uri: migrated.append(uri) or 0)

    assert migration.main() == (2 if remaining else 0)
    assert migrated == ([] if remaining else [NORMAL, DEMO])
    messages = capsys.readouterr()
    assert ("not migrated to Q&A" in messages.err) is bool(remaining)
    assert "neon.tech" not in messages.out + messages.err


class StubEngine:
    """接続せず、接続先だけを確認処理へ渡す。"""

    def __init__(self, uri: str) -> None:
        self.uri = uri

    @contextmanager
    def begin(self):
        yield self.uri

    def dispose(self) -> None:
        pass


def test_unmigrated_open_issues_are_counted_in_each_schema(db):
    """廃止後・移行先の列がある版・列がない版で、残りの件数を数える。"""
    count = migration.count_unmigrated_open_issues
    connection = db.connection()
    assert count(connection) == 0  # 廃止後はテーブルがない

    connection.exec_driver_sql("CREATE TABLE requirement_open_issues (id integer)")
    connection.exec_driver_sql("INSERT INTO requirement_open_issues VALUES (1), (2)")
    assert count(connection) == 2

    connection.exec_driver_sql("ALTER TABLE qa_items RENAME TO qa_items_source")
    connection.exec_driver_sql("CREATE TABLE qa_items (legacy_open_issue_id integer)")
    connection.exec_driver_sql("INSERT INTO qa_items VALUES (1)")
    assert count(connection) == 1

    connection.exec_driver_sql("ALTER TABLE qa_items DROP legacy_open_issue_id")
    assert count(connection) == 2
    db.rollback()


def test_preflight_connection_rejects_writes(db):
    """事前確認の接続では、誤って書き込んでも拒否される。"""
    connection = db.connection()
    migration.begin_read_only(connection)
    with pytest.raises(InternalError, match="read-only"):
        connection.exec_driver_sql("CREATE TABLE preflight_write (id integer)")
    db.rollback()
