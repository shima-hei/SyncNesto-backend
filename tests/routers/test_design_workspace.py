"""設計ワークスペースの共有正本・移行互換・認可の回帰確認。"""

from base64 import b64encode
from uuid import uuid4

from sqlalchemy import select, text

from app.models.audit_log import AuditLog
from app.models.specification import Specification
from tests.helpers.auth import authorize_as
from tests.helpers.images import png_without_image_data
from tests.routers.test_specifications import context as context
from tests.routers.test_specifications import create, update_data


def workspace(project):
    return f"/projects/{project.id}/design-workspace"


def diagram(client, project, kind, **params):
    response = client.get(
        f"{workspace(project)}/diagram", params={"kind": kind, **params}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_explorer_projects_exact_api_memberships_without_list_pagination(
    client, context, create_test_project
):
    _, project, specs = context
    root = workspace(project)
    groups = [
        client.post(f"{root}/collections", json={"kind": "group", "name": name}).json()[
            "id"
        ]
        for name in ("探索 A", "探索 B")
    ]
    methods = {}
    for method in ("GET", "POST"):
        response = client.post(
            specs,
            json={
                "title": method,
                "content": {
                    "type": "api",
                    "method": method,
                    "path": "/projects/{id}/tasks",
                    "operation": {
                        "tags": ["案件", "タスク"],
                        "parameters": [
                            {
                                "name": "id",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "integer"},
                            }
                        ],
                        "responses": {"200": {"description": "OK"}},
                    },
                },
            },
        )
        assert response.status_code == 201, response.text
        methods[method] = response.json()
    get = methods["GET"]
    response = client.put(
        f"{root}/memberships/{get['id']}",
        json={"version": get["version"], "group_ids": groups},
    )
    assert response.status_code == 200, response.text

    response = client.get(f"{root}/explorer", params={"kind": "api", "page_size": 1})
    assert response.status_code == 200, response.text
    rows = {row["subtype"]: row for row in response.json()}
    assert rows.keys() == methods.keys()
    assert rows["GET"]["identifier"] == "/projects/{id}/tasks"
    assert set(rows["GET"]["group_ids"]) == set(groups)
    assert rows["GET"]["tags"] == ["案件", "タスク"]
    assert "content" not in rows["GET"]
    unclassified = client.get(
        f"{root}/explorer", params={"kind": "api", "unclassified": True}
    )
    assert [row["id"] for row in unclassified.json()] == [methods["POST"]["id"]]
    other = create_test_project()
    assert (
        client.get(f"{workspace(other)}/explorer", params={"kind": "api"}).status_code
        == 403
    )


def test_unclassified_diagram_filters_before_count_and_pagination(client, context):
    _, project, specs = context
    root = workspace(project)

    def table(name):
        response = client.post(
            specs,
            json={
                "title": name,
                "content": {
                    "type": "database",
                    "namespace": "public",
                    "physical_name": name,
                },
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    first, second, third = (table(name) for name in ("a", "b", "c"))
    response = client.post(
        f"{root}/collections", json={"kind": "group", "name": "所属あり"}
    )
    assert response.status_code == 201, response.text
    group_id = response.json()["id"]
    membership = client.put(
        f"{root}/memberships/{first['id']}",
        json={"version": first["version"], "group_ids": [group_id]},
    )
    assert membership.status_code == 200, membership.text
    pages = [
        diagram(client, project, "database", unclassified=True, page=page, page_size=1)
        for page in (1, 2)
    ]
    assert all(result["total"] == 2 for result in pages)
    assert {row["id"] for result in pages for row in result["nodes"]} == {
        second["id"],
        third["id"],
    }
    assert diagram(client, project, "database")["total"] == 3
    assert (
        client.get(
            f"{root}/diagram",
            params={"kind": "database", "group_id": group_id, "unclassified": True},
        ).status_code
        == 400
    )


def test_graph_is_projection_and_layout_is_per_group(client, context):
    _, project, specs = context
    base = workspace(project)
    first, second = create(client, specs, "screen"), create(client, specs, "screen")
    response = client.post(
        f"{base}/collections", json={"kind": "group", "name": "貸出"}
    )
    assert response.status_code == 201, response.text
    group = response.json()
    sub = client.post(
        f"{base}/collections",
        json={
            "kind": "group",
            "name": "返却",
            "parent_id": group["id"],
        },
    ).json()
    assert (
        client.patch(
            f"{base}/collections/{group['id']}",
            json={
                "kind": "group",
                "name": "貸出",
                "parent_id": sub["id"],
                "version": group["version"],
            },
        ).status_code
        == 400
    )
    membership = client.put(
        f"{base}/memberships/{first['id']}",
        json={
            "version": first["version"],
            "group_ids": [group["id"]],
        },
    )
    assert membership.status_code == 200, membership.text
    first = membership.json()
    assert client.get(f"{base}/memberships/{first['id']}").json() == {
        "group_ids": [group["id"]],
        "version": first["version"],
    }
    content = first["content"]
    field_id = str(uuid4())
    content["fields"] = [
        {
            "id": field_id,
            "name": "備品名",
            "min_length": 2,
            "max_length": 10,
            "pattern": "[A-Z]+",
            "choices": ["A", "B"],
        }
    ]
    transition = {
        "id": str(uuid4()),
        "target_id": second["id"],
        "name": "詳細へ",
        "condition": "検索結果あり",
    }
    content["transitions"] = [transition]
    updated = client.patch(f"{specs}/{first['id']}", json=update_data(first))
    assert updated.status_code == 200, updated.text
    updated_content = updated.json()
    assert updated_content["content"]["fields"][0]["choices"] == ["A", "B"]
    bad = update_data(updated_content)
    bad["content"]["fields"][0]["min_length"] = 15
    assert client.patch(f"{specs}/{first['id']}", json=bad).status_code == 422
    assert diagram(client, project, "screen")["edges"] == [
        {
            "id": transition["id"],
            "source_id": first["id"],
            "target_id": second["id"],
            "name": "詳細へ",
            "kind": "transition",
            "condition": "検索結果あり",
            "event_pending": True,
        }
    ]
    for group_id, x in [(None, 32), (group["id"], 84)]:
        body = {
            "group_id": group_id,
            "placements": [
                {
                    "specification_id": first["id"],
                    "x": x,
                    "y": 10,
                    "hidden": not group_id,
                },
            ],
        }
        place = client.put(f"{base}/placements", json=body)
        assert place.status_code == 200, place.text
        assert client.put(f"{base}/placements", json=body).status_code == 409
    whole = diagram(client, project, "screen")
    scoped = diagram(client, project, "screen", group_id=group["id"])
    assert whole["nodes"][0]["placement"]["hidden"] is True
    assert scoped["nodes"][0]["placement"]["x"] == 84
    assert scoped["nodes"][0]["group_ids"] == [group["id"]]
    assert scoped["total"] == 1 and len(scoped["nodes"]) == 1
    selected_page = diagram(
        client,
        project,
        "screen",
        group_id=group["id"],
        page_size=1,
        include_references=True,
    )
    assert selected_page["total"] == 1
    assert selected_page["reference_ids"] == [second["id"]]
    assert [node["id"] for node in selected_page["nodes"]] == [
        first["id"],
        second["id"],
    ]
    assert selected_page["edges"][0]["target_id"] == second["id"]
    inbound = diagram(
        client,
        project,
        "screen",
        q=second["title"],
        page_size=1,
        page=2,
        include_references=True,
    )
    assert inbound["reference_ids"] == [first["id"]]
    assert inbound["edges"][0]["source_id"] == first["id"]
    assert (
        client.get(f"{specs}/{first['id']}").json()["content"]["transitions"][0]["id"]
        == transition["id"]
    )


def test_design_project_permissions_and_references(
    client,
    context,
    create_test_project,
    create_test_user,
    assign_project_role,
):
    user, project, specs = context
    other = create_test_project()
    assign_project_role(user=user, project=other, role_key="project_admin")
    foreign = create(client, f"/projects/{other.id}/specifications", "screen")
    row = create(client, specs, "screen")
    row["content"]["transitions"] = [{"target_id": foreign["id"]}]
    assert (
        client.patch(f"{specs}/{row['id']}", json=update_data(row)).status_code == 400
    )
    reader = create_test_user(email="design-viewer@example.com")
    assign_project_role(user=reader, project=project, role_key="viewer")
    authorize_as(client, reader)
    assert client.get(f"{workspace(project)}/overview").status_code == 200
    assert (
        client.post(
            f"{workspace(project)}/collections", json={"kind": "group", "name": "組"}
        ).status_code
        == 403
    )
    assert client.get(f"{workspace(other)}/overview").status_code in {403, 404}


def test_shared_screen_audience_rules_keep_references_and_reject_cross_project_ids(
    client, context, create_test_project, assign_project_role
):
    user, project, specs = context
    other = create_test_project()
    assign_project_role(user=user, project=other, role_key="project_admin")
    base = f"{workspace(project)}/collections"
    role_data = {"kind": "screen_audience", "name": "設備管理者"}
    role = client.post(base, json=role_data)
    assert role.status_code == 201, role.text
    role_id = role.json()["id"]
    assert client.get(base).json() == []
    assert client.get(base, params={"kind": "screen_audience"}).json() == [role.json()]
    foreign = client.post(f"{workspace(other)}/collections", json=role_data)
    assert foreign.status_code == 201, foreign.text
    row = create(client, specs, "screen")
    event_id = str(uuid4())
    state = {
        "id": str(uuid4()),
        "name": "処理中",
        "audience": "設備管理者",
        "audience_id": foreign.json()["id"],
        "event_id": event_id,
        "access": "disabled",
        "description": "処理が完了するまで操作不可",
    }
    row["content"].update(actions=[{"id": event_id, "name": "登録"}], states=[state])
    route = f"{specs}/{row['id']}"
    assert client.patch(route, json=update_data(row)).status_code == 400
    state["audience_id"] = role_id
    response = client.patch(route, json=update_data(row))
    assert response.status_code == 200, response.text
    saved = response.json()["content"]["states"][0]
    assert all(saved[key] == value for key, value in state.items())
    updated = client.patch(
        f"{base}/{role_id}", json=role_data | {"name": "設備担当", "version": 1}
    )
    assert updated.status_code == 200, updated.text
    assert client.get(route).json()["content"]["states"][0] == saved


def test_wireframe_part_revisions_preserve_approved_screen_layout(client, context):
    _, project, specs = context
    library = f"{workspace(project)}/wireframe-parts"
    layer_id = str(uuid4())
    content = {
        "width": 320,
        "height": 80,
        "layers": [{"id": layer_id, "kind": "heading", "name": "受付"}],
    }
    response = client.post(library, json={"name": "ヘッダー", "content": content})
    assert response.status_code == 201, response.text
    original = response.json()
    part_url = f"{library}/{original['part_id']}"
    screens = [create(client, specs, "screen") for _ in range(2)]
    approved = []
    for screen in screens:
        data = update_data(screen)
        root, layer, field = [str(uuid4()) for _ in range(3)]
        data["content"]["fields"] = [{"id": field, "name": "ローカル項目"}]
        data["content"]["artboards"] = [
            {
                "components": [
                    {
                        "id": root,
                        "kind": "container",
                        "part_pin": {
                            "part_id": original["part_id"],
                            "version": 1,
                            "layer_ids": {layer_id: layer},
                        },
                    },
                    {
                        "id": layer,
                        "parent_id": root,
                        "kind": "heading",
                        "name": "受付",
                        "field_id": field,
                    },
                ]
            }
        ]
        url = f"{specs}/{screen['id']}"
        saved = client.patch(url, json=data)
        assert saved.status_code == 200, saved.text
        fixed = client.patch(
            f"{url}/status",
            json={"version": saved.json()["version"], "status": "approved"},
        )
        assert fixed.status_code == 200, fixed.text
        approved.append(fixed.json())

    content["layers"][0]["name"] = "総合受付"
    changed = {"version": 1, "name": "共通ヘッダー", "content": content}
    updated = client.patch(part_url, json=changed)
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] == 2
    conflict = client.patch(part_url, json=changed)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["current"]["version"] == 2
    assert client.get(part_url, params={"version": 1}).json() == original
    assert client.get(library).json() == [
        {"part_id": original["part_id"], "name": "共通ヘッダー", "version": 2}
    ]

    first, second = approved
    newer = client.get(f"{workspace(project)}/impact/{second['id']}").json()["items"]
    assert any(
        item["level"] == "review" and "新版 2" in item["detail"] for item in newer
    )
    first_url = f"{specs}/{first['id']}"
    data = update_data(first)
    root, layer = data["content"]["artboards"][0]["components"]
    field_id = layer["field_id"]
    root["part_pin"]["version"] = 2
    layer["name"] = "総合受付"
    refreshed = client.patch(first_url, json=data)
    assert refreshed.status_code == 200, refreshed.text
    first_now = refreshed.json()
    assert first_now["status"] == "draft"
    assert first_now["content"]["artboards"][0]["components"][1]["field_id"] == field_id
    for screen in approved:
        url = f"{specs}/{screen['id']}/revisions/{screen['version']}"
        fixed_layers = client.get(url).json()["snapshot"]["content"]["artboards"][0][
            "components"
        ]
        assert fixed_layers[0]["part_pin"]["version"] == 1
        assert fixed_layers[1]["name"] == "受付"
    other_now = client.get(f"{specs}/{second['id']}").json()
    assert other_now["content"] == second["content"]


def test_wireframe_parts_enforce_project_and_write_permissions(
    client, context, create_test_project, create_test_user, assign_project_role
):
    user, project, _ = context
    library = f"{workspace(project)}/wireframe-parts"
    other = create_test_project()
    assign_project_role(user=user, project=other, role_key="project_admin")
    payload = {
        "name": "検索フォーム",
        "content": {"width": 140, "height": 60, "layers": [{"kind": "input"}]},
    }
    original = client.post(library, json=payload).json()
    part_url = f"{library}/{original['part_id']}"
    foreign = f"{workspace(other)}/wireframe-parts/{original['part_id']}"
    assert client.get(foreign).status_code == 404
    assert client.patch(foreign, json={**payload, "version": 1}).status_code == 404
    screen = client.post(
        f"/projects/{other.id}/specifications",
        json={
            "title": "別案件の画面",
            "content": {
                "type": "screen",
                "artboards": [
                    {
                        "components": [
                            {
                                "kind": "container",
                                "part_pin": {
                                    "part_id": original["part_id"],
                                    "version": 1,
                                    "layer_ids": {},
                                },
                            }
                        ]
                    }
                ],
            },
        },
    )
    assert screen.status_code == 400, screen.text
    payload["content"]["layers"][0]["field_id"] = str(uuid4())
    assert client.post(library, json=payload).status_code == 422
    del payload["content"]["layers"][0]["field_id"]

    viewer = create_test_user(email="wireframe-viewer@example.com")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)
    assert client.get(part_url).status_code == 200
    assert client.post(library, json=payload).status_code == 403
    assert client.patch(part_url, json={**payload, "version": 1}).status_code == 403


