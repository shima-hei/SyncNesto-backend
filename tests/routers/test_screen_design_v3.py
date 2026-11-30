"""画面設計v3の経路・仮登録・利用要求を同じ設計IDで検証する。"""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from tests.routers.test_design_workspace import diagram, workspace
from tests.routers.test_specifications import context as context
from tests.routers.test_specifications import create, update_data


def test_shared_layout_exceptions_belong_to_pinned_version(client, context):
    _, project, specs = context
    old_layer, new_layer = str(uuid4()), str(uuid4())
    created = client.post(
        specs,
        json={
            "title": "共通ヘッダー",
            "content": {
                "type": "screen",
                "screen_kind": "layout",
                "artboards": [{"components": [{"id": old_layer, "kind": "heading"}]}],
            },
        },
    )
    assert created.is_success, created.text
    layout = created.json()
    later = update_data(layout)
    later["content"]["artboards"][0]["components"][0]["id"] = new_layer
    assert client.patch(f"{specs}/{layout['id']}", json=later).is_success
    screen = create(client, specs, "screen")
    data = update_data(screen)
    data["content"]["shared_layouts"] = [
        {
            "target_id": layout["id"],
            "version": layout["version"],
            "hidden_component_ids": [new_layer],
        }
    ]
    endpoint = f"{specs}/{screen['id']}"
    assert client.patch(endpoint, json=data).status_code == 400
    data["content"]["shared_layouts"][0]["hidden_component_ids"] = [old_layer]
    saved = client.patch(endpoint, json=data)
    assert saved.is_success, saved.text
    row = saved.json()
    pin = client.get(f"{endpoint}/revisions/{row['version']}").json()["snapshot"][
        "content"
    ]["shared_layouts"][0]
    assert pin["version"] == 1 and pin["hidden_component_ids"] == [old_layer]
    base = f"{workspace(project)}/shared-layouts"
    uses = client.get(f"{base}/{layout['id']}/uses")
    assert uses.is_success, uses.text
    assert uses.json()["items"] == [
        {"screen_id": row["id"], "screen_title": row["title"], "layout_version": 1}
    ]
    assert client.get(f"{base}/{row['id']}/uses").status_code == 404


def test_review_anchors_track_whole_design_items(client, context):
    _, _, specs = context
    screen = create(client, specs, "screen")
    target = create(client, specs, "screen")
    api = create(client, specs, "api")
    field, rule, event, step, request_item, transition, mapping = (
        str(uuid4()) for _ in range(7)
    )
    body = update_data(screen)
    body["content"].update(
        fields=[{"id": field, "name": "区分"}],
        states=[{"id": rule, "name": "エラー", "field_id": field, "display": "hidden"}],
        transitions=[{"id": transition, "name": "戻る", "target_id": target["id"]}],
        mappings=[
            {
                "id": mapping,
                "source_path": f"content/fields/{field}/name",
                "target_id": target["id"],
                "target_path": "content/route",
            }
        ],
        actions=[
            {
                "id": event,
                "steps": [
                    {
                        "id": step,
                        "kind": "api",
                        "specification_id": api["id"],
                        "api_use": {
                            "items": [{"id": request_item, "direction": "input"}]
                        },
                    }
                ],
            }
        ],
    )
    url = f"{specs}/{screen['id']}"
    saved = client.patch(url, json=body)
    assert saved.is_success, saved.text
    before = saved.json()
    paths = {
        f"content/states/{rule}",
        f"content/transitions/{transition}",
        f"content/mappings/{mapping}",
        f"content/actions/{event}/steps/{step}/api_use/items/{request_item}",
    }
    for path in paths:
        reviewed = client.post(
            f"{url}/comments",
            json={
                "specification_version": before["version"],
                "field_path": path,
                "body": "この設定を確認したい",
            },
        )
        assert reviewed.is_success, reviewed.text
    update = update_data(before)
    update["content"]["states"][0]["display"] = "visible"
    update["content"]["transitions"][0]["condition"] = "成功したとき"
    update["content"]["mappings"][0]["description"] = "差分"
    update["content"]["actions"][0]["steps"][0]["api_use"]["items"][0]["binding"] = (
        "固定値"
    )
    result = client.patch(url, json=update)
    assert result.is_success, result.text
    comments = client.get(f"{url}/comments").json()
    assert {item["field_path"] for item in comments if item["anchor_changed"]} == paths
    frozen = client.get(f"{url}/revisions/{before['version']}").json()["snapshot"]
    assert frozen["content"]["states"][0]["display"] == "hidden"


