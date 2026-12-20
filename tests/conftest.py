"""pytest共通設定。"""

import os
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import Table, insert, select, text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from app.models.project import Project, ProjectMember
    from app.models.requirement import (
        Requirement,
        RequirementDocument,
        RequirementOpenIssue,
        RequirementSection,
        RequirementTargetComment,
    )
    from app.models.task import Board, Task
    from app.models.user import User

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def run_command(command: list[str]) -> None:
    """コマンドをプロジェクトルートで実行する。

    Args:
        command: 実行するコマンド。
    """
    subprocess.run(command, cwd=PROJECT_ROOT, check=True)


def start_test_database() -> None:
    """テスト用PostgreSQLコンテナを起動する。"""
    run_command(["docker", "compose", "--profile", "test", "up", "-d", "postgres_test"])


def wait_for_test_database() -> None:
    """テスト用PostgreSQLが接続可能になるまで待機する。"""
    command = [
        "docker",
        "compose",
        "exec",
        "-T",
        "postgres_test",
        "pg_isready",
        "-U",
        "admin",
        "-d",
        "syncnesto_test",
    ]

    for _ in range(30):
        result = subprocess.run(command, cwd=PROJECT_ROOT, check=False)
        if result.returncode == 0:
            return

        time.sleep(1)

    raise RuntimeError("test database is not ready")


def stop_test_database() -> None:
    """テスト用PostgreSQLコンテナを停止・削除する。"""
    subprocess.run(
        ["docker", "compose", "stop", "postgres_test"],
        cwd=PROJECT_ROOT,
        check=False,
    )
    subprocess.run(
        ["docker", "compose", "rm", "-f", "postgres_test"],
        cwd=PROJECT_ROOT,
        check=False,
    )


def run_migrations() -> None:
    """テストDBへAlembic migrationを適用する。"""
    run_command([sys.executable, "-m", "alembic", "upgrade", "head"])


def pytest_sessionstart() -> None:
    """アプリのimport前にテスト環境変数を読み込む。"""
    if os.environ.get("SYNCNESTO_VERIFY") != "1":
        load_dotenv(PROJECT_ROOT / ".env.test", override=True)
    # 既存の業務テストは認可を検証する。MFA強制はtest_mfaで明示して検証する。
    os.environ["MFA_REQUIRED"] = "false"
    reuse_route_dependency_analysis()


def reuse_route_dependency_analysis() -> None:
    """各テストで作るアプリの、エンドポイント引数の解析結果をプロセス内で再利用する。

    FastAPIはアプリごとに全ルートの引数を初回要求時に解析する。テストは毎回
    create_app()で新しいアプリを作るため、約730ルートの同じ解析で1ケース約1秒を使う。
    解析はpath・endpoint・依存の定義だけで決まるため、同じ組合せの結果だけを再利用する。
    アプリ・ルート・設定・依存の上書きは従来どおりケースごとに作り直す。
    同時実行数の制限を持つ依存は共有状態を持つため再利用しない。
    """
    from fastapi import routing
    from pydantic_core import PydanticUndefined as Undefined

    name = "_build_dependant_with_parameterless_dependencies"
    original = getattr(routing, name, None)
    if original is None or getattr(original, "_verification_cached", False):
        return
    cache: dict = {}

    def cached(*, path, call, dependencies):
        if any(getattr(item, "max_concurrency", None) for item in dependencies):
            return original(path=path, call=call, dependencies=dependencies)
        key = (
            path,
            call,
            tuple(
                (
                    type(item),
                    item.dependency,
                    item.use_cache,
                    item.scope,
                    tuple(getattr(item, "scopes", None) or ()),
                )
                for item in dependencies
            ),
        )
        if key not in cache:
            cache[key] = original(path=path, call=call, dependencies=dependencies)
        return cache[key]

    cached._verification_cached = True  # type: ignore[attr-defined]
    setattr(routing, name, cached)

    original_field = getattr(routing, "create_model_field")
    fields: dict = {}

    def cached_field(
        name, type_, default=Undefined, field_info=None, alias=None, mode="validation"
    ):
        # レスポンス型もアプリごとに同じ定義から作り直される。型情報の指定が
        # ない呼び出しだけを、型・名前・既定値・別名・用途が一致する場合に再利用する。
        try:
            key = (name, type_, default, alias, mode) if field_info is None else None
            hash(key)
        except TypeError:
            key = None
        if key is None:
            return original_field(name, type_, default, field_info, alias, mode)
        if key not in fields:
            fields[key] = original_field(name, type_, default, field_info, alias, mode)
        return fields[key]

    setattr(routing, "create_model_field", cached_field)


