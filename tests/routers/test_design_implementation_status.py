"""実装状態を、本文・版・レビューと独立して扱うことを検証する。"""

from sqlalchemy import select

from app.models.audit_log import AuditLog
from tests.helpers.auth import authorize_as
from tests.routers.test_specifications import context as context
from tests.routers.test_specifications import create


def put(client, base, ids, value):
    """実装状態をまとめて変える。"""
    return client.put(
        f"{base}/implementation-status",
        json={"specification_ids": ids, "implementation_status": value},
    )


def test_change_keeps_version_approval_and_update_time(client, context, db):
    """承認済みの設計を実装済みにしても、承認・版・更新日時は変わらない。"""
    _, project, base = context
    row = create(client, base)
    assert row["implementation_status"] == "not_implemented"
    for status in ("in_review", "approved"):
        row = client.patch(
            f"{base}/{row['id']}/status",
            json={"version": row["version"], "status": status},
        ).json()
    changed = put(client, base, [row["id"]], "implemented")
    assert changed.status_code == 200, changed.text
    after = client.get(f"{base}/{row['id']}").json()
    assert after.pop("implemented_at") and row.pop("implemented_at") is None
    assert after == {
        **row,
        "implementation_status": "implemented",
        "implemented_version": row["version"],
    }
    # 同じ値の再送では記録を増やさない。
    assert put(client, base, [row["id"]], "implemented").status_code == 200
    events = db.scalars(
        select(AuditLog).where(
            AuditLog.event_type == "specification.implementation_changed"
        )
    ).all()
    assert len(events) == 1 and events[0].project_id == project.id
    revision = client.get(f"{base}/{row['id']}/revisions/{row['version']}").json()
    assert "implementation_status" not in revision["snapshot"]


def test_filters_separate_deprecated_and_unset(client, context):
    """廃止以外には未設定を含み、一覧・図・画面一覧で同じ結果になる。"""
    _, project, base = context
    rows = [create(client, base, "screen")["id"] for _ in range(4)]
    todo, done, old, unset = rows
    for identifier, value in (
        (done, "implemented"),
        (old, "deprecated"),
        (unset, None),
    ):
        assert put(client, base, [identifier], value).status_code == 200
    expected = {
        "active": {todo, done, unset},
        "not_implemented": {todo},
        "implemented": {done},
        "deprecated": {old},
        "unset": {unset},
    }
    workspace = f"/projects/{project.id}/design-workspace"
    for value, ids in expected.items():
        for url, params, key in (
            (base, {}, "items"),
            (f"{workspace}/diagram", {"kind": "screen"}, "nodes"),
            (f"{workspace}/screen-list", {}, "items"),
        ):
            response = client.get(url, params={**params, "implementation": value})
            assert response.status_code == 200, response.text
            assert {item["id"] for item in response.json()[key]} == ids, (url, value)
    assert client.get(base, params={"implementation": "x"}).status_code == 422


def test_batch_is_atomic_and_scoped(
    client,
    context,
    create_test_user,
    create_test_project,
    assign_project_role,
):
    """他案件の設計が混ざれば全件を変えず、閲覧者の変更は拒む。"""
    user, project, base = context
    other = create_test_project()
    assign_project_role(user=user, project=other, role_key="project_admin")
    own = create(client, base)["id"]
    foreign = create(client, f"/projects/{other.id}/specifications")["id"]
    assert put(client, base, [own, foreign], "deprecated").status_code == 404
    unchanged = client.get(f"{base}/{own}").json()
    assert unchanged["implementation_status"] == "not_implemented"
    assert put(client, base, [], "deprecated").status_code == 422
    assert put(client, base, [own], "done").status_code == 422
    viewer = create_test_user(email="viewer@example.com")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)
    assert put(client, base, [own], "deprecated").status_code == 403


def test_openapi_import_leaves_status_unset(client, context):
    """取り込んだAPIは、実装の有無を推測しない。"""
    _, project, base = context
    workspace = f"/projects/{project.id}/design-workspace"
    target = client.post(
        f"{workspace}/collections", json={"kind": "api_set", "name": "API"}
    ).json()
    imported = client.post(
        f"{workspace}/openapi/import",
        json={
            "collection_id": target["id"],
            "collection_version": target["version"],
            "document": {
                "openapi": "3.1.0",
                "info": {"title": "API", "version": "1"},
                "paths": {
                    "/items": {"get": {"responses": {"200": {"description": "OK"}}}}
                },
            },
            "selections": {"GET /items": 0},
        },
    )
    assert imported.status_code == 200, imported.text
    assert client.get(base).json()["items"][0]["implementation_status"] is None