def test_batch_review_and_approval_apply_only_to_locked_target_versions(
    client, context, create_test_user, assign_project_role
):
    requester, project, specs = context
    reviewer = create_test_user(email="design-reviewer@example.com")
    assign_project_role(user=reviewer, project=project, role_key="project_admin")
    base = f"{workspace(project)}/review-requests"
    targets = [create(client, specs, "screen"), create(client, specs, "screen")]
    provisional = client.post(
        specs,
        json={
            "title": "集計API",
            "content": {"type": "api", "method": None, "provisional": True},
        },
    )
    assert provisional.status_code == 201, provisional.text
    api = provisional.json()
    affected = update_data(targets[1])
    affected["content"]["actions"] = [
        {
            "name": "集計",
            "steps": [
                {
                    "kind": "api",
                    "specification_id": api["id"],
                    "api_use": {"items": [{"direction": "output", "name": "件数"}]},
                }
            ],
        }
    ]
    saved = client.patch(f"{specs}/{targets[1]['id']}", json=affected)
    assert saved.is_success, saved.text
    targets[1] = saved.json()
    assert [member["id"] for member in client.get(base + "/candidates").json()] == [
        reviewer.id
    ]

    def submit(kind, rows):
        payload = {
            "request_id": str(uuid4()),
            "kind": kind,
            "reviewer_id": reviewer.id,
            "targets": [
                {
                    "specification_id": row.get("specification_id", row.get("id")),
                    "version": row["version"],
                }
                for row in rows
            ],
        }
        response = client.post(base, json=payload)
        assert response.status_code == 201, response.text
        assert client.post(base, json=payload).json()["id"] == response.json()["id"]
        return response.json()

    review = submit("review", targets)
    assert [target["version"] for target in review["targets"]] == [2, 3]
    assert [
        (target["pending_api_count"], target["unmapped_requirement_count"])
        for target in review["targets"]
    ] == [(0, 0), (1, 1)]
    decision = f"{base}/{review['id']}/decision"
    assert client.post(decision, json={"status": "reviewed"}).status_code == 403
    authorize_as(client, reviewer)
    assert client.get(base).json()[0]["assigned_to_me"] is True
    assert client.post(decision, json={"status": "approved"}).status_code == 400
    reply = client.post(decision, json={"status": "reviewed"})
    assert reply.status_code == 200, reply.text
    assert reply.json()["status"] == "reviewed"
    assert client.get(base).json() == []
    authorize_as(client, requester)

    approval = submit("approval", review["targets"])
    first, second = [client.get(f"{specs}/{row['id']}").json() for row in targets]
    uses_url = f"{workspace(project)}/api-uses/{api['id']}"
    uses = client.get(uses_url).json()
    assert uses["requirement_count"] == uses["reviewing_screen_count"] == 1
    assert uses["approved_screen_count"] == 0
    api_update = update_data(api)
    api_update["content"].update(
        method="GET",
        path="/totals",
        operation={"responses": {"200": {"description": "完了"}}},
    )
    assert client.patch(f"{specs}/{api['id']}", json=api_update).is_success
    changed = client.patch(
        f"{specs}/{first['id']}", json={**update_data(first), "title": "次の下書き"}
    )
    assert changed.status_code == 200, changed.text
    authorize_as(client, reviewer)
    decision = f"{base}/{approval['id']}/decision"
    assert client.post(decision, json={"status": "approved"}).status_code == 409
    assert client.get(f"{specs}/{second['id']}").json()["status"] == "in_review"
    fixed = client.get(f"{specs}/{first['id']}/revisions/2").json()["snapshot"]
    assert fixed["title"] == first["title"]
    authorize_as(client, requester)
    assert (
        client.post(decision, json={"status": "cancelled"}).json()["status"]
        == "cancelled"
    )
    repeat = submit("approval", [second])
    assert repeat["targets"][0]["pending_api_count"] == 1
    authorize_as(client, reviewer)
    payload = {"status": "approved", "pending_api_acknowledged": True}
    endpoint = f"{base}/{repeat['id']}/decision"
    reply = client.post(endpoint, json=payload)
    assert reply.status_code == 200, reply.text
    assert client.post(endpoint, json=payload).json() == reply.json()
    approved = client.get(f"{specs}/{second['id']}").json()
    assert approved["status"] == "approved"
    assert client.get(uses_url).json()["approved_screen_count"] == 1
    fixed = client.get(f"{specs}/{second['id']}/revisions/{approved['version']}").json()
    assert fixed["snapshot"]["pending_api_acknowledged"] is True
    assert fixed["snapshot"]["dependencies"][0]["api_contract"]["defined"] is False


