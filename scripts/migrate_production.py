"""CI専用の管理URIで本番migrationを実行し、資格情報をログに出さない。"""

import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import certifi
from alembic.migration import MigrationContext
from dotenv import dotenv_values
from sqlalchemy import Connection, Engine, create_engine, inspect
from sqlalchemy.exc import OperationalError, SQLAlchemyError


def migration_targets(
    env: dict[str, str], deployed: dict[str, str | None]
) -> list[tuple[str, str]]:
    """通常接続を保持し、デモ専用接続がある場合は両方を先に検査する。"""
    targets = [("normal", env.get("MIGRATION_DATABASE_URL", ""))]
    truthy = {"1", "true", "yes", "on"}
    if any(
        (deployed.get(key) or "").lower() in truthy
        for key in ("DEMO_MODE", "DEMO_DATA_ISOLATED")
    ):
        targets.append(("demo", env.get("DEMO_MIGRATION_DATABASE_URL", "")))
    hosts = set()
    for _realm, uri in targets:
        parsed = urlsplit(uri)
        if (
            parsed.scheme != "postgresql"
            or parsed.username != "syncnesto_owner"
            or not parsed.hostname
            or not parsed.hostname.endswith(".neon.tech")
            or "-pooler" in parsed.hostname
            or parsed.path != "/syncnesto"
            or parse_qs(parsed.query).get("sslmode") != ["verify-full"]
            or parsed.hostname in hosts
        ):
            raise ValueError("Separate verified Neon owner URIs are required")
        hosts.add(parsed.hostname)
    return targets


def read_engine(uri: str) -> Engine:
    """事前確認だけに使う、TLSを検証する接続を作る。"""
    return create_engine(
        uri,
        connect_args={
            "sslrootcert": certifi.where(),
            "connect_timeout": 10,
        },
        hide_parameters=True,
    )


def begin_read_only(connection: Connection) -> None:
    """このtransactionの書き込みを禁止し、長い読み取りも打ち切る。"""
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")


def current_revisions(uri: str) -> tuple[str, ...]:
    """管理用の接続で現在のAlembicリビジョンだけを読み取る。"""
    engine = read_engine(uri)
    try:
        with engine.begin() as connection:
            begin_read_only(connection)
            return MigrationContext.configure(connection).get_current_heads()
    finally:
        engine.dispose()


def check_target(realm: str, uri: str, known_revisions: set[str]) -> bool:
    """接続情報やドライバーの例外本文を出さずに判定する。"""
    try:
        revisions = current_revisions(uri)
    except OperationalError:
        print(
            f"{realm} migration preflight failed to connect or read.", file=sys.stderr
        )
        return False
    except SQLAlchemyError:
        print(
            f"{realm} migration preflight could not read Alembic state.",
            file=sys.stderr,
        )
        return False

    unknown = set(revisions) - known_revisions
    if unknown:
        revision_ids = ", ".join(
            revision if re.fullmatch(r"[0-9a-f]{12}", revision) else "<unrecognized ID>"
            for revision in sorted(unknown)
        )
        print(
            f"{realm} migration preflight found unknown revisions: {revision_ids}.",
            file=sys.stderr,
        )
        return False

    print(f"{realm} migration preflight: {', '.join(revisions) or 'base'}.")
    return True


def count_unmigrated_open_issues(connection: Connection) -> int:
    """Q&Aへ移していない未決事項を、削除済みも含めて数える。廃止後は常に0。"""
    schema = inspect(connection)
    if not schema.has_table("requirement_open_issues"):
        return 0
    query = "SELECT count(*) FROM requirement_open_issues o"
    if schema.has_table("qa_items") and "legacy_open_issue_id" in {
        column["name"] for column in schema.get_columns("qa_items")
    }:
        query += (
            " WHERE NOT EXISTS ("
            "SELECT 1 FROM qa_items q WHERE q.legacy_open_issue_id = o.id)"
        )
    return connection.exec_driver_sql(query).scalar_one()