def test_provisional_api_merge_moves_live_usage_and_keeps_approved_snapshot(
    client, context
):
    _, project, specs = context
    base = workspace(project)
    duplicate = client.post(
        specs,
        json={
            "title": "統合する重複API",
            "content": {"type": "api", "method": None, "provisional": True},
        },
    ).json()
    primary = create(client, specs, "api")
    source, target = duplicate["id"], primary["id"]
    screen = create(client, specs, "screen")
    step_id, use_id, requirement_id = (str(uuid4()) for _ in range(3))
    data = update_data(screen)
    data["content"]["fields"] = [{"name": "選択肢", "options_api_id": source}]
    data["content"]["actions"] = [
        {
            "name": "集計",
            "steps": [
                {
                    "id": step_id,
                    "kind": "api",
                    "specification_id": source,
                    "api_use": {
                        "id": use_id,
                        "status": "checked",
                        "items": [
                            {
                                "id": requirement_id,
                                "name": "件数",
                                "direction": "output",
                            }
                        ],
                    },
                }
            ],
        }
    ]
    screen_url = f"{specs}/{screen['id']}"
    saved = client.patch(screen_url, json=data)
    assert saved.is_success, saved.text
    version = saved.json()["version"]
    for status in ("in_review", "approved"):
        changed = client.patch(
            f"{screen_url}/status", json={"status": status, "version": version}
        )
        assert changed.is_success, changed.text
        version = changed.json()["version"]
    revision_url = f"{screen_url}/revisions/{version}"
    frozen = client.get(revision_url).json()["snapshot"]
    endpoint = f"{base}/api-merges"
    params = {"source_id": source, "target_id": target}
    preview = client.get(endpoint + "/preview", params=params)
    assert preview.is_success, preview.text
    impact = preview.json()["screens"]
    assert [
        (row["status"], row["calls"], row["option_sources"], row["requirements"])
        for row in impact
    ] == [("approved", 1, 1, 1)]
    command = {
        **params,
        "fingerprint": preview.json()["fingerprint"],
        "request_id": str(uuid4()),
    }
    changed = client.patch(
        f"{specs}/{target}", json={**update_data(primary), "title": "確定先を更新"}
    )
    assert changed.is_success, changed.text
    assert client.post(endpoint, json=command).status_code == 409
    command["fingerprint"] = client.get(endpoint + "/preview", params=params).json()[
        "fingerprint"
    ]
    merged = client.post(endpoint, json=command)
    assert merged.is_success, merged.text
    assert client.post(endpoint, json=command).json() == merged.json()
    live = client.get(screen_url).json()
    assert live["status"] == "draft" and live["version"] == version + 1
    assert live["content"]["fields"][0]["options_api_id"] == target
    step = live["content"]["actions"][0]["steps"][0]
    use = step["api_use"]
    assert (step["id"], step["specification_id"], use["id"]) == (
        step_id,
        target,
        use_id,
    )
    assert use["items"][0]["id"] == requirement_id and use["status"] == "pending"
    assert client.get(revision_url).json()["snapshot"] == frozen
    retired = client.get(f"{specs}/{source}").json()
    assert retired["content"]["superseded_by_id"] == target
    search = client.get(
        f"{base}/api-candidates", params={"q": duplicate["title"]}
    ).json()
    assert search["total"] == 0
    attempt = update_data(live)
    attempt["content"]["fields"][0]["options_api_id"] = source
    assert client.patch(screen_url, json=attempt).status_code == 400