def request_approval(client, project, specs, reviewer, count=1):
    """レビュー中にした設計を束ね、承認を依頼した状態を作る。"""
    rows = []
    for _ in range(count):
        row = create(client, specs, "screen")
        response = client.patch(
            f"{specs}/{row['id']}/status",
            json={"version": row["version"], "status": "in_review"},
        )
        assert response.status_code == 200, response.text
        rows.append(response.json())
    response = client.post(
        f"{workspace(project)}/review-requests",
        json={
            "request_id": str(uuid4()),
            "kind": "approval",
            "reviewer_id": reviewer.id,
            "targets": [
                {"specification_id": row["id"], "version": row["version"]}
                for row in rows
            ],
        },
    )
    assert response.status_code == 201, response.text
    return rows, response.json()


def approve(client, specs, row, **values):
    return client.patch(
        f"{specs}/{row['id']}/status",
        json={"version": row["version"], "status": "approved", **values},
    )


def test_proxy_approval_requires_reason_and_settles_the_request(
    client, context, create_test_user, assign_project_role, db
):
    requester, project, specs = context
    reviewer = create_test_user(email="busy-reviewer@example.com")
    assign_project_role(user=reviewer, project=project, role_key="project_admin")
    (row,), request = request_approval(client, project, specs, reviewer)
    url = f"{specs}/{row['id']}"
    pending = client.get(f"{url}/approval-request").json()
    assert pending["reviewer_name"] == reviewer.name
    assert pending["requires_proxy_reason"] is True

    for values in ({}, {"proxy_reason": "  "}):
        rejected = approve(client, specs, row, **values)
        assert rejected.status_code == 400, rejected.text
    assert client.get(url).json()["version"] == row["version"]

    # 依頼後に内容を直して再提出しても、対応待ちの間は代理として記録する。
    edited = client.patch(url, json={**update_data(row), "title": "改訂した画面"})
    assert edited.status_code == 200, edited.text
    row = client.patch(
        f"{url}/status",
        json={"version": edited.json()["version"], "status": "in_review"},
    ).json()
    assert approve(client, specs, row).status_code == 400
    approved = approve(client, specs, row, proxy_reason=" 定例会議で口頭承認 ")
    assert approved.status_code == 200, approved.text
    version = approved.json()["version"]

    assert client.get(f"{url}/approval-request").json() is None
    proxy = client.get(f"{url}/revisions/{version}").json()["proxy_approval"]
    assert proxy["reviewer_name"] == reviewer.name
    assert proxy["recorded_by_name"] == requester.name
    assert proxy["reason"] == "定例会議で口頭承認"
    previous = client.get(f"{url}/revisions/{row['version']}").json()
    assert previous["proxy_approval"] is None

    base = f"{workspace(project)}/review-requests"
    assert client.get(base).json() == []
    settled = client.get(base, params={"pending_only": False}).json()[0]
    assert settled["id"] == request["id"] and settled["status"] == "approved"
    target = settled["targets"][0]
    assert target["approved_version"] == version
    assert target["approved_by_name"] == requester.name
    assert target["proxy_reason"] == "定例会議で口頭承認"
    event = db.scalar(
        select(AuditLog).where(
            AuditLog.event_type == "design_review_request.proxy_approved"
        )
    )
    assert event.actor_user_id == requester.id
    assert event.target_user_id == reviewer.id

    assert client.get("/notifications").json()["total"] == 0
    authorize_as(client, reviewer)
    (notice,) = client.get("/notifications").json()["items"]
    assert notice["type"] == "design_proxy_approved"
    assert notice["target_type"] == "specification"
    assert notice["target_id"] == str(row["id"])
    assert notice["target_status"] == "available"
    assert notice["context"]["subject_id"] == str(version)
    assert notice["snapshot"]["actor_name"] == requester.name
    assert notice["snapshot"]["excerpt"] == "定例会議で口頭承認"


def test_proxy_approval_leaves_other_targets_for_the_reviewer(
    client, context, create_test_user, assign_project_role
):
    _, project, specs = context
    reviewer = create_test_user(email="batch-reviewer@example.com")
    assign_project_role(user=reviewer, project=project, role_key="project_admin")
    (first, second), request = request_approval(
        client, project, specs, reviewer, count=2
    )
    (waiting,) = client.get("/home/waiting").json()["items"]
    assert waiting["type"] == "design_approval"
    assert waiting["id"] == waiting["request_id"] == request["id"]
    assert waiting["title"] == f"{first['title']} ほか1件"
    assert waiting["person_name"] == reviewer.name
    assert client.get("/home/my-work").json()["kind_counts"]["review"] == 0
    proxied = approve(client, specs, first, proxy_reason="電話で承認")
    assert proxied.status_code == 200, proxied.text
    assert client.get("/home/waiting").json()["items"][0]["title"] == second["title"]
    base = f"{workspace(project)}/review-requests"
    (pending,) = client.get(base).json()
    assert pending["status"] == "pending"
    assert client.get(f"{specs}/{second['id']}").json()["status"] == "in_review"

    authorize_as(client, reviewer)
    mine = client.get("/home/my-work").json()
    assert [row["type"] for row in mine["items"]] == ["design_approval"]
    decided = client.post(
        f"{base}/{request['id']}/decision", json={"status": "approved"}
    )
    assert decided.status_code == 200, decided.text
    reasons = {
        target["specification_id"]: target["proxy_reason"]
        for target in decided.json()["targets"]
    }
    assert reasons == {first["id"]: "電話で承認", second["id"]: None}
    current = client.get(f"{specs}/{first['id']}").json()
    assert current["version"] == proxied.json()["version"]
    assert client.get(f"{specs}/{second['id']}").json()["status"] == "approved"


def test_direct_approval_by_the_reviewer_needs_no_reason(
    client, context, create_test_user, assign_project_role
):
    _, project, specs = context
    reviewer = create_test_user(email="direct-reviewer@example.com")
    assign_project_role(user=reviewer, project=project, role_key="project_admin")
    (row,), _ = request_approval(client, project, specs, reviewer)
    member = create_test_user(email="design-editor@example.com")
    assign_project_role(user=member, project=project, role_key="member")
    authorize_as(client, member)
    denied = approve(client, specs, row, proxy_reason="承認を依頼された")
    assert denied.status_code == 403

    authorize_as(client, reviewer)
    url = f"{specs}/{row['id']}"
    request = client.get(f"{url}/approval-request").json()
    assert request["requires_proxy_reason"] is False
    approved = approve(client, specs, row)
    assert approved.status_code == 200, approved.text
    fixed = client.get(f"{url}/revisions/{approved.json()['version']}").json()
    assert fixed["proxy_approval"] is None
    assert client.get(f"{workspace(project)}/review-requests").json() == []
    assert client.get("/notifications").json()["total"] == 0


def test_screen_list_detailed_draft_uses_same_idempotency_and_group_filters(
    client, context
):
    _, project, specs = context
    base = workspace(project)
    groups = [
        client.post(f"{base}/collections", json={"kind": "group", "name": name}).json()[
            "id"
        ]
        for name in ("受付", "棚卸")
    ]
    request = {
        "request_id": str(uuid4()),
        "edits": [
            {
                "title": "詳細登録",
                "draft": {
                    "summary": "利用目的",
                    "content": {
                        "type": "screen",
                        "route": "/detailed",
                        "screen_kind": "detail",
                    },
                },
                "group_ids": groups,
            },
            {"title": "クイック登録", "group_ids": groups[:1]},
        ],
    }
    saved = client.post(f"{base}/screen-list/edits", json=request)
    assert saved.status_code == 200, saved.text
    detail, quick = saved.json()
    assert client.post(f"{base}/screen-list/edits", json=request).json() == [
        detail,
        quick,
    ]
    row = client.get(f"{specs}/{detail['id']}").json()
    assert row["summary"] == "利用目的" and row["content"]["route"] == "/detailed"
    assert row["status"] == "draft" and row["content"].get("transitions", []) == []
    active = client.get(
        f"{base}/screen-list",
        params={
            "group_id": groups[0],
            "filter_group_id": groups[1],
            "q": f"SCR-{detail['id']:04d}",
        },
    )
    assert active.status_code == 200, active.text
    assert [item["id"] for item in active.json()["items"]] == [detail["id"]]
    assert (
        client.get(
            f"{base}/screen-list",
            params={"group_id": groups[0], "filter_group_id": groups[1]},
        ).json()["total"]
        == 1
    )


