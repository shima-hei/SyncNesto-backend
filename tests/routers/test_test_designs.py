"""構造化テスト設計の認可・整合性・競合・ケース保持を検証する。"""

import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, text

from app.repositories.test_design import TestDesignRepository as DesignRepository
from app.services.test_design import TestDesignService as DesignService
from tests.helpers.auth import authorize_as


def graph(design):
    """多対多の小さな設計データを作る。"""
    item1, item2, factor, level, pattern1, pattern2 = [str(uuid4()) for _ in range(6)]
    return {
        **{key: design[key] for key in ("name", "description", "version")},
        "items": [
            {"id": item1, "code": "T001", "content": "ログイン"},
            {"id": item2, "code": "T002"},
        ],
        "factors": [{"id": factor, "name": "ユーザー"}],
        "levels": [{"id": level, "factor_id": factor, "name": "管理者"}],
        "patterns": [
            {"id": pattern1, "code": "P001"},
            {"id": pattern2, "code": "P002"},
        ],
        "values": [
            {
                "id": str(uuid4()),
                "pattern_id": pattern1,
                "factor_id": factor,
                "level_id": level,
            }
        ],
        "links": [
            {"id": str(uuid4()), "item_id": i, "pattern_id": p}
            for i, p in [(item1, pattern1), (item1, pattern2), (item2, pattern1)]
        ],
        "columns": [],
        "layout": {"cells": {}, "widths": {}, "heights": {}},
    }


@pytest.fixture
def design_context(client, create_test_user, create_test_project, assign_project_role):
    """プロジェクト管理者と設計書を用意する。"""
    user = create_test_user(email="design@example.com")
    project = create_test_project(project_code="DESIGN", name="設計")
    assign_project_role(user=user, project=project, role_key="project_admin")
    authorize_as(client, user)
    root = f"/projects/{project.id}/test-designs"
    response = client.post(root, json={"name": "ログイン設計"})
    assert response.status_code == 201, response.text
    design = response.json()
    return root, f"{root}/{design['id']}", design, user, project


def test_saved_response_matches_stored_order_and_content(client, design_context):
    """保存の応答は、送信順や同じ表示順に左右されず取得し直した内容と一致する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    data["items"][0]["position"] = 5
    data["columns"] = [{"id": str(uuid4()), "key": "custom_a", "label": "列"}]
    data["items"][1]["custom_values"] = {"custom_a": "値"}
    data["layout"]["cells"] = {"a:b": {"bold": True}}
    saved = client.put(url, json=data)
    assert saved.status_code == 200, saved.text
    assert saved.json() == client.get(url).json()
    data.update(version=saved.json()["version"], name="名称だけ変更")
    renamed = client.put(url, json=data)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json() == client.get(url).json()


def test_rename_preserves_graph_and_syncs_missing_cases(
    client, design_context, db, monkeypatch
):
    """名称変更だけなら構造を書き換えず、未生成ケースの補完は続ける。"""
    _, url, design, _, _ = design_context
    saved = client.put(url, json=graph(design)).json()
    cases = client.get(url + "/cases").json()
    missing = cases.pop()
    db.execute(
        text("DELETE FROM test_cases WHERE id = CAST(:id AS uuid)"),
        {"id": missing["id"]},
    )
    db.commit()
    writes = []
    original = DesignRepository.replace_graph

    def track(self, session, design_id, data, *, selections):
        writes.append(design_id)
        return original(self, session, design_id, data, selections=selections)

    monkeypatch.setattr(DesignRepository, "replace_graph", track)
    data = {
        key: value
        for key, value in saved.items()
        if key not in {"id", "project_id", "updated_at"}
    }
    data["name"] = "一覧から名称変更"
    response = client.put(url, json=data)
    assert response.status_code == 200, response.text
    renamed = response.json()
    assert renamed["version"] == saved["version"] + 1
    assert renamed["name"] == data["name"]
    assert all(renamed[k] == v for k, v in data.items() if k != "version")
    assert client.put(url, json=data).status_code == 409
    assert writes == []
    current = client.get(url + "/cases").json()
    assert len(current) == len(cases) + 1
    assert all(row in current for row in cases)
    assert any(row["source"] == missing["source"] for row in current)

    data.update(version=renamed["version"], name="名称と表示設定の同時変更")
    data["layout"]["widths"]["content"] = 210
    changed = client.put(url, json=data)
    assert changed.status_code == 200, changed.text
    assert changed.json()["layout"] == data["layout"]
    assert writes == [design["id"]]


def test_graph_roundtrip_conflict_and_case_preservation(client, design_context):
    """多対多、冪等生成、設計変更の影響、削除後の結果保持を確認する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    response = client.put(url, json=data)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["version"] == 2
    conflict = client.put(url, json=data)
    assert conflict.status_code == 409
    assert conflict.json()["current"]["version"] == 2
    cases = client.post(url + "/cases/generate", json={"version": 2}).json()
    assert len(cases) == 3
    assert len(client.post(url + "/cases/generate", json={"version": 2}).json()) == 3
    case = next(c for c in cases if c["source"]["item"]["code"] == "T001")
    assert case["acknowledged_source"] is None
    updated = client.patch(
        url + f"/cases/{case['id']}",
        json={
            "version": 1,
            "status": "passed",
            "actual_result": "成功",
            "notes": "記録",
        },
    )
    assert updated.status_code == 200, updated.text
    data["version"] = 2
    data["items"][0]["content"] = "変更後"
    assert client.put(url, json=data).status_code == 200
    changed = client.get(url + "/cases").json()
    old = next(c for c in changed if c["id"] == case["id"])
    assert old["stale"] is True
    assert old["source"]["item"]["content"] == "変更後"
    assert old["acknowledged_source"]["item"]["content"] == "ログイン"
    assert old["actual_result"] == "成功"
    assert old["notes"] == "記録"
    refreshed = client.post(url + f"/cases/{case['id']}/refresh", json={"version": 3})
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["actual_result"] == "成功"
    assert refreshed.json()["stale"] is False
    assert refreshed.json()["acknowledged_source"] is None
    data["version"] = 3
    data["items"] = []
    data["links"] = []
    assert client.put(url, json=data).status_code == 200
    archived = client.get(url + "/cases").json()
    assert len(archived) == 3
    assert all(not c["active"] for c in archived)
    assert next(c for c in archived if c["id"] == case["id"])["status"] == "passed"


