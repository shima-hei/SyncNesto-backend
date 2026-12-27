"""工程管理操作の版・認可・原子性を確認する。"""

from datetime import UTC, datetime
from io import BytesIO
from time import time
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from sqlalchemy import event

from app.models.audit_log import AuditLog
from app.models.task import Task, TaskChangeLog
from app.models.task_phase import ProjectPhase
from app.models.user import UserType
from tests.helpers.auth import authorize_as


def test_gantt_calendar_and_assumptions_keep_project_boundary(
    client, db, create_test_user, create_test_project, assign_project_role
):
    project, other = create_test_project(), create_test_project()
    editor = create_test_user()
    viewer = create_test_user(email="calendar-viewer@example.test")
    assign_project_role(user=editor, project=project, role_key="project_admin")
    assign_project_role(user=editor, project=other, role_key="project_admin")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    tasks = [
        Task(project_id=p.id, task_code="OWN-1", title=p.name) for p in (project, other)
    ]
    db.add_all(tasks)
    db.commit()
    own, foreign = [task.id for task in tasks]
    root = f"/projects/{project.id}/gantt"
    authorize_as(client, editor)
    event = {"kind": "leave", "event_date": "2028-02-29", "title": "案件内の予定"}
    created = client.post(root + "/events", json=event)
    assert created.status_code == 201
    row = created.json()
    assert client.post(root + "/events", json=event).status_code == 201
    assert len(client.get(root + "/events?start=2028-02-29&end=2028-02-29").json()) == 2
    assert client.get(root + "/events?end=2028-02-28").json() == []
    event_url = f"{root}/events/{row['id']}"
    assert (
        client.put(event_url, json={**event, "title": "会議", "version": 1}).status_code
        == 200
    )
    assert client.delete(event_url + "?version=1").status_code == 409
    assert client.delete(event_url + "?version=2").status_code == 204

    assumption = {
        "title": "仕様確定",
        "needed_on": "2028-02-28",
        "state": "waiting",
        "task_ids": [own],
        "source": {"kind": "task", "id": own},
    }
    assert (
        client.post(
            root + "/assumptions", json={**assumption, "task_ids": [foreign]}
        ).status_code
        == 400
    )
    assert (
        client.post(
            root + "/assumptions",
            json={**assumption, "source": {"kind": "task", "id": foreign}},
        ).status_code
        == 400
    )
    result = client.post(root + "/assumptions", json=assumption)
    assert result.status_code == 201, result.text
    stored = result.json()
    assert stored["task_ids"] == [own] and stored["source"]["id"] == own
    assert client.get(f"/projects/{other.id}/gantt/assumptions").json() == []
    assert (
        client.put(
            f"{root}/assumptions/{stored['id']}", json={**assumption, "version": 2}
        ).status_code
        == 409
    )

    authorize_as(client, viewer)
    assert len(client.get(root + "/assumptions").json()) == 1
    assert client.post(root + "/events", json=event).status_code == 403
    viewer.user_type = UserType.GUEST
    db.commit()
    authorize_as(client, viewer)
    assert client.get(root + "/assumptions").status_code == 403
    assert client.get(root + "/events").status_code == 403