def test_screen_list_batches_match_versions_and_do_not_duplicate_on_retry(
    client, context, create_test_user
):
    actor, project, specifications = context
    base = f"{workspace(project)}/screen-list"
    group_response = client.post(
        f"{workspace(project)}/collections", json={"kind": "group", "name": "受付"}
    )
    assert group_response.status_code == 201, group_response.text
    group = group_response.json()
    original = create(client, specifications, "screen")
    api = create(client, specifications, "api")
    details = update_data(original)
    details["content"]["actions"] = [
        {"steps": [{"kind": "api", "specification_id": api["id"]}]},
        {"name": "処理未定"},
    ]
    edited = client.patch(f"{specifications}/{original['id']}", json=details)
    assert edited.status_code == 200, edited.text
    original = edited.json()
    payload = {
        "request_id": str(uuid4()),
        "edits": [
            {
                "id": original["id"],
                "version": original["version"],
                "route": "/new",
                "screen_kind": "list",
                "assignee_id": actor.id,
            },
            {
                "title": "新規の画面",
                "screen_kind": "drawer",
                "group_ids": [group["id"]],
            },
        ],
    }
    response = client.post(base + "/edits", json=payload)
    assert response.status_code == 200, response.text
    first, second = response.json()
    assert client.post(base + "/edits", json=payload).json() == [first, second]
    data = client.get(
        base, params={"assignee_id": actor.id, "screen_kind": "list", "q": "/new"}
    )
    assert data.status_code == 200, data.text
    (row,) = data.json()["items"]
    assert row["id"] == first["id"]
    assert row["assignee"]["id"] == actor.id
    assert row["related_apis"][0]["id"] == api["id"]
    graph = diagram(client, project, "screen")
    assert (
        row["pending_count"]
        == next(
            node["pending_count"] for node in graph["nodes"] if node["id"] == row["id"]
        )
        == 1
    )
    assert (
        client.get(base, params={"group_id": group["id"]}).json()["items"][0]["id"]
        == second["id"]
    )
    assert client.get(base).json()["total"] == 2

    stale = {
        "request_id": str(uuid4()),
        "edits": [{"title": "保存しない行"}, payload["edits"][0]],
    }
    assert client.post(base + "/edits", json=stale).status_code == 409
    outsider = create_test_user(email="screen-assignee-outsider@example.com")
    invalid = {
        "request_id": str(uuid4()),
        "edits": [{"title": "保存しない担当者", "assignee_id": outsider.id}],
    }
    assert client.post(base + "/edits", json=invalid).status_code == 400
    assert client.get(base).json()["total"] == 2


def test_outbound_api_impact_only_compares_the_contract(client, context):
    _, project, specs = context
    base = workspace(project)
    provisional = client.post(
        specs,
        json={"title": "一覧の取得", "content": {"type": "api", "provisional": True}},
    )
    assert provisional.status_code == 201, provisional.text
    api = provisional.json()
    unrelated = create(client, specs, "screen")
    screen_data = client.post(
        specs,
        json={
            "title": "一覧",
            "content": {
                "type": "screen",
                "actions": [
                    {
                        "name": "初期表示",
                        "steps": [
                            {
                                "kind": "api",
                                "specification_id": api["id"],
                                "api_use": {
                                    "items": [{"name": "行", "direction": "output"}]
                                },
                            }
                        ],
                    }
                ],
            },
        },
    )
    assert screen_data.status_code == 201, screen_data.text
    screen = screen_data.json()
    endpoint = f"{base}/impact/{screen['id']}"
    assert client.get(endpoint).json()["items"] == []
    candidates = client.get(
        f"{base}/api-candidates", params={"api_ids": [api["id"], unrelated["id"]]}
    ).json()
    assert [item["id"] for item in candidates["items"]] == [api["id"]]
    updated = update_data(api)
    updated["content"].update(
        {
            "method": "GET",
            "path": "/assets",
            "operation": {"responses": {"200": {"description": "取得成功"}}},
        }
    )
    response = client.patch(f"{specs}/{api['id']}", json=updated)
    assert response.status_code == 200, response.text
    impact = client.get(endpoint)
    assert impact.status_code == 200, impact.text
    view = impact.json()
    assert view["source_version"] == screen["version"]
    (item,) = view["items"]
    assert item["change"]["before"] == "契約未確定"
    assert item["change"]["after"] == "GET /assets"
    assert item["change"]["subject"] == "初期表示 / 行"
    assert view["related_designs"][0]["id"] == api["id"]


def test_openapi_import_selected_version_and_fixed_export(client, context):
    _, project, specs = context
    base = workspace(project)
    group = client.post(
        f"{base}/collections", json={"kind": "api_set", "name": "備品API"}
    ).json()
    document = {
        "openapi": "3.1.1",
        "info": {"title": "備品", "version": "1.0"},
        "paths": {
            "/equipment": {
                "get": {
                    "summary": "備品を取得",
                    "operationId": "listEquipment",
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Equipment"}
                                },
                            },
                        }
                    },
                },
            }
        },
        "components": {
            "schemas": {
                "Equipment": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "maxLength": 100},
                    },
                }
            }
        },
    }
    inputs = {
        "collection_id": group["id"],
        "collection_version": 1,
        "document": document,
    }
    preview = client.post(f"{base}/openapi/import", json=inputs)
    assert preview.status_code == 200, preview.text
    assert preview.json()["changes"][0]["action"] == "add"
    result = client.post(
        f"{base}/openapi/import", json={**inputs, "selections": {"GET /equipment": 0}}
    )
    assert result.status_code == 200, result.text
    assert result.json()["applied"] == 1
    assert client.post(f"{base}/openapi/import", json=inputs).status_code == 409
    exported = client.get(
        f"{base}/openapi", params={"collection_id": group["id"]}
    ).json()
    assert exported["document"] == document

    design = diagram(client, project, "api")["nodes"][0]
    usage = client.get(
        f"{base}/collections/{group['id']}/api-usage",
        params={"category": "schemas", "name": "Equipment", "page_size": 1},
    )
    assert usage.status_code == 200, usage.text
    assert usage.json()["total"] == 1 and usage.json()["items"][0]["id"] == design["id"]
    unused = client.get(
        f"{base}/collections/{group['id']}/api-usage",
        params={"category": "schemas", "name": "Unused"},
    )
    assert unused.json()["items"] == []
    details = client.get(f"{specs}/{design['id']}").json()
    details["summary"] = "備品の検索に使う"
    edited = client.patch(f"{specs}/{design['id']}", json=update_data(details))
    assert edited.status_code == 200, edited.text
    approved = client.patch(
        f"{specs}/{design['id']}/status",
        json={"version": edited.json()["version"], "status": "approved"},
    )
    assert approved.status_code == 200, approved.text
    replacement = {
        **document,
        "components": {"schemas": {"Equipment": {"type": "object"}}},
    }
    assert (
        client.patch(
            f"{base}/collections/{group['id']}",
            json={
                "kind": "api_set",
                "name": "備品API",
                "version": 2,
                "configuration": {
                    key: value for key, value in replacement.items() if key != "paths"
                },
            },
        ).status_code
        == 200
    )
    fixed = client.get(
        f"{base}/openapi",
        params={"design_id": design["id"], "revision": approved.json()["version"]},
    )
    assert fixed.json()["document"] == document
    affected = client.get(f"{base}/impact/{design['id']}").json()
    assert affected["source_version"] == approved.json()["version"]
    assert any(
        item["level"] == "review" and "schemas / Equipment" in item["detail"]
        for item in affected["items"]
    )