@pytest.fixture(scope="session")
def test_database() -> Generator[None, None, None]:
    """DBを使うテストがある場合だけ起動し、終了時に破棄する。"""
    from app.db.session import engine

    if (
        engine.url.host not in {"localhost", "127.0.0.1"}
        or engine.url.database != "syncnesto_test"
        or engine.url.port in {None, 0, 5432}
    ):
        raise pytest.UsageError("通常DB・クラウドDBではテストを実行できません")
    try:
        start_test_database()
        wait_for_test_database()
        run_migrations()
        yield
    finally:
        stop_test_database()


@pytest.fixture(scope="session")
def production_password_hash() -> Generator[object, None, None]:
    """本番設定のハッシュ器を保持し、テスト中は計算量だけ下げた同方式に替える。

    Argon2idの照合はハッシュ文字列内の設定で行うため、本番設定のハッシュも照合できる。
    本番設定そのものは tests/core/test_security.py で推奨値との一致を検証する。
    """
    from pwdlib import PasswordHash
    from pwdlib.hashers.argon2 import Argon2Hasher

    import app.core.security as security

    production = security.password_hash
    security.password_hash = PasswordHash(
        (Argon2Hasher(time_cost=1, memory_cost=1024, parallelism=1),)
    )
    try:
        yield production
    finally:
        security.password_hash = production


@pytest.fixture(autouse=True)
def fast_password_hashing(production_password_hash: object) -> None:
    """全ケースで計算量を下げたArgon2idを使う。"""


@pytest.fixture
def client() -> TestClient:
    """FastAPI TestClientを作成する。

    Returns:
        テスト用FastAPIクライアント。
    """
    from app.main import create_app

    return TestClient(create_app())