def test_gantt_planning_preview_atomic_apply_and_internal_excel(
    client, db, create_test_user, create_test_project, assign_project_role
):
    actor, project = create_test_user(), create_test_project()
    assign_project_role(user=actor, project=project, role_key="project_admin")
    title = '=WEBSERVICE("https://example.test") & <予定>\x01 🗓'
    phase = ProjectPhase(
        project_id=project.id, name="旧工程", archived_at=datetime.now(UTC)
    )
    db.add(phase)
    db.flush()
    tasks = [
        Task(
            project_id=project.id,
            task_code=f"PLAN-{i}",
            title=title,
            description="既存ガントのタスク本文",
        )
        for i in range(3)
    ]
    tasks[0].phase_scope = "phase"
    tasks[0].phase_id = phase.id
    db.add_all(tasks)
    db.commit()
    ids = [task.id for task in tasks]
    root = f"/projects/{project.id}/gantt"
    authorize_as(client, actor)
    rows = [
        {
            "task_id": task_id,
            "version": 1,
            "start_date": "2028-02-29",
            "due_date": "2028-02-29",
            "estimated_minutes": 0,
        }
        for task_id in ids[:2]
    ]
    body = {"rows": rows}
    assert client.patch(root + "/planning", json=body).status_code == 409
    preview = client.post(root + "/planning-preview", json=body)
    assert preview.status_code == 200, preview.text
    token = preview.json()
    assert 890 < token["expires_at"] - time() <= 900
    assert client.get(f"/tasks/{ids[0]}").json()["start_date"] is None
    tampered = {
        "rows": [rows[0], {**rows[1], "estimated_minutes": 60}],
        "preview": token,
    }
    assert client.patch(root + "/planning", json=tampered).status_code == 400
    expired = {
        "expires_at": int(time()) - 1,
        "confirmation_hash": token["confirmation_hash"],
    }
    assert (
        client.patch(root + "/planning", json={**body, "preview": expired}).status_code
        == 409
    )
    assert (
        client.patch(
            f"/tasks/{ids[1]}/planning", json={"version": 1, "estimated_minutes": 10}
        ).status_code
        == 200
    )
    assert (
        client.patch(root + "/planning", json={**body, "preview": token}).status_code
        == 409
    )
    assert client.get(f"/tasks/{ids[0]}").json()["start_date"] is None
    rows[1]["version"] = 2
    token = client.post(root + "/planning-preview", json=body).json()
    result = client.patch(root + "/planning", json={**body, "preview": token})
    assert result.status_code == 200, result.text
    assert [item["version"] for item in result.json()] == [2, 3]
    assert all(item["start_date"] == "2028-02-29" for item in result.json())
    assert all(
        item["estimated_minutes"] == 0 and item["actual_start_date"] is None
        for item in result.json()
    )
    for saved in result.json():
        read_back = client.get(f"/tasks/{saved['id']}").json()
        assert read_back["updated_at"] == saved["updated_at"]
        assert read_back["version"] == saved["version"]
    audit = (
        db.query(AuditLog)
        .filter_by(
            project_id=project.id, actor_user_id=actor.id, event_type="task.updated"
        )
        .all()
    )
    grouped = [
        row for row in audit if "start_date" in row.extra_metadata["updated_fields"]
    ]
    assert {row.resource_id for row in grouped} == set(ids[:2])
    assert len({row.request_id for row in grouped}) == 1
    assert len(grouped) == 2
    history = db.query(TaskChangeLog).filter_by(project_id=project.id).all()
    assert {
        row.target_id
        for row in history
        if row.new_value
        and row.new_value.get("snapshot", {}).get("start_date") == "2028-02-29"
    } == set(ids[:2])
    assert (
        client.patch(root + "/planning", json={**body, "preview": token}).status_code
        == 409
    )

    export = {
        "scope": "visible",
        "task_ids": ids[:2],
        "start": "2028-02-28",
        "end": "2028-03-01",
    }
    assert (
        client.post(
            root + "/export", json={**export, "audience": "external"}
        ).status_code
        == 403
    )
    statements = []

    def track_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", track_statement)
    try:
        response = client.post(
            root + "/export", json={**export, "audience": "internal"}
        )
    finally:
        event.remove(bind, "before_cursor_execute", track_statement)
    assert response.status_code == 200, response.text
    assert any("task_gantt_orders" in statement for statement in statements)
    assert all("tasks.description" not in statement for statement in statements)
    assert {task["description"] for task in client.get(root).json()["tasks"]} == {
        "既存ガントのタスク本文"
    }
    with pytest.MonkeyPatch.context() as limited:
        for name in ("MAX_WORKBOOK_TASKS", "MAX_WORKBOOK_CELLS"):
            limited.setattr(f"app.services.gantt_workbook.{name}", 0)
            excess = client.post(
                root + "/export", json={**export, "audience": "internal"}
            )
            assert excess.status_code == 400, excess.text
            limited.undo()
    with ZipFile(BytesIO(response.content)) as workbook:
        assert sum("/worksheets/sheet" in path for path in workbook.namelist()) == 4
        assert not any("external" in path for path in workbook.namelist())
        grid = workbook.read("xl/worksheets/sheet1.xml")
        assert b"=WEBSERVICE" in grid and b"inlineStr" in grid
        assert b"<f" not in grid and b"hyperlink" not in grid
        assert b"&amp; &lt;" in grid
        cells = ElementTree.fromstring(grid).findall(".//{*}t")
        assert sum(cell.text == title.replace("\x01", "") for cell in cells) == 2
        wbs = ElementTree.fromstring(workbook.read("xl/worksheets/sheet2.xml"))
        assert sum(cell.text == "旧工程" for cell in wbs.findall(".//{*}t")) == 1
        assert b' r="H4" s="1"' in grid
        assert b"PLAN-2" not in grid