def test_openapi_preserves_path_item_and_checks_inherited_parameters(client, context):
    _, project, specs = context
    base = workspace(project)
    group = client.post(
        f"{base}/collections", json={"kind": "api_set", "name": "契約"}
    ).json()
    path = "/equipment/{id}"
    parameter = {
        "name": "id",
        "in": "path",
        "required": True,
        "schema": {"type": "integer"},
    }
    document = {
        "openapi": "3.1.1",
        "info": {"title": "契約", "version": "1.0"},
        "paths": {
            "x-category": ["設備"],
            "/reserved": {},
            path: {
                "summary": "備品",
                "description": "共通の説明",
                "servers": [{"url": "https://test.example.invalid"}],
                "parameters": [{"$ref": "#/components/parameters/Identifier"}],
                "x-owner": "設備管理",
                "get": {
                    "summary": "備品取得",
                    "responses": {"200": {"description": "OK"}},
                },
                "delete": {
                    "summary": "備品削除",
                    "responses": {"204": {"description": "Removed"}},
                    "parameters": [{**parameter, "description": "削除対象"}],
                },
            },
        },
        "components": {"parameters": {"Identifier": parameter}},
    }
    payload = {
        "collection_id": group["id"],
        "collection_version": 1,
        "document": document,
    }
    selected = {f"GET {path}": 0, f"DELETE {path}": 0}
    imported = client.post(
        f"{base}/openapi/import", json={**payload, "selections": selected}
    )
    assert imported.status_code == 200, imported.text
    assert (
        client.get(f"{base}/openapi", params={"collection_id": group["id"]}).json()[
            "document"
        ]
        == document
    )
    operations = diagram(client, project, "api")["nodes"]
    design_id = next(row["id"] for row in operations if row["subtype"] == "GET")
    design_url = f"{specs}/{design_id}"
    row = client.get(design_url).json()
    edited = client.patch(
        design_url, json={**update_data(row), "summary": "備品を読む"}
    )
    assert edited.status_code == 200, edited.text
    approved = client.patch(
        design_url + "/status", json={"version": 2, "status": "approved"}
    )
    assert approved.status_code == 200, approved.text
    fixed = client.get(
        f"{base}/openapi", params={"design_id": design_id, "revision": 3}
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["document"]["paths"][path] == {
        key: value for key, value in document["paths"][path].items() if key != "delete"
    }
    assert "parameters" not in fixed.json()["document"]["paths"][path]["get"]
    document["components"]["parameters"]["Identifier"]["name"] = "incorrect"
    assert (
        client.post(
            f"{base}/openapi/import", json={**payload, "collection_version": 2}
        ).status_code
        == 400
    )


def test_legacy_foreign_key_targets_without_db_model_remain_editable(
    client, context, db
):
    _, project, specs = context
    source_column, target_column = str(uuid4()), str(uuid4())
    target_response = client.post(
        specs,
        json={
            "title": "参照先テーブル",
            "content": {
                "type": "database",
                "physical_name": "legacy_target",
                "columns": [
                    {"id": target_column, "physical_name": "id", "data_type": "integer"}
                ],
            },
        },
    )
    assert target_response.status_code == 201, target_response.text
    target = db.get(Specification, target_response.json()["id"])
    assert target is not None
    target.content = {
        key: value for key, value in target.content.items() if key != "collection_id"
    }
    db.commit()
    table = {
        "type": "database",
        "physical_name": "legacy_source",
        "columns": [
            {"id": source_column, "physical_name": "target_id", "data_type": "integer"}
        ],
        "constraints": [
            {
                "kind": "foreign_key",
                "name": "legacy_target_fk",
                "column_ids": [source_column],
                "target_id": target.id,
                "target_column_ids": [target_column],
            }
        ],
    }
    created = client.post(specs, json={"title": "参照元テーブル", "content": table})
    assert created.status_code == 201, created.text
    row = created.json()
    table["columns"].append({"id": str(uuid4()), "physical_name": "memo"})
    url = f"{specs}/{row['id']}"
    saved = client.patch(url, json={**update_data(row), "content": table})
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["content"]["columns"]) == 2

    model = client.post(
        f"{workspace(project)}/collections",
        json={"kind": "db_model", "name": "別モデル"},
    )
    assert model.status_code == 201, model.text
    invalid = client.patch(
        url,
        json={
            **update_data(saved.json()),
            "content": {**table, "collection_id": model.json()["id"]},
        },
    )
    assert invalid.status_code == 400, invalid.text
    assert "同じDBモデル" in invalid.json()["message"]

    target.content = {
        key: value for key, value in target.content.items() if key != "columns"
    }
    db.commit()
    missing_columns = client.patch(
        url, json={**update_data(saved.json()), "content": table}
    )
    assert missing_columns.status_code == 400, missing_columns.text
    assert "参照カラムが見つかりません" in missing_columns.json()["message"]


def test_database_ddl_executes_in_disposable_database(client, context, db):
    _, project, specs = context
    name = "design_test_" + uuid4().hex[:10]
    first_id, second_id = str(uuid4()), str(uuid4())
    rows = []
    for table, identifier in [("equipment", first_id), ("loan", second_id)]:
        response = client.post(
            specs,
            json={
                "title": table,
                "content": {
                    "type": "database",
                    "namespace": name,
                    "physical_name": table,
                    "columns": [
                        {
                            "id": identifier,
                            "name": "ID",
                            "physical_name": "id",
                            "data_type": "bigint",
                            "nullable": False,
                        },
                        {
                            "name": "参照ID",
                            "physical_name": "related",
                            "data_type": "bigint",
                        },
                        {
                            "name": "計算済みID",
                            "physical_name": "calculated",
                            "data_type": "bigint",
                            "generated_expression": '"id" * 2',
                        },
                    ],
                    "constraints": [
                        {
                            "kind": "primary_key",
                            "name": f"{table}_pk",
                            "column_ids": [identifier],
                        }
                    ],
                },
            },
        )
        assert response.status_code == 201, response.text
        rows.append(response.json())
    for row, other, target_id in [
        (rows[0], rows[1], second_id),
        (rows[1], rows[0], first_id),
    ]:
        row["content"]["constraints"].append(
            {
                "kind": "foreign_key",
                "name": f"{row['title']}_fk",
                "column_ids": [row["content"]["columns"][1]["id"]],
                "target_id": other["id"],
                "target_column_ids": [target_id],
            }
        )
        result = client.patch(f"{specs}/{row['id']}", json=update_data(row))
        assert result.status_code == 200, result.text
    base = workspace(project)
    design_id = rows[0]["id"]
    table_only = client.get(
        f"{base}/ddl", params={"design_id": design_id, "scope": "table"}
    ).json()
    assert table_only["table_count"] == 1
    assert table_only["sql"].count("CREATE TABLE") == 1
    assert f'"{name}"."loan"' in table_only["prerequisites"]
    assert "REFERENCES" in table_only["sql"]
    dependencies = client.get(
        f"{base}/ddl", params={"design_id": design_id, "scope": "dependencies"}
    ).json()
    assert dependencies["table_count"] == 2
    assert not dependencies.get("prerequisites")
    assert dependencies["sql"].count("ALTER TABLE") == 2
    assert dependencies["sql"].rfind("CREATE TABLE") < dependencies["sql"].find(
        "ALTER TABLE"
    )
    model = client.get(
        f"{base}/ddl", params={"design_id": design_id, "scope": "model"}
    ).json()
    assert model["table_count"] == 2 and model["sql"] == dependencies["sql"]
    searched = diagram(
        client,
        project,
        "database",
        q=f"DB-{design_id:04}",
        state="draft",
        include_references=True,
    )
    assert searched["total"] == 1 and len(searched["edges"]) == 2
    assert [
        (edge["source_columns"], edge["target_columns"]) for edge in searched["edges"]
    ] == [(["related"], ["id"]), (["related"], ["id"])]
    assert searched["nodes"][0]["column_count"] == 3
    summary = diagram(
        client,
        project,
        "database",
        namespace=name,
        dictionary_columns=True,
        page_size=1,
    )
    assert summary["total"] == 2 and len(summary["nodes"]) == 1
    dictionary = summary["nodes"][0]["dictionary_columns"]
    assert [column["physical_name"] for column in dictionary["columns"]] == [
        "id",
        "related",
        "calculated",
    ]
    assert dictionary["primary_keys"] == [first_id]
    assert dictionary["foreign_keys"] == [rows[0]["content"]["columns"][1]["id"]]
    assert "dictionary_columns" not in searched["nodes"][0]
    assert searched["nodes"][0]["foreign_key_count"] == 1
    missing = client.get(
        f"{base}/ddl", params={"design_id": 2147483647, "scope": "table"}
    )
    assert missing.status_code == 404
    sql = client.get(f"{workspace(project)}/ddl").json()["sql"]
    assert sql.count("ALTER TABLE") == 2
    graph = diagram(client, project, "database", namespace=name)
    assert graph["total"] == 2 and len(graph["edges"]) == 2
    assert "PK" in graph["nodes"][0]["field_labels"][0]
    assert "FK" in graph["nodes"][0]["field_labels"][1]
    assert diagram(client, project, "database", namespace="empty")["total"] == 0
    db.execute(text(sql))
    assert (
        db.scalar(
            text(
                f'INSERT INTO "{name}"."equipment" (id) VALUES (4) RETURNING calculated'
            )
        )
        == 8
    )
    assert (
        db.scalar(
            text("SELECT count(*) FROM pg_tables WHERE schemaname=:namespace"),
            {"namespace": name},
        )
        == 2
    )