def test_related_draft_retry_search_and_reuse(client, context):
    actor, project, specs = context
    base = workspace(project)
    first = create(client, specs, "screen")
    second = create(client, specs, "screen")
    event, step, use = (str(uuid4()) for _ in range(3))
    first["content"]["actions"] = [
        {"id": event, "name": "検索", "steps": [{"id": step, "kind": "api"}]}
    ]
    first["content"]["artboards"] = [
        {"name": "Desktop", "components": [{"kind": "button", "name": "操作未定"}]}
    ]
    command = {
        "request_id": str(uuid4()),
        "kind": "api",
        "title": "在庫検索API",
        "source_id": first["id"],
        "source": update_data(first),
        "event_id": event,
        "step_id": step,
        "assignee_id": actor.id,
        "api": {"method": "GET", "path": "/v3/search"},
    }
    failed = client.post(
        f"{base}/related-drafts", json={**command, "event_id": str(uuid4())}
    )
    assert failed.status_code == 400, failed.text
    invalid_owner = client.post(
        f"{base}/related-drafts", json={**command, "assignee_id": 2147483647}
    )
    assert invalid_owner.status_code == 400, invalid_owner.text
    assert (
        client.get(f"{base}/api-candidates", params={"q": "在庫検索API"}).json()[
            "total"
        ]
        == 0
    )
    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = [
            workers.submit(client.post, f"{base}/related-drafts", json=command)
            for _ in range(2)
        ]
        made, replay = [operation.result() for operation in pending]
    assert made.status_code == 201, made.text
    assert replay.status_code == 201 and replay.json() == made.json(), replay.text
    assert client.post(f"{base}/related-drafts", json=command).json() == made.json()
    first = made.json()["source"]
    api_id = made.json()["created"]["id"]
    assert client.get(f"{specs}/{api_id}").json()["assignee_id"] == actor.id
    overview = client.get(f"{base}/overview")
    assert overview.status_code == 200, overview.text
    assert [row["id"] for row in overview.json()["undefined_operations"]] == [
        first["id"]
    ]
    first["content"]["actions"][0]["steps"][0]["api_use"]["items"] = [
        {
            "id": str(uuid4()),
            "direction": "input",
            "name": "検索語",
            "binding": "固定値",
        }
    ]
    first["content"]["actions"].append(
        {
            "id": str(uuid4()),
            "name": "再検索",
            "steps": [
                {"id": str(uuid4()), "kind": "api", "specification_id": api_id},
            ],
        }
    )
    second["content"]["actions"] = [
        {
            "id": str(uuid4()),
            "trigger": "初期表示",
            "steps": [
                {
                    "id": str(uuid4()),
                    "kind": "api",
                    "specification_id": api_id,
                    "api_use": {"id": use},
                },
            ],
        }
    ]
    for row in (first, second):
        changed = client.patch(f"{specs}/{row['id']}", json=update_data(row))
        assert changed.status_code == 200, changed.text
    candidate = client.get(f"{base}/api-candidates", params={"q": "検索語"})
    assert candidate.status_code == 200, candidate.text
    assert [
        (item["id"], item["maturity"], item["screen_count"])
        for item in candidate.json()["items"]
    ] == [(api_id, "requested", 2)]
    usage = client.get(f"{base}/api-uses/{api_id}")
    assert usage.status_code == 200, usage.text
    assert (
        usage.json()["screen_count"],
        usage.json()["total"],
        usage.json()["pending_count"],
    ) == (2, 3, 1)
    exported = client.get(f"{base}/openapi", params={"design_id": api_id})
    assert exported.status_code == 200, exported.text
    assert "/v3/search" not in exported.json()["document"]["paths"]
    api = client.get(f"{specs}/{api_id}").json()
    api["content"]["operation"] = {
        "operationId": "v3Search",
        "responses": {"200": {"description": "完了"}},
    }
    defined = client.patch(f"{specs}/{api_id}", json=update_data(api))
    assert defined.status_code == 200, defined.text
    assert client.get(f"{base}/api-uses/{api_id}").json()["total"] == 3
    assert (
        client.get(f"{base}/api-candidates", params={"q": "v3Search"}).json()["items"][
            0
        ]["maturity"]
        == "contract"
    )


def test_screen_route_versions_and_neighbor_scope(client, context):
    _, project, specs = context
    base = workspace(project)
    source, target, isolated = [create(client, specs, "screen") for _ in range(3)]
    transition_id = str(uuid4())
    source["content"]["transitions"] = [
        {
            "id": transition_id,
            "target_id": target["id"],
            "name": "詳細",
            "mode": "modal",
        }
    ]
    saved = client.patch(f"{specs}/{source['id']}", json=update_data(source))
    assert saved.status_code == 200, saved.text
    local = {
        "source_id": source["id"],
        "transition_id": transition_id,
        "version": 0,
        "screen_id": target["id"],
        "route": {
            "source_port": "right",
            "target_port": "left",
            "points": [{"x": 200, "y": 50}, {"x": 230, "y": 50}, {"x": 230, "y": 120}],
        },
    }
    invalid = {
        **local,
        "route": {
            **local["route"],
            "points": [{"x": 200, "y": 50}, {"x": 230, "y": 55}],
        },
    }
    assert client.put(f"{base}/screen-edge-placement", json=invalid).status_code == 422
    assert (
        client.put(
            f"{base}/screen-edge-placement", json={**local, "screen_id": isolated["id"]}
        ).status_code
        == 400
    )
    persisted = client.put(f"{base}/screen-edge-placement", json=local)
    assert persisted.status_code == 200, persisted.text
    assert client.put(f"{base}/screen-edge-placement", json=local).status_code == 409
    graph = diagram(client, project, "screen", screen_id=target["id"])
    assert {node["id"] for node in graph["nodes"]} == {source["id"], target["id"]}
    assert graph["edges"][0]["mode"] == "modal"
    assert graph["edges"][0]["route_placement"]["route"] == local["route"]
    assert "route_placement" not in diagram(client, project, "screen")["edges"][0]
    reset = client.put(
        f"{base}/screen-edge-placement", json={**local, "version": 1, "route": None}
    )
    assert reset.json() == {"version": 2, "route": None}
    assert (
        client.get(f"{specs}/{source['id']}").json()["version"]
        == saved.json()["version"]
    )


