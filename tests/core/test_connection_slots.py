"""同時アクセスで、接続を持つ要求同士が互いの接続やスレッドを待ち続けないことを確認する。"""

from collections.abc import Iterator

import anyio
import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db import session as sessions
from app.main import create_app
from tests.helpers.auth import create_session_token


def api_routes(routes) -> Iterator[APIRoute]:
    """includeされたRouterの内側も含めて列挙する。"""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        inner = getattr(route, "original_router", None) or route
        yield from api_routes(getattr(inner, "routes", None) or [])


def calls(dependant: Dependant) -> set:
    """入れ子の依存も含めた関数の集合を返す。"""
    found = {item.call for item in dependant.dependencies}
    return found.union(*(calls(item) for item in dependant.dependencies))


@pytest.mark.no_db
def test_each_request_uses_at_most_one_request_connection() -> None:
    """1件の要求が1つの枠で2本の接続を使うと、同時処理数の上限が意味を失う。"""
    sources = {sessions.get_db, sessions.get_normal_db, sessions.get_demo_db}
    routes = list(api_routes(create_app().routes))
    assert len(routes) > 300
    assert [r.path for r in routes if len(calls(r.dependant) & sources) > 1] == []


@pytest.fixture
def small_pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """要求用の接続を2本に減らし、待ち続けた場合は短時間で失敗させる。"""
    engine = create_engine(
        sessions.engine.url, pool_size=2, max_overflow=0, pool_timeout=3
    )
    monkeypatch.setattr(sessions, "session_local", sessionmaker(bind=engine))
    try:
        yield
    finally:
        sessions.independent_engine(engine).dispose()
        sessions.independent_engine(engine, "limit").dispose()
        engine.dispose()


def test_budgets_do_not_wait_for_request_connections(small_pool: None) -> None:
    """全ての要求用接続が使用中でも、本人確認とメールの回数を確認できる。"""
    from app.services.request_limit import (
        consume_email_request_budget,
        consume_mfa_budget,
        consume_request_budget,
    )

    with sessions.session_local() as first, sessions.session_local() as second:
        first.connection()
        second.connection()
        consume_mfa_budget("user:1", "192.0.2.1")
        consume_email_request_budget("user:1", "192.0.2.1")
        assert consume_request_budget("192.0.2.1", False) == 0


def test_connections_closed_while_idle_are_replaced() -> None:
    """使わない間にDB側から切られた接続を、次の要求へそのまま渡さない。"""
    primary = sessions.engine
    demo = sessions._demo_factory.__wrapped__(
        primary.url.render_as_string(hide_password=False)
    ).kw["bind"]
    admin = create_engine(primary.url)
    try:
        for engine in (primary, sessions.independent_engine(primary, "limit"), demo):
            with engine.connect() as connection:
                pid = connection.scalar(text("SELECT pg_backend_pid()"))
            with admin.connect() as connection:
                assert connection.scalar(
                    text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}
                )
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT pg_backend_pid()")) != pid
    finally:
        demo.dispose()
        admin.dispose()


def test_burst_of_nested_transactions_completes(
    db: Session,
    create_test_user,
    create_test_project,
    assign_project_role,
) -> None:
    """接続数とスレッド数を超える同時要求が、別transactionを開いても全件成功する。"""
    user = create_test_user()
    project = create_test_project()
    assign_project_role(user=user, project=project, role_key="project_admin")
    path = f"/projects/{project.id}/artifact-releases"
    token, _ = create_session_token(user)
    db.close()
    app = create_app()
    statuses: list[int] = []

    async def burst() -> None:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            cookies={settings.auth_cookie_name: token},
            timeout=None,
        ) as client:

            async def fetch() -> None:
                statuses.append((await client.get(path)).status_code)

            with anyio.fail_after(25):
                async with anyio.create_task_group() as group:
                    for _ in range(80):
                        group.start_soon(fetch)

    anyio.run(burst)
    assert statuses == [200] * 80