def test_review_pins_design_dependencies_and_fixed_ddl_uses_them(client, context):
    _, project, specs = context
    parent_col, child_col = str(uuid4()), str(uuid4())
    parent = client.post(
        specs,
        json={
            "title": "元の親テーブル",
            "content": {
                "type": "database",
                "physical_name": "parent_table",
                "columns": [{"id": parent_col, "physical_name": "original_id"}],
            },
        },
    ).json()
    child = client.post(
        specs,
        json={
            "title": "参照元テーブル",
            "summary": "親を参照する",
            "content": {
                "type": "database",
                "physical_name": "child_table",
                "columns": [{"id": child_col, "physical_name": "parent_id"}],
                "constraints": [
                    {
                        "kind": "foreign_key",
                        "name": "child_parent_fk",
                        "target_id": parent["id"],
                        "column_ids": [child_col],
                        "target_column_ids": [parent_col],
                    }
                ],
            },
        },
    )
    assert child.status_code == 201, child.text
    child_url, parent_url = f"{specs}/{child.json()['id']}", f"{specs}/{parent['id']}"
    placements = f"{workspace(project)}/placements"
    initial_place = {"specification_id": parent["id"], "x": 32, "y": 64}
    assert (
        client.put(placements, json={"placements": [initial_place]}).status_code == 200
    )
    review = client.patch(
        child_url + "/status", json={"version": 1, "status": "in_review"}
    )
    assert review.status_code == 200, review.text
    parent["content"]["physical_name"] = "changed_parent"
    parent["content"]["columns"][0]["physical_name"] = "changed_id"
    assert client.patch(parent_url, json=update_data(parent)).status_code == 200
    assert (
        client.put(
            placements, json={"placements": [{**initial_place, "x": 256, "version": 1}]}
        ).status_code
        == 200
    )
    approved = client.patch(
        child_url + "/status", json={"version": 2, "status": "approved"}
    )
    assert approved.status_code == 200, approved.text
    snapshot = client.get(child_url + "/revisions/3").json()["snapshot"]
    [pinned] = snapshot["dependencies"]
    assert pinned["version"] == 1 and pinned["title"] == "元の親テーブル"
    assert pinned["placements"] == [{"view": "all", "x": 32, "y": 64, "hidden": False}]
    assert (
        snapshot["dependencies"]
        == client.get(child_url + "/revisions/2").json()["snapshot"]["dependencies"]
    )
    exported = client.get(
        f"{workspace(project)}/ddl",
        params={"design_id": child.json()["id"], "revision": 3},
    )
    assert exported.status_code == 200, exported.text
    assert exported.json()["warnings"] == []
    ddl = exported.json()["sql"]
    assert 'REFERENCES "public"."parent_table" ("original_id")' in ddl
    assert 'CREATE TABLE "public"."parent_table"' not in ddl


def test_mockup_is_transformed_before_preview(client, context):
    _, project, _ = context
    preview = client.post(
        f"{workspace(project)}/mockup-preview",
        json={
            "html": (
                "<h2>備品</h2><script>sample</script>"
                '<a href="https://example.invalid">文言</a><input onfocus="sample">'
                '<img src="https://example.invalid/image.png">'
            ),
            "css": (
                ".sample { background-image: "
                'url("https://example.invalid/sample.png"); }'
            ),
        },
    )
    assert preview.status_code == 200, preview.text
    document = preview.json()["document"]
    assert "<h2>備品</h2>" in document
    assert "<script" not in document and "onfocus" not in document
    assert "example.invalid" not in document
    assert "default-src 'none'" in document
    assert preview.json()["css_blocked"] is True


def test_mockup_keeps_inline_style_svg_and_media_query(client, context):
    """見た目に使う記述は残し、外部参照・スクリプトにつながるものだけを除く。"""
    _, project, _ = context

    def preview(markup, css=""):
        response = client.post(
            f"{workspace(project)}/mockup-preview", json={"html": markup, "css": css}
        )
        assert response.status_code == 200, response.text
        document = response.json()["document"]
        return document.split("<body>")[1], document, response.json()["css_blocked"]

    media = "@media (width >= 40rem) and (max-width:900px){.a{color:red}}"
    body, document, blocked = preview(
        '<p style="color:red">赤</p>'
        '<p style="background:url(https://example.invalid/a.png)">青</p>'
        '<svg viewBox="0 0 24 24" onload="sample"><g transform="scale(2)">'
        '<path d="M0 0h9" stroke="red" fill="url(https://example.invalid/#a)"/></g>'
        '<text x="1" y="2">図 &lt;b&gt;</text><use href="https://example.invalid/#b"/>'
        "<foreignObject><p>中のHTML</p></foreignObject><script>sample</script></svg>"
        "<p>後ろ</p>",
        media,
    )
    assert not blocked and f"<style>{media}</style>" in document
    assert body == (
        '<p style="color:red">赤</p><p>青</p>'
        '<svg viewBox="0 0 24 24"><g transform="scale(2)">'
        '<path d="M0 0h9" stroke="red"></path></g>'
        '<text x="1" y="2">図 &lt;b&gt;</text></svg><p>後ろ</p></body></html>'
    )
    # 閉じ忘れても、後ろのHTML要素を図の中へ混ぜずに閉じる。
    assert preview("<svg><g><p>中</p>")[0] == "<svg><g></g></svg></body></html>"
    for css in (
        '@import "https://example.invalid/a.css";',
        "@media print{@font-face{src:local(a)}}",
        "@media print{a{background:url(b)}}",
        "@media (width </style><script>1</script>{}",
    ):
        _, document, blocked = preview("", css)
        assert blocked and "<style></style>" in document


def test_broken_mockup_image_does_not_break_screen_list(client, context):
    """画像データのないPNGは除外し、案件全体の画面一覧とプレビューを保つ。"""
    _, project, specs = context
    image = b64encode(png_without_image_data()).decode()
    mockup = {
        "id": str(uuid4()),
        "name": "受付",
        "html": f'<h2>受付</h2><img src="data:image/png;base64,{image}" alt="図">',
    }
    screen = create(client, specs, "screen")
    data = update_data(screen)
    data["content"] |= {
        "mockups": [mockup],
        "representative_preview": {"kind": "html", "target_id": mockup["id"]},
    }
    saved = client.patch(f"{specs}/{screen['id']}", json=data)
    assert saved.status_code == 200, saved.text
    [node] = diagram(client, project, "screen", thumbnails=True)["nodes"]
    assert [part["kind"] for part in node["thumbnail"]] == ["heading", "img"]
    preview = client.post(f"{workspace(project)}/mockup-preview", json=mockup)
    assert preview.status_code == 200, preview.text
    assert "<h2>受付</h2>" in preview.json()["document"]
    assert "data:image/png" not in preview.json()["document"]


def test_screen_thumbnail_uses_matching_wireframe_without_squashing(client, context):
    """代表がHTMLでも同じ状態のワイヤーを使い、長い画面は上部だけを写す。"""
    _, project, specs = context
    state, group = str(uuid4()), str(uuid4())
    icon = f'<img src="data:image/png;base64,{"A" * 4000}" alt="">'

    def board(name, components, state_id=None):
        return {
            "id": str(uuid4()),
            "name": name,
            "width": 1000,
            "height": 3000,
            "state_id": state_id,
            "components": components,
        }

    def layer(kind, x, y, **values):
        return {
            "id": str(uuid4()),
            "name": kind,
            "kind": kind,
            "x": x,
            "y": y,
            "width": 200,
            "height": 60,
        } | values

    mockups = [
        {"id": str(uuid4()), "name": "基本", "html": f"{icon}<h1>受付</h1><p>本文</p>"},
        {"id": str(uuid4()), "name": "確認", "html": "<p>確認</p>", "state_id": state},
    ]
    content = {
        "states": [{"id": state, "name": "確認"}],
        "mockups": mockups,
        "artboards": [
            board("旧案", [layer("table", 0, 0)]),
            board(
                "基本",
                [
                    layer("container", 100, 60, id=group, width=950, height=900),
                    layer("heading", 100, 60, parent_id=group),
                    layer("text", 0, 0, hidden=True),
                    layer("button", 0, 600),
                ],
            ),
            board("確認", [layer("modal", 500, 300)], state),
        ],
    }
    screen = create(client, specs, "screen")

    def thumbnail(target, **changes):
        nonlocal screen
        data = update_data(screen)
        data["content"] |= content | changes
        data["content"]["representative_preview"] = {
            "kind": "html",
            "target_id": target["id"],
        }
        saved = client.patch(f"{specs}/{screen['id']}", json=data)
        assert saved.status_code == 200, saved.text
        screen = saved.json()
        [node] = diagram(client, project, "screen", thumbnails=True)["nodes"]
        return node["thumbnail"]

    # 横1000なら縦600までを枠に収め、枠の外・非表示は除き、入れ子は親の位置を足す。
    assert thumbnail(mockups[0]) == [
        {"x": 0.1, "y": 0.1, "width": 0.9, "height": 0.9, "kind": "container"},
        {"x": 0.2, "y": 0.2, "width": 0.2, "height": 0.1, "kind": "heading"},
    ]
    assert [part["kind"] for part in thumbnail(mockups[1])] == ["modal"]
    # ワイヤーがなければHTMLから作り、先頭の埋め込み画像で本文を失わない。
    parts = thumbnail(mockups[0], artboards=[])
    assert [part["kind"] for part in parts][-2:] == ["heading", "p"]


