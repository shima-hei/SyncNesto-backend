"""実装済みの設計で、改修案・記載の編集・取りやめを区別することを検証する。"""

import pytest
from sqlalchemy import select

from app.models.audit_log import AuditLog
from app.models.specification import Specification
from tests.helpers.auth import authorize_as
from tests.routers.test_design_implementation_status import put
from tests.routers.test_specifications import context as context
from tests.routers.test_specifications import create, update_data


def save(client, base, row, kind=None, **values):
    """本文を保存する。種類を省くと、既存の画面やMCPと同じ要求になる。"""
    data = {**update_data(row), **values}
    return client.patch(
        f"{base}/{row['id']}",
        json=data if kind is None else {**data, "change_kind": kind},
    )


@pytest.fixture
def done(client, context):
    """実装済みの画面設計。"""
    _, _, base = context
    row = create(client, base, "screen")
    assert put(client, base, [row["id"]], "implemented").status_code == 200
    return client.get(f"{base}/{row['id']}").json()


def state(row):
    return row["version"], row["implemented_version"], row["change_count"]


def kinds(client, base, row):
    """新しい順の、版ごとの種類。"""
    revisions = client.get(f"{base}/{row['id']}/revisions").json()
    return [item["change_kind"] for item in revisions]


def test_revision_keeps_implemented_version_until_recorded(client, context, done):
    """改修案は今の実装を残し、承認では変わらず、実装済みの記録で消える。"""
    _, _, base = context
    assert state(done) == (1, 1, 0) and done["implemented_at"]
    row = save(client, base, done, title="ログイン画面").json()
    assert state(row) == (2, 1, 1)
    row = client.patch(
        f"{base}/{row['id']}/status", json={"version": 2, "status": "in_review"}
    ).json()
    assert state(row) == (3, 1, 1)
    changes = client.get(f"{base}/{row['id']}/changes").json()
    assert (changes["base_version"], changes["version"]) == (1, 3)
    assert changes["changes"][0]["details"] == [
        {
            "path": "title",
            "kind": "changed",
            "before": "ログイン仕様",
            "after": "ログイン画面",
        }
    ]
    assert put(client, base, [row["id"]], "implemented").status_code == 200
    row = client.get(f"{base}/{row['id']}").json()
    assert state(row) == (3, 3, 0)
    assert kinds(client, base, row) == [None, "revision", None]
    revision = client.get(f"{base}/{row['id']}/revisions/3").json()["snapshot"]
    assert not {"implemented_version", "implemented_at", "change_count"} & set(revision)


def test_wording_moves_implemented_version_and_needs_no_plan(client, context, done):
    """記載の編集は実装済みのまま進み、改修案がある間は混ぜられない。"""
    _, _, base = context
    row = save(client, base, done, "wording", summary="誤字を直した").json()
    assert state(row) == (2, 2, 0)
    row = save(client, base, row, "revision", summary="別の内容").json()
    assert state(row) == (3, 2, 1)
    refused = save(client, base, row, "wording", summary="直し")
    assert refused.status_code == 400 and "改修予定" in refused.json()["message"]
    # 手で同じ内容へ戻しても、改修予定は消える。
    row = save(client, base, row, "revision", summary="誤字を直した").json()
    assert state(row) == (4, 4, 0)
    assert kinds(client, base, row) == [None, "revision", "wording", None]


def test_wording_is_ignored_before_implementation(client, context):
    """実装前の設計には種類の区別がない。"""
    _, _, base = context
    row = create(client, base)
    row = save(client, base, row, "wording", summary="追記").json()
    assert state(row) == (2, None, 0) and kinds(client, base, row) == [None, None]
    assert client.get(f"{base}/{row['id']}/changes").status_code == 400
    compared = client.get(f"{base}/{row['id']}/changes", params={"base": 1})
    assert [item["item_id"] for item in compared.json()["changes"]] == ["summary"]


def test_withdraw_restores_content_and_keeps_history(client, context, done, db):
    """取りやめると本文全体を戻し、途中の版を残す。直後の保存で改修案へ戻せる。"""
    _, _, base = context
    content = {**done["content"], "route": "/new", "notes": "追加した説明"}
    plan = save(client, base, done, title="改修後", content=content).json()
    url = f"{base}/{plan['id']}/withdraw-revision"
    assert client.post(url, json={"version": 1}).status_code == 409
    row = client.post(url, json={"version": plan["version"]}).json()
    assert state(row) == (3, 3, 0)
    assert (row["title"], row["content"]) == (done["title"], done["content"])
    assert kinds(client, base, row) == ["withdrawn", "revision", None]
    assert client.post(url, json={"version": 3}).status_code == 400
    event = db.scalar(
        select(AuditLog).where(
            AuditLog.event_type == "specification.revision_withdrawn"
        )
    )
    assert event.resource_id == str(row["id"]) or event.resource_id == row["id"]
    again = save(
        client, base, row, "revision", title=plan["title"], content=plan["content"]
    ).json()
    assert state(again) == (4, 3, 3)


