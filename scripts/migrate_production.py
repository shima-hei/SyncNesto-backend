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
from sqlalchemy import create_engine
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


def current_revisions(uri: str) -> tuple[str, ...]:
    """管理用の接続で現在のAlembicリビジョンだけを読み取る。"""
    engine = create_engine(
        uri,
        connect_args={
            "sslrootcert": certifi.where(),
            "connect_timeout": 10,
        },
        hide_parameters=True,
    )
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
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
        env=migration_environment(
            "postgresql://127.0.0.1:1/syncnesto?sslmode=verify-full"
        ),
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

    for realm, uri in targets:
        result = migrate(uri)
        if result:
            print(f"{realm} migration failed; deployment stopped.", file=sys.stderr)
            return result
        print(f"{realm} migration completed.")
    return 0


def migration_environment(uri: str) -> dict[str, str]:
    """runtimeの資格情報に依存しないAlembic子プロセスを構成する。"""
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
    return env


def migrate(uri: str) -> int:
    """検査済み接続だけを子プロセスへ渡し、生ログは公開しない。"""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=migration_environment(uri),
        capture_output=True,
        text=True,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