def test_change_impact_records_acknowledgement_without_editing_target(client, context):
    _, project, specs = context
    screen = create(client, specs, "screen")
    api = create(client, specs, "api")
    api["content"]["mappings"] = [
        {
            "source_path": "content/path",
            "target_id": screen["id"],
            "target_path": "content/route",
            "name": "連携先",
        }
    ]
    mapped = client.patch(f"{specs}/{api['id']}", json=update_data(api)).json()
    mapped["content"]["path"] = "/v2/login"
    changed = client.patch(f"{specs}/{api['id']}", json=update_data(mapped))
    assert changed.status_code == 200, changed.text
    overview_url = f"{workspace(project)}/overview"
    changed_id = changed.json()["id"]
    comment = client.post(
        f"{specs}/{changed_id}/comments",
        json={
            "field_path": "content/path",
            "body": "変更後のパスを確認してください",
            "specification_version": changed.json()["version"],
        },
    )
    assert comment.status_code == 201, comment.text
    overview = client.get(overview_url).json()
    assert [row["id"] for row in overview["unresolved_reviews"]] == [changed_id]
    assert [row["id"] for row in overview["impact_candidates"]] == [changed_id]
    url = f"{workspace(project)}/impact/{api['id']}"
    impact = client.get(url)
    assert impact.status_code == 200, impact.text
    analysis = impact.json()
    assert analysis["base_version"] == 2
    [item] = analysis["items"]
    assert item["target_id"] == str(screen["id"])
    assert item["level"] == "warning"
    decision = {
        "source_version": analysis["source_version"],
        "key": item["key"],
        "status": "confirmed",
    }
    assert client.put(url, json=decision).status_code == 200
    assert client.get(url).json()["items"][0]["status"] == "confirmed"
    assert client.get(overview_url).json()["impact_candidates"] == []
    assert client.put(url, json={**decision, "source_version": 2}).status_code == 409
    assert client.get(f"{specs}/{screen['id']}").json()["version"] == 1


def test_impact_identifies_reverse_mapping_with_unchanged_item_name(client, context):
    _, project, specs = context
    column, schema_id = str(uuid4()), str(uuid4())
    table = client.post(
        specs,
        json={
            "title": "備品",
            "content": {
                "type": "database",
                "physical_name": "equipment",
                "columns": [
                    {
                        "id": column,
                        "name": "名称",
                        "physical_name": "name",
                        "data_type": "varchar",
                        "length": 100,
                    }
                ],
            },
        },
    ).json()
    api = client.post(
        specs,
        json={
            "title": "備品登録",
            "content": {
                "type": "api",
                "method": "POST",
                "path": "/equipment",
                "operation": {
                    "responses": {"201": {"description": "OK"}},
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "name": {
                                            "x-syncnesto-id": schema_id,
                                            "type": "string",
                                            "maxLength": 100,
                                        }
                                    },
                                },
                            }
                        }
                    },
                },
                "mappings": [
                    {
                        "name": "備品名の保存",
                        "source_path": (
                            "content/operation/requestBody/content/application~1json/"
                            f"schema/properties/{schema_id}/type"
                        ),
                        "target_id": table["id"],
                        "target_path": f"content/columns/{column}/physical_name",
                    }
                ],
            },
        },
    )
    assert api.status_code == 201, api.text
    table["content"]["columns"][0]["length"] = 50
    changed = client.patch(f"{specs}/{table['id']}", json=update_data(table))
    assert changed.status_code == 200, changed.text
    impact = client.get(f"{workspace(project)}/impact/{table['id']}")
    assert impact.status_code == 200, impact.text
    [item] = impact.json()["items"]
    assert item["level"] == "error" and "最大文字数" in item["detail"]
    assert item["target_id"] == str(api.json()["id"]) and item["target_version"] == 1
    assert client.get(f"{specs}/{api.json()['id']}").json()["version"] == 1


def test_draft_api_requires_an_explicit_method_for_export(client, context):
    _, project, specs = context
    draft = client.post(
        specs,
        json={"title": "メソッド未定", "content": {"type": "api", "method": None}},
    )
    assert draft.status_code == 201, draft.text
    row = draft.json()
    assert row["content"]["method"] is None
    row["content"]["path"] = "/loans"
    edit = client.patch(f"{specs}/{row['id']}", json=update_data(row))
    assert edit.status_code == 200, edit.text
    output = client.get(f"{workspace(project)}/openapi").json()
    assert output["document"]["paths"] == {}
    assert "メソッド" in output["warnings"][0]


def test_related_screen_transition_details_are_atomic_and_retriable(client, context):
    _, project, specs = context
    source = create(client, specs, "screen")
    endpoint = f"{workspace(project)}/related-drafts"
    transition = str(uuid4())
    event = str(uuid4())
    command = {
        "kind": "screen",
        "source_id": source["id"],
        "source": update_data(source),
        "request_id": str(uuid4()),
        "title": "新しい遷移先",
        "transition": {
            "id": transition,
            "name": "詳細を開く",
            "mode": "drawer",
            "event_id": event,
            "condition": "担当者の場合",
        },
    }
    rejected = client.post(endpoint, json=command)
    assert rejected.status_code == 400, rejected.text
    assert client.get(specs, params={"q": command["title"]}).json()["total"] == 0
    command["create_transition_event"] = True
    saved = client.post(endpoint, json=command)
    assert saved.status_code == 201, saved.text
    assert client.post(endpoint, json=command).json() == saved.json()
    result = saved.json()
    content = result["source"]["content"]
    assert content["transitions"][0]["target_id"] == result["created"]["id"]
    assert content["transitions"][0]["mode"] == "drawer"
    assert content["transitions"][0]["condition"] == "担当者の場合"
    assert content["transitions"][0]["event_id"] == event
    assert content["actions"][0]["steps"][0]["transition_id"] == transition
    assert client.get(specs, params={"q": command["title"]}).json()["total"] == 1


def test_empty_group_removal_checks_version_and_does_not_remove_design(client, context):
    _, project, specs = context
    base = workspace(project)
    group = client.post(
        f"{base}/collections", json={"kind": "group", "name": "整理"}
    ).json()
    row = create(client, specs, "screen")
    membership = f"{base}/memberships/{row['id']}"
    current = client.put(
        membership, json={"version": row["version"], "group_ids": [group["id"]]}
    )
    assert current.status_code == 200, current.text
    url = f"{base}/groups/{group['id']}"
    assert client.get(f"{url}/removal-impact").json() == {
        "version": 1,
        "members": 1,
        "children": 0,
    }
    assert client.delete(url, params={"version": 1}).status_code == 400
    assert (
        client.put(
            membership, json={"version": current.json()["version"], "group_ids": []}
        ).status_code
        == 200
    )
    assert client.delete(url, params={"version": 2}).status_code == 409
    assert client.delete(url, params={"version": 1}).status_code == 204
    assert client.get(f"{specs}/{row['id']}").status_code == 200
    assert client.get(f"{url}/removal-impact").status_code == 404


def test_diagram_review_is_project_scoped_and_revision_checked(
    client, context, create_test_project, create_test_user, assign_project_role
):
    user, project, specs = context
    other = create_test_project()
    assign_project_role(user=user, project=other, role_key="project_admin")
    url = f"{workspace(project)}/screen-diagram/comments"
    foreign = f"{workspace(other)}/screen-diagram/comments"
    stale = client.get(url).json()["diagram_revision"]
    row = create(client, specs, "screen")
    assert (
        client.post(
            url, json={"diagram_revision": stale, "body": "旧版への新規指摘"}
        ).status_code
        == 409
    )
    rev = client.get(url).json()["diagram_revision"]
    saved = client.post(url, json={"diagram_revision": rev, "body": "図の分岐を確認"})
    assert saved.status_code == 201, saved.text
    anchor = saved.json()
    payload = {"diagram_revision": rev, "parent_id": anchor["id"], "body": "確認済み"}
    assert client.post(foreign, json=payload).status_code == 404
    reply = client.post(url, json=payload)
    assert reply.status_code == 201, reply.text
    assert reply.json()["parent_id"] == anchor["id"]
    assert client.get(f"{specs}/{row['id']}/comments").json() == []
    assert (
        client.patch(
            f"{url}/{anchor['id']}",
            json={"version": anchor["version"], "is_resolved": True},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"{url}/{anchor['id']}",
            json={"version": anchor["version"], "is_resolved": False},
        ).status_code
        == 409
    )
    assert client.get(url).json()["total"] == 2
    reader = create_test_user(email="diagram-review-reader@example.com")
    assign_project_role(user=reader, project=project, role_key="viewer")
    authorize_as(client, reader)
    assert client.get(url).status_code == 200
    assert (
        client.post(url, json={"diagram_revision": rev, "body": "閲覧者"}).status_code
        == 403
    )
    assert client.get(foreign).status_code in {403, 404}