def test_case_result_records_executor_and_not_applicable(client, design_context):
    """対象外の判断者と日時を保存し、設計確認後も維持する。"""
    _, url, design, user, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    case = next(
        row
        for row in client.get(url + "/cases").json()
        if row["source"]["item"]["code"] == "T001"
    )
    assert case["executed_by"] is None
    assert case["executed_at"] is None
    result = client.patch(
        url + f"/cases/{case['id']}",
        json={
            "version": case["version"],
            "status": "not_applicable",
            "actual_result": "",
            "notes": "今回のリリースでは対象外",
        },
    )
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["status"] == "not_applicable"
    assert saved["executed_by"] == user.id
    assert saved["executed_by_name"] == user.name
    assert saved["executed_at"]
    listed = next(
        row for row in client.get(url + "/cases").json() if row["id"] == case["id"]
    )
    assert listed["executed_at"] == saved["executed_at"]
    data["version"] = 2
    data["items"][0]["content"] = "変更後"
    assert client.put(url, json=data).status_code == 200
    refreshed = client.post(
        url + f"/cases/{case['id']}/refresh", json={"version": saved["version"] + 1}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["status"] == "not_applicable"
    assert refreshed.json()["executed_at"] == saved["executed_at"]


def test_save_syncs_cases_and_preserves_explicit_spacers(client, design_context):
    """保存だけでケースを生成し、区切り行は項目数・ケース数から除外する。"""
    root, url, design, _, _ = design_context
    data = graph(design)
    data["items"] = [
        {
            "id": str(uuid4()),
            "code": "T001",
            "target_feature": "ログイン画面",
            "content": "表示",
            "position": 0,
        },
        {"id": str(uuid4()), "code": str(uuid4()), "is_spacer": True, "position": 1},
        {
            "id": str(uuid4()),
            "code": "T002",
            "target_feature": "設定画面",
            "content": "保存",
            "position": 2,
        },
    ]
    data["factors"] = []
    data["levels"] = []
    data["patterns"] = []
    data["values"] = []
    data["links"] = []
    saved = client.put(url, json=data)
    assert saved.status_code == 200, saved.text
    assert [item["is_spacer"] for item in saved.json()["items"]] == [False, True, False]
    summary = client.get(root).json()[0]
    assert (summary["item_count"], summary["expanded_case_count"]) == (2, 2)
    cases = client.get(url + "/cases").json()
    assert len(cases) == 2
    assert {case["source"]["item"]["target_feature"] for case in cases} == {
        "ログイン画面",
        "設定画面",
    }
    first = cases[0]
    result = client.patch(
        url + f"/cases/{first['id']}",
        json={
            "version": first["version"],
            "status": "passed",
            "actual_result": "成功",
            "notes": "記録",
        },
    )
    assert result.status_code == 200, result.text
    data["version"] = 2
    data["items"][0]["content"] = "表示を確認"
    assert client.put(url, json=data).status_code == 200
    changed = next(
        case for case in client.get(url + "/cases").json() if case["id"] == first["id"]
    )
    assert changed["source"]["item"]["content"] == "表示を確認"
    assert changed["stale"] is True
    assert (changed["status"], changed["actual_result"], changed["notes"]) == (
        "passed",
        "成功",
        "記録",
    )


def test_new_combination_is_created_on_design_save(client, design_context):
    """組み合わせの追加時に実行者による生成操作を要求しない。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    assert len(client.get(url + "/cases").json()) == 3
    data["version"] = 2
    data["links"].append(
        {
            "id": str(uuid4()),
            "item_id": data["items"][1]["id"],
            "pattern_id": data["patterns"][1]["id"],
        }
    )
    assert client.put(url, json=data).status_code == 200
    cases = client.get(url + "/cases").json()
    assert len(cases) == 4
    assert all(case["active"] for case in cases)


def test_item_renumber_keeps_case_result_without_false_impact(client, design_context):
    """途中挿入による表示番号の変更だけでは、既存ケースを影響ありにしない。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    original = next(
        case
        for case in client.get(url + "/cases").json()
        if case["source"]["item"]["code"] == "T002"
    )
    assert (
        client.patch(
            url + f"/cases/{original['id']}",
            json={
                "version": original["version"],
                "status": "passed",
                "actual_result": "確認済み",
            },
        ).status_code
        == 200
    )
    data["version"] = 2
    data["items"][1]["code"] = "T003"
    data["items"][1]["position"] = 2
    data["items"].insert(
        1, {"id": str(uuid4()), "code": "T002", "position": 1, "content": "新規項目"}
    )
    assert client.put(url, json=data).status_code == 200
    cases = client.get(url + "/cases").json()
    assert len(cases) == 4
    retained = next(case for case in cases if case["id"] == original["id"])
    assert retained["source"]["item"]["code"] == "T003"
    assert retained["acknowledged_source"] is None
    assert retained["stale"] is False
    assert retained["status"] == "passed"
    assert retained["actual_result"] == "確認済み"
    data["version"] = 3
    data["items"][2]["content"] = "既存項目の変更"
    assert client.put(url, json=data).status_code == 200
    changed = next(
        case
        for case in client.get(url + "/cases").json()
        if case["id"] == original["id"]
    )
    assert changed["stale"] is True
    assert changed["acknowledged_source"]["item"]["code"] == "T003"


def test_case_change_keeps_last_acknowledged_design(client, design_context):
    """連続した設計変更でも前回確認済みの内容を維持する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    case = next(
        row
        for row in client.get(url + "/cases").json()
        if row["source"]["item"]["code"] == "T001"
    )
    data["version"] = 2
    data["items"][0]["steps"] = "必要項目を入力する"
    assert client.put(url, json=data).status_code == 200
    data["version"] = 3
    data["items"][0]["steps"] = "必要項目を入力し、ボタンを押す"
    assert client.put(url, json=data).status_code == 200
    changed = next(
        row for row in client.get(url + "/cases").json() if row["id"] == case["id"]
    )
    assert changed["stale"] is True
    assert changed["acknowledged_source"]["item"]["steps"] == ""
    assert changed["source"]["item"]["steps"] == "必要項目を入力し、ボタンを押す"
    refreshed = client.post(
        url + f"/cases/{case['id']}/refresh", json={"version": changed["version"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["acknowledged_source"] is None
    data["version"] = 4
    data["items"][0]["steps"] = "入力内容を見直し、ボタンを押す"
    assert client.put(url, json=data).status_code == 200
    changed_again = next(
        row for row in client.get(url + "/cases").json() if row["id"] == case["id"]
    )
    assert changed_again["acknowledged_source"]["item"]["steps"] == (
        "必要項目を入力し、ボタンを押す"
    )


def test_legacy_stale_case_reports_missing_previous_source(client, design_context, db):
    """移行前に変更されたケースの旧値を推測せず、欠損を維持する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    case = next(
        row
        for row in client.get(url + "/cases").json()
        if row["source"]["item"]["code"] == "T001"
    )
    data["version"] = 2
    data["items"][0]["content"] = "一度目の変更"
    assert client.put(url, json=data).status_code == 200
    db.execute(
        text(
            "UPDATE test_cases SET acknowledged_source = NULL "
            "WHERE id = CAST(:id AS uuid)"
        ),
        {"id": case["id"]},
    )
    db.commit()
    data["version"] = 3
    data["items"][0]["content"] = "二度目の変更"
    assert client.put(url, json=data).status_code == 200
    changed = next(
        row for row in client.get(url + "/cases").json() if row["id"] == case["id"]
    )
    assert changed["stale"] is True
    assert changed["acknowledged_source"] is None


def test_legacy_current_case_captures_source_before_change(client, design_context, db):
    """旧ケースが未変更なら次の設計保存時に変更前の内容を記録する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    case = next(
        row
        for row in client.get(url + "/cases").json()
        if row["source"]["item"]["code"] == "T001"
    )
    db.execute(
        text(
            "UPDATE test_cases SET acknowledged_source = NULL "
            "WHERE id = CAST(:id AS uuid)"
        ),
        {"id": case["id"]},
    )
    db.commit()
    data["version"] = 2
    data["items"][0]["content"] = "変更後"
    assert client.put(url, json=data).status_code == 200
    changed = next(
        row for row in client.get(url + "/cases").json() if row["id"] == case["id"]
    )
    assert changed["acknowledged_source"]["item"]["content"] == "ログイン"
    assert changed["source"]["item"]["content"] == "変更後"


def test_selection_changes_preserve_unchanged_cells_and_scope(
    client, design_context, db
):
    """表示順・未選択を保持し、期待値だけの編集では水準を書き直さない。"""
    _, url, design, user, project = design_context
    data = graph(design)
    first = data["values"][0]
    second = {
        **first,
        "id": str(uuid4()),
        "pattern_id": data["patterns"][1]["id"],
        "level_id": None,
        "position": 1,
    }
    data["values"].append(second)
    expected = {"id": str(uuid4()), "name": "成功"}
    data["expected_values"] = [expected]
    saved = client.put(url, json=data).json()
    data["version"] = saved["version"]
    data["values"].reverse()
    data["expected_selections"] = [
        {
            "id": str(uuid4()),
            "pattern_id": first["pattern_id"],
            "expected_value_id": expected["id"],
        }
    ]
    sql = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(("DELETE FROM", "INSERT INTO", "UPDATE")):
            sql.append(statement.split(" WHERE")[0])

    event.listen(db.get_bind(), "before_cursor_execute", record)
    try:
        edited = client.put(url, json=data)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record)
    assert edited.status_code == 200, edited.text
    assert any(s.startswith("INSERT INTO test_pattern_expected_values ") for s in sql)
    assert not any(" test_pattern_values " in s for s in sql)
    assert edited.json()["values"] == saved["values"]
    data["version"] = edited.json()["version"]
    first["pattern_id"], second["pattern_id"] = (
        second["pattern_id"],
        first["pattern_id"],
    )
    first["position"], second["position"] = 2, 0
    swapped = client.put(url, json=data)
    assert swapped.status_code == 200, swapped.text
    assert swapped.json()["values"] == [second, first]
    assert client.get(url).json() == swapped.json()
    data["version"] = swapped.json()["version"]
    first["level_id"] = None
    partial = client.put(url, json=data)
    assert partial.status_code == 200, partial.text
    assert partial.json()["values"] == [second, first]
    tenant = project.tenant_id
    db.info.update(tenant_id=tenant, tenant_user_id=user.id)
    repo = DesignRepository()
    visible = repo.graph(db, design["id"])
    assert len(visible["values"]) == 2 and len(visible["expected_selections"]) == 1
    db.info["tenant_id"] = tenant + 1
    hidden = repo.graph(db, design["id"])
    assert hidden["values"] == hidden["expected_selections"] == []


@pytest.mark.parametrize("field", ["values", "expected_selections"])
def test_foreign_selection_id_rolls_back_entire_edit(client, design_context, field):
    """選択のIDだけが別設計と衝突した場合にも、削除と他の編集を残さない。"""
    root, url, design, _, _ = design_context
    other = client.post(root, json={"name": "別設計"}).json()
    other_url = f"{root}/{other['id']}"
    data, foreign = graph(design), graph(other)
    for doc in (data, foreign):
        expected = {"id": str(uuid4()), "name": "成功"}
        doc["expected_values"] = [expected]
        doc["expected_selections"] = [
            {
                "id": str(uuid4()),
                "pattern_id": doc["patterns"][0]["id"],
                "expected_value_id": expected["id"],
            }
        ]
    before = client.put(url, json=data).json()
    untouched = client.put(other_url, json=foreign).json()
    data["version"] = before["version"]
    data["items"][0]["content"] = "保存してはいけない"
    data[field][0]["id"] = untouched[field][0]["id"]
    rejected = client.put(url, json=data)
    assert rejected.status_code == 409, rejected.text
    assert client.get(url).json() == before
    assert client.get(other_url).json() == untouched


def selection_for(data, index=0):
    """先頭の組み合わせに対する期待値の選択を作る。"""
    return {
        "id": str(uuid4()),
        "pattern_id": data["patterns"][0]["id"],
        "expected_value_id": data["expected_values"][index]["id"],
    }


def test_selection_moves_between_patterns_for_all_linked_items(client, design_context):
    """同じ表を使う複数項目で、解除側・追加側の因子値と未変更列を維持する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    table = str(uuid4())
    data["pattern_tables"] = [{"id": table, "name": "試験条件"}]
    data["links"] = []
    for item in data["items"]:
        item["pattern_table_id"] = table
    data["patterns"].append({"id": str(uuid4()), "code": "P003"})
    for row in data["patterns"] + data["factors"]:
        row["table_id"] = table
    data["values"].extend(
        {**data["values"][0], "id": str(uuid4()), "pattern_id": pattern["id"]}
        for pattern in data["patterns"][1:]
    )
    data["expected_values"] = [{"id": str(uuid4()), "table_id": table, "name": "成功"}]
    old = selection_for(data)
    data["expected_selections"] = [old]
    saved = client.put(url, json=data).json()
    before = {c["id"]: c for c in client.get(url + "/cases").json()}
    assert len(before) == 6
    new = {**selection_for(data), "pattern_id": data["patterns"][1]["id"]}
    response = client.patch(
        url + "/expected-selections",
        json={"version": saved["version"], "add": [new], "remove_ids": [old["id"]]},
    )
    assert response.status_code == 200, response.text
    after = client.get(url + "/cases").json()
    assert {c["id"] for c in after} == before.keys()
    for case in after:
        original = before[case["id"]]
        source = case["source"]
        code = source["pattern"]["code"]
        if code == "P003":
            assert case == original
        else:
            assert case["version"] == original["version"] + 1
            assert case["stale"] and case["acknowledged_source"] == original["source"]
            assert ("expected_value" in source) == (code == "P002")
            assert source["values"][0]["level"] == "管理者"


def test_selection_regenerates_missing_unrelated_case(client, design_context, db):
    """未生成の旧リンクが残る場合は非対象の水準も含めて復元する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    data["expected_values"] = [{"id": str(uuid4()), "name": "成功"}]
    saved = client.put(url, json=data).json()
    db.execute(
        text("DELETE FROM test_cases WHERE design_id=:d AND source_key=:k"),
        {"d": design["id"], "k": data["links"][0]["id"]},
    )
    db.commit()
    assert len(client.get(url + "/cases").json()) == 2
    added = {**selection_for(data), "pattern_id": data["patterns"][1]["id"]}
    response = client.patch(
        url + "/expected-selections",
        json={"version": saved["version"], "add": [added], "remove_ids": []},
    )
    assert response.status_code == 200, response.text
    cases = client.get(url + "/cases").json()
    assert len(cases) == 3
    assert sum(c["stale"] for c in cases) == 1
    assert sum(c["source"]["values"][0]["level"] == "管理者" for c in cases) == 2


def test_patch_expected_selections_syncs_cases_and_audit(client, design_context, db):
    """解除・再選択時も実行結果、確認済みの内容、未変更のケースを保持する。"""
    _, url, design, user, project = design_context
    data = graph(design)
    data["expected_values"] = [{"id": str(uuid4()), "name": "成功"}]
    old = client.put(url, json=data).json()
    cases = client.get(url + "/cases").json()
    case = next(c for c in cases if c["source"]["pattern"]["code"] == "P001")
    other = next(c for c in cases if c["source"]["pattern"]["code"] == "P002")
    response = client.patch(
        url + f"/cases/{case['id']}",
        json={"version": 1, "status": "passed", "actual_result": "成功", "notes": "済"},
    )
    assert response.status_code == 200
    path = url + "/expected-selections"
    row = selection_for(data)
    patch = {"version": old["version"], "add": [row], "remove_ids": []}
    response = client.patch(path, json=patch)
    assert response.status_code == 200, response.text
    saved = client.get(url).json()
    assert response.json() == {
        key: saved[key]
        for key in ("id", "project_id", "version", "updated_at", "expected_selections")
    }
    assert saved == old | response.json()
    assert saved["expected_selections"] == [row | {"position": 0}]
    assert saved["version"] == old["version"] + 1
    retry = client.patch(path, json=patch)
    assert retry.status_code == 409 and retry.json()["current"] == saved
    after = client.get(url + "/cases").json()
    changed = next(c for c in after if c["id"] == case["id"])
    assert changed["source"]["expected_value"]["name"] == "成功"
    assert changed["stale"] and changed["acknowledged_source"] == case["source"]
    assert changed["actual_result"] == "成功" and changed["notes"] == "済"
    assert other in after
    undo = {"version": saved["version"], "add": [], "remove_ids": [row["id"]]}
    assert client.patch(path, json=undo).json()["expected_selections"] == []
    current = client.get(url + "/cases").json()
    restored = next(c for c in current if c["id"] == case["id"])
    assert not restored["stale"] and restored["source"] == case["source"]
    assert restored["status"] == "passed" and other in current
    assert (
        db.scalar(
            text(
                "SELECT count(*) FROM audit_logs "
                "WHERE event_type='test_design.updated' "
                "AND project_id=:p AND actor_user_id=:u AND resource_id=:id"
            ),
            {"p": project.id, "u": user.id, "id": design["id"]},
        )
        == 3
    )


def test_patch_expected_selection_rejects_foreign_rows(client, design_context):
    """別表・別設計・不明な解除ID・ID衝突でも先に解除した行を失わない。"""
    root, url, design, _, _ = design_context
    other = client.post(root, json={"name": "別設計"}).json()

    def seed(target):
        data = graph(target)
        first, second = str(uuid4()), str(uuid4())
        data["pattern_tables"] = [
            {"id": first, "name": "甲"},
            {"id": second, "name": "乙"},
        ]
        data["links"] = []
        data["patterns"][1]["position"] = 1
        for row in data["patterns"] + data["factors"]:
            row["table_id"] = first
        data["expected_values"] = [
            {"id": str(uuid4()), "name": "甲", "table_id": first},
            {"id": str(uuid4()), "name": "乙", "table_id": second, "position": 1},
        ]
        data["expected_selections"] = [selection_for(data)]
        response = client.put(f"{root}/{target['id']}", json=data)
        assert response.status_code == 200, response.text
        return response.json()

    saved, foreign = seed(design), seed(other)
    selection = saved["expected_selections"][0]
    external = foreign["expected_selections"][0]
    endpoint = url + "/expected-selections"
    valid = {
        "version": saved["version"],
        "add": [selection_for(saved)],
        "remove_ids": [selection["id"]],
    }
    for changes, status in [
        ({"add": [selection_for(saved, 1)]}, 400),
        ({"add": [selection_for(foreign)]}, 400),
        ({"remove_ids": [external["id"]]}, 400),
        ({"add": [selection_for(saved) | {"id": external["id"]}]}, 409),
        ({"remove_ids": []}, 409),
        ({"add": [selection]}, 422),
        ({"add": [selection_for(saved), selection_for(saved)]}, 422),
        ({"add": [], "remove_ids": []}, 422),
        ({"description": "対象外"}, 422),
    ]:
        rejected = client.patch(endpoint, json=valid | changes)
        assert rejected.status_code == status, rejected.text
        assert client.get(url).json() == saved
    assert client.get(f"{root}/{other['id']}").json() == foreign
    assert client.patch(endpoint, json=valid).status_code == 200


def test_patch_expected_selection_scope(
    client, design_context, create_test_user, create_test_project, assign_project_role
):
    """所属案件の差し替えと閲覧者による解除を拒否する。"""
    _, url, design, user, project = design_context
    other = create_test_project(project_code="OTHER", name="別")
    assign_project_role(user=user, project=other, role_key="project_admin")
    data = graph(design)
    data["expected_values"] = [{"id": str(uuid4()), "name": "合格"}]
    saved = client.put(url, json=data).json()
    patch = {
        "version": saved["version"],
        "add": [selection_for(data)],
        "remove_ids": [],
    }
    wrong = f"/projects/{other.id}/test-designs/{design['id']}/expected-selections"
    assert client.patch(wrong, json=patch).status_code == 404
    viewer = create_test_user(email="view-only@example.com")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    authorize_as(client, viewer)
    assert client.patch(url + "/expected-selections", json=patch).status_code == 403
    assert client.get(url).json() == saved


def test_patch_expected_selection_and_full_save_share_lock(client, design_context):
    """同じ版で全体保存と差分保存が競合しても両方は確定させない。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    data["expected_values"] = [{"id": str(uuid4()), "name": "成功"}]
    saved = client.put(url, json=data).json()
    patch = {
        "version": saved["version"],
        "add": [selection_for(data)],
        "remove_ids": [],
    }
    data.update(version=saved["version"], name="別の編集")
    with ThreadPoolExecutor(max_workers=2) as pool:
        partial = pool.submit(client.patch, url + "/expected-selections", json=patch)
        whole = pool.submit(client.put, url, json=data)
    responses = [partial.result(), whole.result()]
    assert sorted(r.status_code for r in responses) == [200, 409]
    latest = client.get(url).json()
    assert latest["version"] == saved["version"] + 1
    assert bool(latest["expected_selections"]) == (partial.result().status_code == 200)
    assert (latest["name"] == data["name"]) == (whole.result().status_code == 200)
    assert (
        next(r for r in responses if r.status_code == 409).json()["current"] == latest
    )


def test_expected_value_roundtrip_and_impact(client, design_context):
    """共有パターンの期待値変更が利用ケース全件に伝播する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    expected_id = str(uuid4())
    data["expected_values"] = [{"id": expected_id, "name": "ログイン成功"}]
    data["expected_selections"] = [
        {
            "id": str(uuid4()),
            "pattern_id": data["patterns"][0]["id"],
            "expected_value_id": expected_id,
        }
    ]
    response = client.put(url, json=data)
    assert response.status_code == 200, response.text
    assert response.json()["expected_values"][0]["name"] == "ログイン成功"
    cases = client.post(url + "/cases/generate", json={"version": 2}).json()
    assert sum("expected_value" in c["source"] for c in cases) == 2
    data["version"] = 2
    data["expected_values"][0]["name"] = "ホームへ移動"
    assert client.put(url, json=data).status_code == 200
    assert sum(c["stale"] for c in client.get(url + "/cases").json()) == 2
    data["version"] = 3
    data["expected_selections"][0]["expected_value_id"] = str(uuid4())
    assert client.put(url, json=data).status_code == 422
    assert client.get(url).json()["version"] == 3
    data["expected_selections"] = []
    data["expected_values"] = []
    assert client.put(url, json=data).status_code == 200
    assert len(client.get(url + "/cases").json()) == 3


def test_multiple_expected_values(client, design_context):
    """複数期待値を保存・展開し、重複参照を拒否する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    data["expected_values"] = [
        {"id": str(uuid4()), "name": name} for name in ["成功", "履歴"]
    ]
    data["expected_selections"] = [
        {
            "id": str(uuid4()),
            "pattern_id": data["patterns"][0]["id"],
            "expected_value_id": row["id"],
        }
        for row in data["expected_values"]
    ]
    response = client.put(url, json=data)
    assert response.status_code == 200, response.text
    assert len(response.json()["expected_selections"]) == 2
    cases = client.post(url + "/cases/generate", json={"version": 2}).json()
    expanded = [c for c in cases if "expected_values" in c["source"]]
    assert len(expanded) == 2
    assert {v["name"] for v in expanded[0]["source"]["expected_values"]} == {
        "成功",
        "履歴",
    }
    data["version"] = 2
    data["expected_selections"].reverse()
    assert client.put(url, json=data).status_code == 200
    assert not any(c["stale"] for c in client.get(url + "/cases").json())
    data["version"] = 3
    data["expected_selections"].append(
        {**data["expected_selections"][0], "id": str(uuid4())}
    )
    assert client.put(url, json=data).status_code == 422
    data["expected_selections"] = data["expected_selections"][:1]
    assert client.put(url, json=data).status_code == 200
    assert sum(c["stale"] for c in client.get(url + "/cases").json()) == 2


def test_independent_tables_and_optional_case_expansion(client, design_context):
    """独立した表の参照と単独ケース・展開ケースを混在させる。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    t1, t2, item3 = [str(uuid4()) for _ in range(3)]
    data["pattern_tables"] = [
        {"id": t1, "name": "ログイン"},
        {"id": t2, "name": "権限"},
    ]
    data["links"] = []
    data["items"][0]["pattern_table_id"] = t1
    data["items"].append({"id": item3, "code": "T003", "pattern_table_id": t1})
    data["factors"][0]["table_id"] = t1
    for p in data["patterns"]:
        p["table_id"] = t1
    data["patterns"].append({"id": str(uuid4()), "code": "P001", "table_id": t2})
    response = client.put(url, json=data)
    assert response.status_code == 200, response.text
    assert len(client.get(url + "/cases").json()) == 5
    cases = client.post(url + "/cases/generate", json={"version": 2}).json()
    assert len(cases) == 5
    summary = client.get(url.rsplit("/", 1)[0]).json()[0]
    assert summary["item_count"] == 3
    assert summary["expanded_case_count"] == 5
    assert sum(c["source"]["pattern"] is None for c in cases) == 1
    assert len(client.post(url + "/cases/generate", json={"version": 2}).json()) == 5
    standalone = next(c for c in cases if c["source"]["pattern"] is None)
    assert (
        client.patch(
            url + f"/cases/{standalone['id']}",
            json={"version": 1, "status": "passed", "actual_result": "成功"},
        ).status_code
        == 200
    )
    data["version"] = 2
    data["items"][1]["content"] = "単独項目の変更"
    assert client.put(url, json=data).status_code == 200
    refreshed = client.post(
        url + f"/cases/{standalone['id']}/refresh", json={"version": 3}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["actual_result"] == "成功"
    data["version"] = 3
    data["items"][0]["pattern_table_id"] = None
    assert client.put(url, json=data).status_code == 200
    expanded = client.post(url + "/cases/generate", json={"version": 4}).json()
    assert sum(c["active"] for c in expanded) == 4
    assert len(expanded) == 6
    assert client.get(url.rsplit("/", 1)[0]).json()[0]["expanded_case_count"] == 4
    data["version"] = 4
    data["values"][0]["pattern_id"] = data["patterns"][-1]["id"]
    assert client.put(url, json=data).status_code == 422
    assert client.get(url).json()["version"] == 4


def test_legacy_matrix_migration_preserves_results(client, design_context, db):
    """旧スキーマのケースを移行し、結果と識別子を維持する。"""
    from app.db.session import engine

    _, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    cases = client.post(url + "/cases/generate", json={"version": 2}).json()
    case = cases[0]
    assert (
        client.patch(
            url + f"/cases/{case['id']}",
            json={"version": 1, "status": "passed", "actual_result": "移行前の結果"},
        ).status_code
        == 200
    )
    db.commit()
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/8d9e0f1a2b3c_pattern_tables.py"
    )
    spec = importlib.util.spec_from_file_location("pattern_table_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE test_cases SET item_pattern_id=source_key::uuid, "
                "source_key=NULL"
            )
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()
        # 旧migrationを単独で再実行したため、後続migrationの列を復元する。
        connection.execute(
            text("ALTER TABLE test_pattern_tables ADD COLUMN deleted_at TIMESTAMPTZ")
        )
    migrated = client.get(url).json()
    assert len(migrated["pattern_tables"]) == 1
    assert all(item["pattern_table_id"] for item in migrated["items"])
    assert not migrated["links"]
    assert migrated["version"] == 3
    regenerated = client.post(url + "/cases/generate", json={"version": 3}).json()
    assert len(regenerated) == 4
    retained = next(c for c in regenerated if c["id"] == case["id"])
    assert retained["actual_result"] == "移行前の結果"
    assert retained["active"] is True


def test_combination_label_migration(client, design_context, db):
    """旧自動名だけを短縮し、既存コードとの衝突を回避する。"""
    from app.db.session import engine

    _, url, design, _, _ = design_context
    data = graph(design)
    data["patterns"][1]["code"] = "組み合わせ001"
    data["patterns"].append({"id": str(uuid4()), "code": "独自の名前"})
    assert client.put(url, json=data).status_code == 200
    db.commit()
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/9e0f1a2b3c4d_multiple_pattern_expectations.py"
    )
    spec = importlib.util.spec_from_file_location("expectations_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()
    updated = client.get(url).json()
    assert {p["code"] for p in updated["patterns"]} == {"P001", "P002", "独自の名前"}
    assert updated["version"] == 3


def test_invalid_graph_rolls_back(client, design_context):
    """不正参照を保存せず、別因子の水準も拒否する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    data["values"][0]["level_id"] = str(uuid4())
    assert client.put(url, json=data).status_code == 422
    assert client.get(url).json()["version"] == 1
    data = graph(design)
    other_factor = str(uuid4())
    data["factors"].append({"id": other_factor, "name": "別因子"})
    data["levels"][0]["factor_id"] = other_factor
    assert client.put(url, json=data).status_code == 422


def test_other_design_ids_cannot_be_stolen(client, design_context):
    """別設計の既存IDを投入しても既存データを書き換えない。"""
    root, url, design, _, _ = design_context
    data = graph(design)
    assert client.put(url, json=data).status_code == 200
    other = client.post(root, json={"name": "別設計"}).json()
    data["name"] = "乗っ取り"
    rejected = client.put(f"{root}/{other['id']}", json=data)
    assert rejected.status_code == 409, rejected.text
    assert client.get(url).json()["name"] == "ログイン設計"
    assert client.get(f"{root}/{other['id']}").json()["items"] == []


@pytest.mark.parametrize("role", ["viewer", "member", "manager"])
def test_role_permissions(
    client, design_context, create_test_user, assign_project_role, role
):
    """設計編集とケース生成の権限を分ける。"""
    _, url, design, _, project = design_context
    user = create_test_user(email=f"{role}@example.com")
    assign_project_role(user=user, project=project, role_key=role)
    authorize_as(client, user)
    assert client.get(url).status_code == 200
    result = client.put(url, json=graph(design))
    assert result.status_code == (403 if role == "viewer" else 200)
    version = 1 if role == "viewer" else 2
    generated = client.post(url + "/cases/generate", json={"version": version})
    assert generated.status_code == (200 if role == "manager" else 403)
    assert client.delete(url, params={"version": version}).status_code == 403


def test_project_scope(
    client, design_context, create_test_user, create_test_project, assign_project_role
):
    """他プロジェクトへのパス差し替えと非所属アクセスを拒否する。"""
    _, url, design, user, _ = design_context
    other = create_test_project(project_code="OTHER", name="別")
    assign_project_role(user=user, project=other, role_key="project_admin")
    assert (
        client.get(f"/projects/{other.id}/test-designs/{design['id']}").status_code
        == 404
    )
    outsider = create_test_user(email="outside@example.com")
    authorize_as(client, outsider)
    assert client.get(url).status_code == 403


def rename_row(design, name="改訂"):
    """一覧から送る最小限の変更。"""
    return {"id": design["id"], "version": design["version"], "name": name}


def test_bulk_rename_stops_at_first_conflict(client, design_context, db):
    """前の行だけが確定し、再送しても二重に書き込まない。"""
    root, url, design, user, project = design_context
    stale = client.post(root, json={"name": "競合"}).json()
    last = client.post(root, json={"name": "未処理"}).json()
    latest = client.put(f"{root}/{stale['id']}", json=graph(stale)).json()
    first = client.put(url, json=graph(design)).json()
    cases = client.get(url + "/cases").json()
    missing = cases.pop()
    db.execute(
        text("DELETE FROM test_cases WHERE id = CAST(:id AS uuid)"),
        {"id": missing["id"]},
    )
    db.commit()
    request = {"changes": [rename_row(row) for row in (first, stale, last)]}
    response = client.post(root + "/bulk-rename", json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["project_id"] == project.id
    assert result["saved"] == [rename_row(first) | {"version": first["version"] + 1}]
    assert result["failed"]["id"] == stale["id"]
    assert result["failed"]["code"] == "VERSION_CONFLICT"
    assert result["failed"]["current"] == rename_row(latest, latest["name"])
    retry = client.post(root + "/bulk-rename", json=request).json()
    assert retry["saved"] == [] and retry["failed"]["id"] == first["id"]
    renamed = client.get(url).json()
    assert renamed == first | result["saved"][0] | {"updated_at": renamed["updated_at"]}
    assert client.get(f"{root}/{last['id']}").json() == last
    assert client.get(f"{root}/{stale['id']}").json() == latest
    current = client.get(url + "/cases").json()
    assert len(current) == len(cases) + 1
    assert all(row in current for row in cases)
    assert (
        db.scalar(
            text(
                "SELECT count(*) FROM audit_logs "
                "WHERE event_type='test_design.updated' "
                "AND project_id=:p AND actor_user_id=:u AND resource_id=:id"
            ),
            {"p": project.id, "u": user.id, "id": first["id"]},
        )
        == 2
    )  # 構造保存1回、名称変更1回。


def test_bulk_rename_preserves_standalone_and_pattern_cases(client, design_context):
    """パターン表を使う設計と使わない設計の任意列、書式、ケースを保持する。"""
    root, _, first, _, _ = design_context
    second = client.post(root, json={"name": "パターン"}).json()
    before = []
    for design in (first, second):
        url = f"{root}/{design['id']}"
        data = graph(design)
        table = str(uuid4())
        data["pattern_tables"] = [{"id": table, "name": "判定"}]
        for row in data["factors"] + data["patterns"]:
            row["table_id"] = table
        data["links"] = []
        if design == second:
            data["items"][0]["pattern_table_id"] = table
        data["columns"] = [{"id": str(uuid4()), "key": "custom_a", "label": "環境"}]
        data["items"][0]["custom_values"] = {"custom_a": "試験用"}
        data["layout"]["widths"] = {"custom_a": 120}
        response = client.put(url, json=data)
        assert response.status_code == 200, response.text
        cases = client.get(url + "/cases").json()
        assert len(cases) == (2 if design == first else 3)
        before.append((url, response.json(), cases))
    request = {"changes": [rename_row(row) for _, row, _ in before]}
    result = client.post(root + "/bulk-rename", json=request).json()
    assert result["failed"] is None and len(result["saved"]) == 2
    for (url, original, cases), saved in zip(before, result["saved"], strict=True):
        current = client.get(url).json()
        assert current == original | saved | {"updated_at": current["updated_at"]}
        assert client.get(url + "/cases").json() == cases
        # 実行保存時の限定取得と、通常の一覧再取得で状態・仕様を比較する。
        case = cases[0]
        case_url = url + f"/cases/{case['id']}"
        result = client.patch(
            case_url, json={"status": "passed", "version": case["version"]}
        )
        assert result.status_code == 200, result.text
        assert result.json() == client.get(url + "/cases").json()[0]
        assert result.json()["source"] == case["source"]
        assert not result.json()["stale"]
        execution = client.get(case_url + "/executions").json()[0]
        assert execution["design_version_at_execution"] == current["version"]
        assert execution["source"] == case["source"]


def test_bulk_rename_rejects_invalid_batch_before_writes(client, design_context):
    """末尾の入力不備でも先頭から保存しない。"""
    root, url, design, _, _ = design_context
    row = rename_row(design)
    second = row | {"id": row["id"] + 1}
    for changes in (
        [],
        [row, row],
        [row, second | {"name": "　 "}],
        [row, second | {"name": "欠\x00損"}],
        [row, second | {"name": "あ" * 201}],
        [row, second | {"description": "対象外"}],
        [row, second | {"version": True}],
        [row, second | {"version": 0}],
        [row | {"id": row["id"] + i} for i in range(31)],
    ):
        response = client.post(root + "/bulk-rename", json={"changes": changes})
        assert response.status_code == 422, response.text
    assert client.get(url).json() == design


def test_bulk_rename_scope(
    client, design_context, create_test_project, create_test_user, assign_project_role
):
    """別案件、組織差替え、閲覧者には現行値を返さず更新しない。"""
    root, url, design, user, project = design_context
    other = create_test_project(project_code="OTHER", name="別")
    assign_project_role(user=user, project=other, role_key="project_admin")
    data = {"changes": [rename_row(design)]}
    path = f"/projects/{other.id}/test-designs/bulk-rename"
    result = client.post(path, json=data).json()
    assert result["saved"] == []
    assert result["failed"]["code"] == "NOT_FOUND"
    assert result["failed"]["current"] is None
    for headers in ({"X-Tenant-ID": "999999"}, {}):
        if not headers:
            viewer = create_test_user(email="viewer@example.com")
            assign_project_role(user=viewer, project=project, role_key="viewer")
            authorize_as(client, viewer)
        response = client.post(root + "/bulk-rename", json=data, headers=headers)
        assert response.status_code == 403
        assert design["name"] not in response.text
    assert client.get(url).json() == design


@pytest.mark.parametrize(
    ("after_lock", "expected"), [(False, "NOT_FOUND"), (True, "FORBIDDEN")]
)
def test_bulk_rename_rechecks_membership(
    client, design_context, db, monkeypatch, after_lock, expected
):
    """所属失効時は取得前ならスコープ外、ロック後なら権限再検査で止める。"""
    root, _, design, user, project = design_context
    second = client.post(root, json={"name": "保持"}).json()
    original = DesignService.get

    def get(self, session, project_id, design_id, *, lock=False):
        def fetch():
            return original(self, session, project_id, design_id, lock=lock)

        row = fetch() if after_lock else None
        if lock and design_id == second["id"]:
            db.execute(
                text(
                    "UPDATE project_members SET deleted_at=now() "
                    "WHERE project_id=:p AND user_id=:u"
                ),
                {"p": project.id, "u": user.id},
            )
            db.commit()
        return row if after_lock else fetch()

    monkeypatch.setattr(DesignService, "get", get)
    data = {"changes": [rename_row(design), rename_row(second)]}
    result = client.post(root + "/bulk-rename", json=data).json()
    assert result["saved"] == [rename_row(design) | {"version": 2}]
    assert result["failed"]["code"] == expected
    assert result["failed"]["current"] is None
    assert (
        db.scalar(
            text("SELECT name FROM test_designs WHERE id=:id"), {"id": second["id"]}
        )
        == second["name"]
    )


def test_concurrent_updates_reject_one_writer(client, design_context):
    """同じversionで並行保存した場合、片方だけが成功する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.put(url, json=data), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert client.get(url).json()["version"] == 2


def test_deletion_disabled_patterns_and_case_conflict(client, design_context):
    """無効化・再有効化とケースの排他制御、設計削除を検証する。"""
    _, url, design, _, _ = design_context
    data = graph(design)
    data["patterns"][0]["enabled"] = False
    assert client.put(url, json=data).status_code == 200
    cases = client.post(url + "/cases/generate", json={"version": 2}).json()
    assert len(cases) == 1
    case = cases[0]
    update = {"version": 1, "status": "failed", "actual_result": "記録"}
    saved = client.patch(url + f"/cases/{case['id']}", json=update)
    assert saved.status_code == 200
    conflict = client.patch(url + f"/cases/{case['id']}", json=update)
    assert conflict.status_code == 409
    assert conflict.json()["current"] == saved.json()
    data["version"] = 2
    data["patterns"][0]["enabled"] = True
    assert client.put(url, json=data).status_code == 200
    assert len(client.post(url + "/cases/generate", json={"version": 3}).json()) == 3
    assert client.delete(url, params={"version": 2}).status_code == 409
    assert client.delete(url, params={"version": 3}).status_code == 204
    assert client.get(url + "/cases").status_code == 404