@pytest.fixture
def demo_settings(monkeypatch):
    """既存の所有範囲テストに専用接続のfakeを明示して使う。"""
    from app.core.config import settings
    from app.db import session as sessions

    def factory():
        db = sessions.session_local()
        db.info["data_realm"] = "demo"
        return db

    monkeypatch.setattr(
        settings, "demo_database_url", "postgresql://test@localhost/demo"
    )
    monkeypatch.setattr(settings, "demo_secret_key", "d" * 48)
    monkeypatch.setattr(settings, "demo_data_isolated", True)
    for key, value in {
        "demo_aws_region": "ap-southeast-1",
        "demo_aws_access_key_id": "demo-test-access",
        "demo_aws_secret_access_key": "demo-test-secret",
        "demo_aws_s3_bucket_name": "demo-test",
        "demo_aws_s3_endpoint_url": "https://demo-storage.example",
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(sessions, "demo_session_local", factory)
    monkeypatch.setattr("scripts.cleanup_demo.demo_session_local", factory)


@pytest.fixture(autouse=True)
def clean_database(request: pytest.FixtureRequest) -> None:
    """各テストの前にDB内のデータと採番をリセットする。"""
    if request.node.get_closest_marker("no_db"):
        return
    request.getfixturevalue("test_database")
    import app.models  # noqa: F401
    from app.db.base import Base
    from app.db.session import engine

    quote = engine.dialect.identifier_preparer.quote
    names = [quote(table.name) for table in reversed(Base.metadata.sorted_tables)]
    with engine.begin() as connection:
        # 少量データの全表TRUNCATEは表ごとにファイルを作り直すため約90msかかる。
        # 外部キーと不変性triggerを止めたDELETEと採番の初期化で同じ状態へ戻す。
        # 権限がない接続では従来のTRUNCATEへ戻る。
        superuser = connection.execute(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ).scalar()
        if not superuser:
            connection.execute(
                text(f"TRUNCATE TABLE {', '.join(names)} RESTART IDENTITY CASCADE")
            )
            return
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(text("; ".join(f"DELETE FROM {name}" for name in names)))
        # RESTART IDENTITYと同じく、業務テーブルの列が所有する採番だけを戻す。
        connection.execute(
            text(
                "SELECT setval(s.oid, q.seqstart, false) FROM pg_class s "
                "JOIN pg_sequence q ON q.seqrelid = s.oid "
                "JOIN pg_depend d ON d.objid = s.oid "
                "AND d.classid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') "
                "JOIN pg_class t ON t.oid = d.refobjid "
                "WHERE s.relkind = 'S' AND t.relname = ANY(:tables) "
                "AND t.relnamespace = 'public'::regnamespace"
            ),
            {"tables": [table.name for table in Base.metadata.sorted_tables]},
        )


@pytest.fixture(scope="session")
def rbac_seed_cache() -> dict:
    """本物のseedで作成した不変な初期行だけをプロセス内に保管する。"""
    return {}


@pytest.fixture(autouse=True)
def seed_rbac_data(clean_database: None, request: pytest.FixtureRequest) -> None:
    """各テストの前にRBAC初期データを投入する。

    Args:
        clean_database: DBリセットfixture。
    """
    if request.node.get_closest_marker("no_db"):
        return
    from app.db.session import engine, session_local
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.tenant import Tenant
    from app.repositories.rbac import RbacRepository
    from scripts.seed_rbac import seed_roles_and_permissions

    cache = request.getfixturevalue("rbac_seed_cache")
    tables = [
        cast(Table, model.__table__) for model in [Role, Permission, RolePermission]
    ]
    if not cache:
        seed_roles_and_permissions(RbacRepository())
        with engine.connect() as connection:
            for table in tables:
                cache[table.name] = [
                    dict(row) for row in connection.execute(select(table)).mappings()
                ]
    else:
        with engine.begin() as connection:
            for table in tables:
                connection.execute(insert(table), cache[table.name])
                if "id" in table.c and table.c.id.autoincrement is not False:
                    connection.execute(
                        text(
                            "SELECT setval(pg_get_serial_sequence(:name, 'id'), "
                            f'(SELECT max(id) FROM "{table.name}"), true)'
                        ),
                        {"name": table.name},
                    )

    with session_local() as session:
        session.add(Tenant(name="Default Tenant", slug="default"))
        session.commit()


@pytest.fixture
def request_limit_clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """共有カウンターのSQL時刻だけ固定し、実upsertと別Sessionを保持する。"""
    from app.repositories import request_limit

    functions = request_limit.func
    clock = {"seconds": 1_800_000_010}

    class ClockFunctions:
        """時刻以外のSQL関数は元のSQLAlchemy実装へ委譲する。"""

        def __getattr__(self, name: str):
            return getattr(functions, name)

        def clock_timestamp(self):
            """DBが評価するtimestamp式を返す。"""
            return functions.to_timestamp(clock["seconds"])

    monkeypatch.setattr(request_limit, "func", ClockFunctions())
    return clock


@pytest.fixture
def db(request: pytest.FixtureRequest) -> Generator[Session, None, None]:
    """テスト用DBセッションを作成する。

    Yields:
        テスト用DBセッション。
    """
    if request.node.get_closest_marker("no_db"):
        raise pytest.UsageError("no_dbテストではdb fixtureを利用できません")
    from app.db.session import session_local

    session = session_local()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def create_test_user(db: Session) -> Callable[..., "User"]:
    """テスト用ユーザーをDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のemail/name/passwordでユーザーを作成する関数。
    """
    from app.core.security import get_password_hash
    from app.models.tenant import Tenant, TenantMember
    from app.models.user import User
    from app.repositories.rbac import RbacRepository

    def _create_test_user(
        *,
        email: str = "user@example.com",
        name: str = "User Name",
        password: str = "password123",
        system_role: str | None = None,
    ) -> User:
        user = User(
            email=email,
            name=name,
            hashed_password=get_password_hash(password),
        )
        db.add(user)
        db.flush()

        repository = RbacRepository()
        tenant = db.query(Tenant).filter(Tenant.slug == "default").one()
        tenant_role = repository.get_role_by_key_scope(
            db,
            key="tenant_owner" if system_role == "system_admin" else "tenant_member",
            scope="tenant",
        )
        assert tenant_role is not None
        db.add(
            TenantMember(
                tenant_id=tenant.id,
                user_id=user.id,
                role_id=tenant_role.id,
                display_name=user.name,
            )
        )

        if system_role is not None:
            repository = RbacRepository()
            role = repository.get_role_by_key_scope(
                db,
                key=system_role,
                scope="system",
            )
            if role is None:
                raise RuntimeError(f"system role not found: {system_role}")
            repository.assign_role_to_user(db, user=user, role=role)

        db.commit()
        db.refresh(user)
        return user

    return _create_test_user


@pytest.fixture
def create_test_project(db: Session) -> Callable[..., "Project"]:
    """テスト用プロジェクトをDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のname/descriptionでプロジェクトを作成する関数。
    """
    from app.models.project import Project
    from app.models.tenant import Tenant

    def _create_test_project(
        *,
        project_code: str | None = None,
        name: str = "Project Name",
        description: str | None = "Project Description",
        status: str = "active",
    ) -> Project:
        project = Project(
            tenant_id=db.query(Tenant).filter(Tenant.slug == "default").one().id,
            project_code=project_code or f"PRJ-{uuid4().hex[:8].upper()}",
            name=name,
            description=description,
            status=status,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        return project

    return _create_test_project


@pytest.fixture
def assign_project_role(db: Session) -> Callable[..., "ProjectMember"]:
    """テスト用プロジェクトロールをユーザーへ付与するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        プロジェクトメンバーを作成する関数。
    """
    from app.models.project import Project, ProjectMember
    from app.models.user import User
    from app.repositories.rbac import RbacRepository

    def _assign_project_role(
        *,
        user: User,
        project: Project,
        role_key: str,
    ) -> ProjectMember:
        repository = RbacRepository()
        role = repository.get_role_by_key_scope(
            db,
            key=role_key,
            scope="project",
        )
        if role is None:
            raise RuntimeError(f"project role not found: {role_key}")

        member = ProjectMember(
            project_id=project.id,
            user_id=user.id,
            role_id=role.id,
        )
        db.add(member)
        db.commit()
        db.refresh(member)
        return member

    return _assign_project_role


@pytest.fixture
def create_test_requirement_document(
    db: Session,
) -> Callable[..., "RequirementDocument"]:
    """テスト用要件定義書をDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のproject/title/document_codeで要件定義書を作成する関数。
    """
    from app.models.project import Project
    from app.models.requirement import RequirementDocument

    def _create_test_requirement_document(
        *,
        project: Project,
        title: str = "Requirement Document",
        document_code: str | None = None,
        status: str = "draft",
    ) -> RequirementDocument:
        document = RequirementDocument(
            project_id=project.id,
            title=title,
            document_code=document_code or f"RD-{uuid4().hex[:8].upper()}",
            status=status,
        )
        db.add(document)
        db.commit()
        db.refresh(document)
        return document

    return _create_test_requirement_document


@pytest.fixture
def create_test_requirement_section(
    db: Session,
) -> Callable[..., "RequirementSection"]:
    """テスト用要件定義セクションをDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のdocument/title/section_typeでセクションを作成する関数。
    """
    from app.models.requirement import RequirementDocument, RequirementSection

    def _create_test_requirement_section(
        *,
        document: RequirementDocument,
        title: str = "Requirement Section",
        section_type: str = "business",
        content: str | None = None,
        sort_order: int = 0,
        status: str = "draft",
    ) -> RequirementSection:
        section = RequirementSection(
            document_id=document.id,
            title=title,
            section_type=section_type,
            content=content,
            sort_order=sort_order,
            status=status,
        )
        db.add(section)
        db.commit()
        db.refresh(section)
        return section

    return _create_test_requirement_section


@pytest.fixture
def create_test_requirement_open_issue(
    db: Session,
) -> Callable[..., "RequirementOpenIssue"]:
    """テスト用未決事項をDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のdocument/issue_code/titleで未決事項を作成する関数。
    """
    from app.models.requirement import RequirementDocument, RequirementOpenIssue

    def _create_test_requirement_open_issue(
        *,
        document: RequirementDocument,
        issue_code: str | None = None,
        title: str = "Open Issue",
        status: str = "open",
    ) -> RequirementOpenIssue:
        issue = RequirementOpenIssue(
            document_id=document.id,
            issue_code=issue_code or f"ISSUE-{uuid4().hex[:8].upper()}",
            title=title,
            status=status,
        )
        db.add(issue)
        db.commit()
        db.refresh(issue)
        return issue

    return _create_test_requirement_open_issue


@pytest.fixture
def create_test_requirement(db: Session) -> Callable[..., "Requirement"]:
    """テスト用要件をDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のdocument/requirement_code/titleで要件を作成する関数。
    """
    from app.models.requirement import Requirement, RequirementDocument

    def _create_test_requirement(
        *,
        document: RequirementDocument,
        requirement_code: str | None = None,
        title: str = "Requirement",
        requirement_type: str = "functional",
        status: str = "draft",
    ) -> Requirement:
        requirement = Requirement(
            document_id=document.id,
            requirement_code=requirement_code or f"REQ-{uuid4().hex[:8].upper()}",
            requirement_type=requirement_type,
            title=title,
            status=status,
        )
        db.add(requirement)
        db.commit()
        db.refresh(requirement)
        return requirement

    return _create_test_requirement


@pytest.fixture
def create_test_task(db: Session) -> Callable[..., "Task"]:
    """テスト用タスクをDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のproject/task_code/titleでタスクを作成する関数。
    """
    from app.models.project import Project
    from app.models.task import Task

    def _create_test_task(
        *,
        project: Project,
        task_code: str | None = None,
        title: str = "Task",
        status: str = "backlog",
        progress_percent: int = 0,
        tags: list[str] | None = None,
    ) -> Task:
        task = Task(
            project_id=project.id,
            task_code=task_code or f"TASK-{uuid4().hex[:8].upper()}",
            title=title,
            status=status,
            progress_percent=progress_percent,
            tags=tags or [],
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        return task

    return _create_test_task


@pytest.fixture
def create_test_board(db: Session) -> Callable[..., "Board"]:
    """テスト用ボードをDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意のproject/nameでボードを作成する関数。
    """
    from app.models.project import Project
    from app.models.task import Board

    def _create_test_board(
        *,
        project: Project,
        name: str = "Board",
        board_type: str = "kanban",
    ) -> Board:
        board = Board(project_id=project.id, name=name, board_type=board_type)
        db.add(board)
        db.commit()
        db.refresh(board)
        return board

    return _create_test_board


@pytest.fixture
def create_test_requirement_target_comment(
    db: Session,
) -> Callable[..., "RequirementTargetComment"]:
    """テスト用要件定義対象コメントをDBへ直接作成するfixture。

    Args:
        db: テスト用DBセッション。

    Returns:
        任意の対象にコメントを作成する関数。
    """
    from app.models.requirement import (
        RequirementDocument,
        RequirementTargetComment,
    )
    from app.models.user import User

    def _create_test_requirement_target_comment(
        *,
        document: RequirementDocument,
        author: User,
        target_type: str = "document",
        target_id: int | None = None,
        body: str = "Comment",
        parent_comment_id: int | None = None,
        is_resolved: bool = False,
    ) -> RequirementTargetComment:
        comment = RequirementTargetComment(
            document_id=document.id,
            target_type=target_type,
            target_id=target_id or document.id,
            parent_comment_id=parent_comment_id,
            body=body,
            author_id=author.id,
            is_resolved=is_resolved,
        )
        db.add(comment)
        db.commit()
        db.refresh(comment)
        return comment

    return _create_test_requirement_target_comment