def check_open_issues(realm: str, uri: str) -> bool:
    """旧テーブルの廃止で止まるDBがないか、どのDBも変更する前に確かめる。

    通常DBだけ廃止が済んでデモDBで止まると、旧版のAPIが動かなくなるため。
    """
    engine = read_engine(uri)
    try:
        with engine.begin() as connection:
            begin_read_only(connection)
            count = count_unmigrated_open_issues(connection)
    except SQLAlchemyError:
        print(f"{realm} open issue check could not read the database.", file=sys.stderr)
        return False
    finally:
        engine.dispose()
    if count:
        print(
            f"{realm} has {count} open issues not migrated to Q&A; "
            "nothing was changed.",
            file=sys.stderr,
        )
        return False
    print(f"{realm} open issue check: no remaining rows.")
    return True


def repository_revisions(root: Path) -> set[str]:
    """アプリ設定を読む履歴を、本番資格情報を使わずに読み込む。"""
    program = """\
import json
from alembic.config import Config
from alembic.script import ScriptDirectory

scripts = ScriptDirectory.from_config(Config("alembic.ini"))
print(json.dumps([script.revision for script in scripts.walk_revisions()]))
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=root,
        env={
            "APP_ENV": "test",
            "DATABASE_URL": "postgresql://127.0.0.1:1/syncnesto",
            "SECRET_KEY": secrets.token_urlsafe(48),
        },
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError("Cannot load the repository migration history")
    return set(json.loads(result.stdout))


def main() -> int:
    """TLSを検証するNeon direct接続だけを許可する。"""
    root = Path(__file__).resolve().parents[1]
    deployed = dotenv_values(root / ".vercel/.env.production.local")
    try:
        targets = migration_targets(dict(os.environ), deployed)
    except ValueError:
        print("Set separate verified production Neon owner URIs.", file=sys.stderr)
        return 2
    try:
        known_revisions = repository_revisions(root)
    except (RuntimeError, ValueError):
        print("Cannot load the repository migration history.", file=sys.stderr)
        return 2
    checked = [check_target(realm, uri, known_revisions) for realm, uri in targets]
    if not all(checked):
        return 2
    # 片方のDBだけに適用しないよう、全てのDBを確かめてから進む。
    ready = [check_open_issues(realm, uri) for realm, uri in targets]
    if not all(ready):
        return 2

    for realm, uri in targets:
        result = migrate(uri)
        if result:
            print(f"{realm} migration failed; deployment stopped.", file=sys.stderr)
            return result
        print(f"{realm} migration completed.")
    return 0


def migrate(uri: str) -> int:
    """検査済み接続だけを子プロセスへ渡し、生ログは公開しない。"""
    env = os.environ.copy()
    env.pop("MIGRATION_DATABASE_URL", None)
    env.pop("DEMO_MIGRATION_DATABASE_URL", None)
    env.update(
        {
            "DATABASE_URL": uri,
            "PGSSLROOTCERT": certifi.where(),
            "APP_ENV": "production",
            # migrationはデモAPIを起動せず、デモ用runtime設定を引き継がない。
            "DEMO_MODE": "false",
            "DEMO_DATABASE_URL": "",
            "DEMO_DATA_ISOLATED": "false",
            "EMAIL_PROVIDER": "disabled",
            "DELETED_DATA_CLEANUP_MODE": "disabled",
            # migrationはJWTを発行せず、アプリの実際の署名キーも必要としない。
            "SECRET_KEY": secrets.token_urlsafe(48),
            "BFF_SHARED_SECRET": secrets.token_urlsafe(48),
            "ALLOWED_HOSTS": "syncnesto-portfolio-api.vercel.app",
            "AUTH_COOKIE_SECURE": "true",
            "CSRF_COOKIE_SECURE": "true",
            "ALLOW_BEARER_TOKEN_RESPONSE": "false",
            "ALLOW_AUTHORIZATION_HEADER": "false",
            "SQL_ECHO": "false",
        }
    )
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=env,
        capture_output=True,
        text=True,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
