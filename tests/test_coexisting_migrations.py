"""公開前migrationも通常とデモの接続を取り違えない。"""

from pathlib import Path

import pytest

from scripts import migrate_production as migration

pytestmark = pytest.mark.no_db
NORMAL = "postgresql://syncnesto_owner:test@ep-normal.neon.tech/syncnesto?sslmode=verify-full"
DEMO = (
    "postgresql://syncnesto_owner:test@ep-demo.neon.tech/syncnesto?sslmode=verify-full"
)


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


def test_repository_history_loads_without_application_environment(monkeypatch):
    for key in ("DATABASE_URL", "SECRET_KEY", "BFF_SHARED_SECRET"):
        monkeypatch.delenv(key, raising=False)
    assert {"c71a8d9320ef", "7d85a4c319be"} <= migration.repository_revisions(
        Path.cwd()
    )