def test_frozen_screen_keeps_route_usage_and_provisional_contract(client, context):
    _, project, specs = context
    base = workspace(project)
    source, target = [create(client, specs, "screen") for _ in range(2)]
    api = client.post(
        specs,
        json={
            "title": "仮API",
            "content": {"type": "api", "method": None, "provisional": True},
        },
    )
    assert api.status_code == 201, api.text
    api = api.json()
    transition, event, step, use, requirement = (str(uuid4()) for _ in range(5))
    mockup_id, field_id = (str(uuid4()) for _ in range(2))
    source["content"].update(
        fields=[{"id": field_id, "name": "添付情報"}],
        mockups=[{"id": mockup_id, "name": "確認画面"}],
        annotations=[
            {
                "target_kind": "html",
                "target_id": mockup_id,
                "field_id": field_id,
                "x": 0.1,
                "y": 0.2,
                "width": 0.3,
                "height": 0.2,
                "source_fingerprint": "a" * 64,
                "viewport_width": 1024,
                "viewport_height": 650,
                "scroll_y": 620,
            }
        ],
    )
    source["content"]["transitions"] = [
        {"id": transition, "name": "詳細", "target_id": target["id"], "event_id": event}
    ]
    source["content"]["actions"] = [
        {
            "id": event,
            "steps": [
                {
                    "id": step,
                    "kind": "api",
                    "specification_id": api["id"],
                    "api_use": {
                        "id": use,
                        "items": [
                            {"id": requirement, "direction": "input", "name": "選択行"}
                        ],
                    },
                },
                {"id": str(uuid4()), "kind": "transition", "transition_id": transition},
            ],
        }
    ]
    saved = client.patch(f"{specs}/{source['id']}", json=update_data(source))
    assert saved.is_success, saved.text
    source = saved.json()
    route = {
        "source_port": "right",
        "target_port": "left",
        "points": [{"x": 255, "y": 88}, {"x": 278, "y": 88}, {"x": 278, "y": 160}],
    }
    path = {
        "source_id": source["id"],
        "version": 0,
        "transition_id": transition,
        "route": route,
    }
    placed = client.put(f"{base}/screen-edge-placement", json=path)
    assert placed.is_success, placed.text
    for status in ("in_review", "approved"):
        frozen = client.patch(
            f"{specs}/{source['id']}/status",
            json={
                "status": status,
                "version": source["version"],
                "pending_api_acknowledged": status == "approved",
            },
        )
        assert frozen.is_success, frozen.text
        source = frozen.json()
    revision_url = f"{specs}/{source['id']}/revisions/{source['version']}"
    response = client.get(revision_url)
    assert response.is_success, response.text
    before = response.json()["snapshot"]
    assert before["pending_api_acknowledged"] is True
    assert before["content"]["annotations"][0]["scroll_y"] == 620
    assert before["edge_placements"][0]["route"] == route
    dependency = next(
        item for item in before["dependencies"] if item["id"] == api["id"]
    )
    assert (
        dependency["version"] == api["version"]
        and not dependency["api_contract"]["defined"]
    )
    assert (
        before["content"]["actions"][0]["steps"][0]["api_use"]["items"][0]["id"]
        == requirement
    )
    reset = client.put(
        f"{base}/screen-edge-placement", json={**path, "version": 1, "route": None}
    )
    assert reset.is_success, reset.text
    api["content"].update(
        {
            "method": "GET",
            "path": "/equipment",
            "operation": {"responses": {"200": {"description": "完了"}}},
        }
    )
    detail = client.patch(f"{specs}/{api['id']}", json=update_data(api))
    assert detail.is_success, detail.text
    assert client.get(revision_url).json()["snapshot"] == before
    response = client.post(
        specs,
        json={
            "title": "設備テーブル",
            "content": {"type": "database", "physical_name": "assets"},
        },
    )
    assert response.status_code == 201, response.text
    table = response.json()
    converted = detail.json()
    converted["content"]["processing_steps"] = [
        {"kind": "db_read", "name": "データ読み込み", "specification_id": table["id"]},
        {"kind": "db_write", "name": "データ更新", "specification_id": table["id"]},
    ]
    assert client.patch(f"{specs}/{api['id']}", json=update_data(converted)).is_success
    usage = client.get(f"{base}/impact/{source['id']}")
    assert usage.status_code == 200, usage.text
    assert usage.json()["database_uses"] == [
        {
            "api_id": api["id"],
            "api_title": api["title"],
            "database_id": table["id"],
            "database_title": table["title"],
        }
    ]