def test_record_checks_versions_and_accepts_older_revision(client, context, done):
    """確認後に更新された設計が混ざれば全件を変えず、途中の版だけの公開も記録できる。"""
    _, _, base = context
    second = save(client, base, done, title="途中").json()
    latest = save(client, base, second, title="途中", summary="続き").json()
    other = create(client, base)
    url, ids = f"{base}/implementation-status", [latest["id"], other["id"]]
    data = {"specification_ids": ids, "implementation_status": "implemented"}
    stale = {str(latest["id"]): 2, str(other["id"]): 1}
    assert client.put(url, json={**data, "versions": stale}).status_code == 409
    untouched = client.get(f"{base}/{other['id']}").json()
    assert untouched["implementation_status"] == "not_implemented"
    missing = {str(other["id"]): 1}
    assert client.put(url, json={**data, "versions": missing}).status_code == 422
    assert client.put(url, json={**data, "implemented_version": 2}).status_code == 422
    single = {**data, "specification_ids": [latest["id"]], "implemented_version": 2}
    result = client.put(url, json=single)
    assert state(result.json()[0]) == (3, 2, 1)
    assert client.put(url, json={**single, "implemented_version": 9}).status_code == 404


def test_other_states_clear_plan_and_deprecated_keeps_last_version(
    client, context, done
):
    """廃止は最後に動いていた版を残し、未実装に戻すと記録を消す。"""
    _, _, base = context
    row = save(client, base, done, title="改修後").json()
    old = put(client, base, [row["id"]], "deprecated").json()[0]
    assert state(old) == (2, 1, 0)
    assert client.get(base, params={"implementation": "planned"}).json()["total"] == 0
    todo = put(client, base, [row["id"]], "not_implemented").json()[0]
    assert state(todo) == (2, None, 0)


def test_filters_find_designs_that_need_implementation(client, context, done):
    """改修予定と、未実装を合わせた「実装が必要」で、一覧・図・画面一覧がそろう。"""
    _, project, base = context
    todo = create(client, base, "screen")["id"]
    kept = create(client, base, "screen")["id"]
    put(client, base, [kept], "implemented")
    save(client, base, done, title="改修後")
    workspace = f"/projects/{project.id}/design-workspace"
    for value, ids in (("planned", {done["id"]}), ("needed", {done["id"], todo})):
        for url, params, key in (
            (base, {}, "items"),
            (f"{workspace}/diagram", {"kind": "screen"}, "nodes"),
            (f"{workspace}/screen-list", {}, "items"),
        ):
            items = client.get(url, params={**params, "implementation": value}).json()[
                key
            ]
            assert {item["id"] for item in items} == ids, (url, value)
            planned = next(item for item in items if item["id"] == done["id"])
            assert planned["change_count"] == 1, url
    overview = client.get(f"{workspace}/overview").json()
    counts = {
        (item["kind"], item["status"]): item["count"]
        for item in overview["implementation_counts"]
    }
    assert counts == {
        ("screen", "planned"): 1,
        ("screen", "not_implemented"): 1,
        ("screen", "implemented"): 1,
    }
    needed = {item["id"] for item in overview["implementation_needed"]}
    assert needed == {done["id"], todo}


def test_group_change_is_not_a_revision(client, context, done):
    """機能グループの変更で版が進んでも、改修予定にしない。"""
    _, project, base = context
    workspace = f"/projects/{project.id}/design-workspace"
    group = client.post(
        f"{workspace}/collections", json={"kind": "group", "name": "在庫"}
    ).json()
    response = client.put(
        f"{workspace}/memberships/{done['id']}",
        json={"version": 1, "group_ids": [group["id"]]},
    )
    assert response.status_code == 200, response.text
    assert state(client.get(f"{base}/{done['id']}").json()) == (2, 2, 0)


def test_viewer_reads_changes_but_cannot_withdraw(
    client, context, done, create_test_user, assign_project_role
):
    """閲覧者は違いを読めるが、取りやめられない。"""
    _, project, base = context
    row = save(client, base, done, title="改修後").json()
    viewer = create_test_user(email="viewer@example.com")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)
    assert client.get(f"{base}/{row['id']}/changes").status_code == 200
    refused = client.post(
        f"{base}/{row['id']}/withdraw-revision", json={"version": row["version"]}
    )
    assert refused.status_code == 403


def test_restored_from_trash_records_version_with_content(client, context, db):
    """ごみ箱から戻した設計は版だけが進むため、本文を持つ最新の版を記録する。"""
    _, _, base = context
    identifier = create(client, base)["id"]
    row = db.get(Specification, identifier)
    row.version = 3
    db.commit()
    assert put(client, base, [identifier], "implemented").status_code == 200
    saved = client.get(f"{base}/{identifier}").json()
    assert state(saved) == (3, 1, 0)
    assert client.get(f"{base}/{identifier}/changes").json()["changes"] == []