def test_screen_list_retry_group_and_fetch_exact_ids(
    client,
    context,
    create_test_project,
    create_test_user,
    assign_project_role,
):
    actor, project, specs = context
    base = f"{workspace(project)}/screen-list"
    parent = client.post(
        base + "/groups", json={"request_id": str(uuid4()), "name": "受付"}
    )
    assert parent.status_code == 201, parent.text
    command = {
        "request_id": str(uuid4()),
        "name": "受付詳細",
        "parent_id": parent.json()["id"],
    }
    first = client.post(base + "/groups", json=command)
    assert first.status_code == 201, first.text
    assert client.post(base + "/groups", json=command).json() == first.json()
    assert (
        client.post(base + "/groups", json={**command, "name": "別名"}).status_code
        == 409
    )
    assert len(client.get(workspace(project) + "/collections").json()) == 2

    screen = create(client, specs, "screen")
    api = create(client, specs, "api")
    other = create_test_project()
    assign_project_role(user=actor, project=other, role_key="project_admin")
    foreign = create(client, f"/projects/{other.id}/specifications", "screen")
    response = client.get(
        base + "/rows", params={"ids": [foreign["id"], api["id"], screen["id"]]}
    )
    assert response.status_code == 200, response.text
    assert [row["id"] for row in response.json()] == [screen["id"]]
    reader = create_test_user(email="read-only-v35@example.com")
    assign_project_role(user=reader, project=project, role_key="viewer")
    authorize_as(client, reader)
    assert client.get(base + "/rows", params={"ids": [screen["id"]]}).status_code == 403
    assert client.post(base + "/groups", json=command).status_code == 403


def test_screen_duplicate_preserves_design_without_source_revision_or_edges(
    client,
    db,
    context,
    create_test_user,
    assign_project_role,
):
    _, project, specs = context
    base = f"{workspace(project)}/screen-list"
    source = create(client, specs, "screen")
    target = create(client, specs, "screen")
    api = create(client, specs, "api")
    field, event, transition, step, board, component = (str(uuid4()) for _ in range(6))
    edit = update_data(source)
    edit["content"].update(
        {
            "route": "/original",
            "fields": [{"id": field, "name": "確認", "options_api_id": api["id"]}],
            "actions": [
                {
                    "id": event,
                    "field_id": field,
                    "steps": [
                        {"id": step, "kind": "transition", "transition_id": transition},
                        {
                            "kind": "api",
                            "specification_id": api["id"],
                            "on_success": step,
                            "api_use": {
                                "items": [{"direction": "input", "field_ids": [field]}]
                            },
                        },
                    ],
                }
            ],
            "transitions": [
                {"id": transition, "event_id": event, "target_id": target["id"]}
            ],
            "artboards": [
                {
                    "id": board,
                    "components": [
                        {
                            "id": component,
                            "kind": "button",
                            "event_id": event,
                            "field_id": field,
                        },
                    ],
                }
            ],
            "representative_preview": {"kind": "wireframe", "target_id": board},
        }
    )
    updated = client.patch(f"{specs}/{source['id']}", json=edit)
    assert updated.status_code == 200, updated.text
    source = updated.json()
    url = f"{base}/{source['id']}/duplicate"
    command = {
        "request_id": str(uuid4()),
        "title": "複製画面",
        "source_version": source["version"],
    }
    wrong_source = client.post(url, json={**command, "source_version": 1})
    assert wrong_source.status_code == 409
    saved = client.post(url, json=command)
    assert saved.status_code == 201, saved.text
    result = saved.json()
    assert client.post(url, json=command).json() == result
    assert client.post(url, json={**command, "title": "重複不可"}).status_code == 409
    from sqlalchemy import select

    from app.models.audit_log import AuditLog

    records = db.scalars(
        select(AuditLog).where(
            AuditLog.event_type == "specification.created",
            AuditLog.project_id == project.id,
            AuditLog.resource_id == result["id"],
        )
    ).all()
    assert len(records) == 1
    assert source == client.get(f"{specs}/{source['id']}").json()
    copied = client.get(f"{specs}/{result['id']}").json()
    assert (
        result["id"] != source["id"]
        and copied["status"] == "draft"
        and copied["version"] == 1
    )
    content = copied["content"]
    assert (
        not content["route"]
        and not content["transitions"]
        and not copied.get("assignee_id")
    )
    (copied_field,) = content["fields"]
    (copied_event,) = content["actions"]
    (copied_board,) = content["artboards"]
    assert copied_board["id"] != board
    assert content["representative_preview"]["target_id"] == copied_board["id"]
    assert copied_board["components"][0]["id"] != component
    assert copied_board["components"][0]["event_id"] == copied_event["id"] != event
    assert copied_event["field_id"] == copied_field["id"] != field
    assert copied_event["steps"][0]["id"] != step
    assert not copied_event["steps"][0].get("transition_id")
    assert copied_event["steps"][1]["on_success"] == copied_event["steps"][0]["id"]
    assert copied_event["steps"][1]["api_use"]["items"][0]["field_ids"] == [
        copied_field["id"]
    ]
    assert copied_event["steps"][1]["specification_id"] == api["id"]
    excluded = client.post(
        url,
        json={
            **command,
            "request_id": str(uuid4()),
            "include_api": False,
            "include_transitions": True,
        },
    )
    assert excluded.status_code == 201, excluded.text
    content = client.get(f"{specs}/{excluded.json()['id']}").json()["content"]
    assert not content["fields"][0].get("options_api_id")
    assert not content["actions"][0]["steps"][1].get("api_use")
    assert (
        content["actions"][0]["steps"][0]["transition_id"]
        == content["transitions"][0]["id"]
        != transition
    )
    assert content["transitions"][0]["target_id"] == target["id"]
    reader = create_test_user(email="screen-v35-reader@example.com")
    assign_project_role(user=reader, project=project, role_key="viewer")
    authorize_as(client, reader)
    assert client.post(url, json=command).status_code == 403


def test_screen_import_checks_matches_and_creates_only_drafts(client, context):
    _, project, specs = context
    existing = create(client, specs, "screen")
    base = f"{workspace(project)}/screen-list"
    command = {
        "request_id": str(uuid4()),
        "rows": [{"title": existing["title"], "route": "/import", "summary": "目的"}],
    }
    preview = client.post(base + "/import?check_only=true", json=command)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "saved": [],
        "matching_names": [existing["title"].lower()],
        "matching_routes": [],
    }
    assert client.get(base).json()["total"] == 1
    saved = client.post(base + "/import", json=command)
    assert saved.status_code == 200, saved.text
    (row,) = saved.json()["saved"]
    assert row["id"] != existing["id"]
    assert client.post(base + "/import", json=command).json() == saved.json()
    copy = client.get(f"{specs}/{row['id']}").json()
    assert copy["status"] == "draft" and copy["summary"] == "目的"
    assert copy["content"]["route"] == "/import" and not copy["content"]["transitions"]
    assert (
        client.post(
            base + "/import",
            json={**command, "rows": [{"title": "X", "id": existing["id"]}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            base + "/import", json={**command, "rows": [{"title": "X"}] * 101}
        ).status_code
        == 422
    )
    massive = [
        {"title": f"大量 {index}", "summary": "あ" * 10000} for index in range(80)
    ]
    assert (
        client.post(base + "/import", json={**command, "rows": massive}).status_code
        == 422
    )
    assert client.get(base).json()["total"] == 2


def test_openapi_project_export_rejects_conflicts_and_partial_inspection_is_opt_in(
    client, context
):
    _, project, specs = context
    base = workspace(project)
    collections = [
        client.post(
            f"{base}/collections",
            json={"kind": "api_set", "name": name},
        ).json()
        for name in ("Accounts", "Reports")
    ]

    def create_api(path, operation, collection_id=None):
        response = client.post(
            specs,
            json={
                "title": path,
                "content": {
                    "type": "api",
                    "method": "GET",
                    "path": path,
                    "operation": operation,
                    "collection_id": collection_id,
                },
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    operation = {"responses": {"200": {"description": "OK"}}}
    create_api("/accounts", operation, collections[0]["id"])
    create_api("/reports", operation, collections[1]["id"])
    result = client.get(f"{base}/openapi", params={"scope": "project"})
    assert result.status_code == 200, result.text
    assert set(result.json()["document"]["paths"]) == {"/accounts", "/reports"}

    create_api("/accounts", operation, collections[1]["id"])
    result = client.get(f"{base}/openapi", params={"scope": "project"})
    assert result.status_code == 400
    assert "/accounts" in result.text

    reference = "#/components/schemas/NotAvailable"
    identifier = create_api(
        "/pending-schema",
        {
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {"application/json": {"schema": {"$ref": reference}}},
                }
            }
        },
    )
    params = {"design_id": identifier}
    assert client.get(f"{base}/openapi", params=params).status_code == 400
    result = client.get(f"{base}/openapi", params={**params, "inspect": True})
    assert result.status_code == 200, result.text
    assert reference in result.text


def test_exports_check_total_size_before_loading(client, context, monkeypatch):
    """本文の合計が上限を超えるモデルは、読み込む前に拒否する。"""
    _, project, specs = context
    created = client.post(specs, json={"title": "表", "content": {"type": "database"}})
    assert created.status_code == 201, created.text
    path = f"{workspace(project)}/ddl"
    assert client.get(path).status_code == 200
    monkeypatch.setattr("app.repositories.specification.MAX_CONTENT_LOAD_BYTES", 10)
    assert client.get(path).status_code == 400
