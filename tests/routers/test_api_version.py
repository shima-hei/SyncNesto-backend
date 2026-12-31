from datetime import UTC, datetime

import pytest

from app.core.config import settings


@pytest.mark.no_db
def test_api_versions_keep_contract_and_exclude_operational_routes(client, monkeypatch):
    legacy = client.get("/openapi.json")
    v1 = client.get("/v1/openapi.json")
    assert legacy.status_code == v1.status_code == 200
    assert v1.json()["servers"] == [{"url": "/v1"}]
    legacy_paths = legacy.json()["paths"]
    assert "/projects/{project_id}/tasks" in legacy_paths
    assert not any(path.startswith("/v1/") for path in legacy_paths)
    assert v1.json()["paths"] == {
        path: operation for path, operation in legacy_paths.items() if path != "/"
    }

    monkeypatch.setattr(settings, "bff_shared_secret", "s" * 48)
    assert client.get("/v1/auth/me").status_code == 403
    headers = {"X-Syncnesto-BFF-Key": settings.bff_shared_secret}
    for path in (
        "/v1/",
        "/v1/mcp",
        "/v1/oauth/token",
        "/v1/.well-known/oauth-authorization-server",
        "/v1/integrations/mcp/catalog",
        "/v1/internal/demo/cleanup",
        "/v1/internal/trash/cleanup",
        "/v1/internal/approval-mail/deliver",
        "/v1/internal/deadline-reminders/deliver",
        "/v2/auth/me",
    ):
        assert client.get(path, headers=headers).status_code == 404


@pytest.mark.no_db
def test_api_versions_share_login_rate_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "bff_shared_secret", "s" * 48)
    monkeypatch.setattr("app.core.ingress.consume_request_budget", lambda *_: 0)
    headers = {"X-Syncnesto-BFF-Key": settings.bff_shared_secret}

    for _ in range(10):
        assert client.post("/auth/login", headers=headers, json={}).status_code == 422

    limited = client.post("/v1/auth/login", headers=headers, json={})
    assert limited.status_code == 429
    assert limited.json()["code"] == "RATE_LIMITED"


def test_v1_login_task_write_and_legacy_read(
    client, create_test_user, create_test_project, assign_project_role, monkeypatch
):
    # 署名付きアバターURLも含めて比較し、リクエスト時刻の差だけを除く。
    signing_time = datetime.now(UTC).replace(tzinfo=None)
    monkeypatch.setattr("botocore.auth.get_current_datetime", lambda: signing_time)
    user = create_test_user(email="versioned-api@example.com", password="password123")
    project = create_test_project(project_code="VERSIONS", name="API versions")
    assign_project_role(user=user, project=project, role_key="member")
    path = f"/projects/{project.id}/tasks"

    for api_prefix in ("", "/v1"):
        assert client.get(f"{api_prefix}{path}").status_code == 401

    credentials = {"email": user.email, "password": "password123"}
    assert client.post("/auth/login", json=credentials).status_code == 200
    login = client.post("/v1/auth/login", json=credentials)
    assert login.status_code == 200
    assert client.get("/v1/auth/me").json() == client.get("/auth/me").json()

    task = {"title": "Versioned task"}
    rejected = client.post(f"/v1{path}", json=task)
    assert rejected.status_code == 403
    assert rejected.json()["code"] == "CSRF_TOKEN_INVALID"
    headers = {settings.csrf_header_name: login.cookies[settings.csrf_cookie_name]}
    created = client.post(f"/v1{path}", json=task, headers=headers)
    assert created.status_code == 201
    legacy = client.get(path)
    v1 = client.get(f"/v1{path}")
    assert legacy.status_code == v1.status_code == 200
    assert legacy.json() == v1.json()
    assert any(row["id"] == created.json()["id"] for row in v1.json()["items"])


@pytest.mark.no_db
def test_v1_keeps_csrf_and_private_response_headers(client):
    demo = client.post("/v1/demo/start")
    assert demo.status_code == 403
    assert demo.json()["code"] == "CSRF_TOKEN_INVALID"

    publication = client.get("/v1/projects/7/artifact-publications")
    assert publication.status_code == 401
    assert publication.headers["Cache-Control"] == "private, no-store"
    assert publication.headers["Referrer-Policy"] == "no-referrer"
