"""1件の入力で、履歴・採番・表示や案件外の利用者へ影響が及ばないことを確認する。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.requirement import RequirementChangeLog
from tests.helpers.auth import authorize_as


@pytest.fixture
def setup(
    create_test_user,
    create_test_project,
    assign_project_role,
    create_test_requirement_document,
):
    """案件の編集者と、同じ組織にいるが案件に参加していない人を用意する。"""
    member = create_test_user(email="member@example.com")
    outsider = create_test_user(email="outsider@example.com")
    project = create_test_project()
    assign_project_role(user=member, project=project, role_key="member")
    document = create_test_requirement_document(project=project)
    return member, outsider, project, document


def nested(depth: int) -> dict:
    """指定した深さのJSONを作る。"""
    value: dict = {}
    for _ in range(depth):
        value = {"a": value}
    return value


def test_people_outside_project_cannot_be_selected(
    client: TestClient, db: Session, setup, create_test_requirement
) -> None:
    """氏名とメールを返す全ての欄で、案件外の人の新規指定だけを拒否する。"""
    member, outsider, project, document = setup
    legacy = create_test_requirement(document=document, requirement_code="REQ-100")
    legacy.owner_id = outsider.id
    db.commit()
    authorize_as(client, member)
    base = f"/projects/{project.id}"
    requirement = {
        "document_id": document.id,
        "requirement_type": "functional",
        "title": "要件",
    }
    issue = {"document_id": document.id, "title": "確認事項"}
    created = client.post(f"{base}/open-issues", json=issue).json()
    path = f"{base}/open-issues/{created['id']}"
    attempts = [
        ("POST", f"{base}/requirements", {**requirement, "owner_id": outsider.id}),
        ("POST", f"{base}/open-issues", issue | {"assignee_id": 999999}),
        ("PATCH", path, {"version": 1, "assignee_id": outsider.id}),
        (
            "POST",
            f"{path}/promote-to-requirement",
            {
                "version": 1,
                "requirement_type": "functional",
                "owner_id": outsider.id,
            },
        ),
        *(
            (
                "PATCH",
                f"{base}/requirement-documents/{document.id}",
                {"version": 1, field: outsider.id},
            )
            for field in ("author_id", "reviewer_id", "approver_id")
        ),
    ]
    for method, url, body in attempts:
        response = client.request(method, url, json=body)
        assert response.status_code == 400, (url, response.text)
        assert "outsider@example.com" not in response.text

    accepted = client.post(
        f"{base}/requirements", json={**requirement, "owner_id": member.id}
    )
    assert accepted.status_code == 201, accepted.text
    # 案件を離れた人が残る要件も、同じ値を送り返せばほかの項目を編集できる。
    kept = client.patch(
        f"{base}/requirements/{legacy.id}",
        json={"version": 1, "title": "変更後", "owner_id": outsider.id},
    )
    assert kept.status_code == 200, kept.text


@pytest.mark.parametrize("huge", ["9" * 90, "999999999", "000000000000000007"])
def test_manual_code_cannot_stop_auto_numbering(
    client: TestClient, setup, huge: str
) -> None:
    """巨大な番号を手入力した後も、要件・未決事項・タスクを続けて作れる。"""
    member, _, project, document = setup
    authorize_as(client, member)
    base = f"/projects/{project.id}"
    expected = ["008", "009"] if huge.endswith("7") else ["001", "002"]
    targets = [
        (
            f"{base}/requirements",
            "requirement_code",
            "REQ",
            {
                "document_id": document.id,
                "requirement_type": "functional",
                "title": "要件",
            },
        ),
        (
            f"{base}/open-issues",
            "issue_code",
            "ISSUE",
            {"document_id": document.id, "title": "確認事項"},
        ),
        (f"{base}/tasks", "task_code", "TASK", {"title": "作業"}),
    ]
    for url, field, prefix, body in targets:
        first = client.post(url, json={**body, field: f"{prefix}-{huge}"})
        assert first.status_code == 201, first.text
        codes = []
        for _ in range(2):
            response = client.post(url, json=body)
            assert response.status_code == 201, response.text
            codes.append(response.json()[field])
        assert [int(code.split("-")[1]) for code in codes] == [
            int(value) for value in expected
        ]


def test_deeply_nested_values_are_rejected_before_saving(
    client: TestClient, setup, create_test_requirement
) -> None:
    """応答へ変換できない深さの値を保存せず、通常の入れ子は受け付ける。"""
    member, _, project, document = setup
    requirement = create_test_requirement(document=document, requirement_code="REQ-001")
    authorize_as(client, member)
    details = f"/projects/{project.id}/requirements/{requirement.id}/details"
    body = {"detail_type": "screen"}
    assert (
        client.post(details, json={**body, "detail_json": nested(300)}).status_code
        == 422
    )
    created = client.post(details, json={**body, "detail_json": nested(20)})
    assert created.status_code == 201, created.text
    updated = client.patch(
        f"{details}/{created.json()['id']}", json={"detail_json": nested(300)}
    )
    assert updated.status_code == 422
    comment = client.post(
        f"/projects/{project.id}/comments",
        json={
            "document_id": document.id,
            "target_type": "requirement",
            "target_id": requirement.id,
            "body": "指摘",
            "target_anchor": nested(300),
        },
    )
    assert comment.status_code == 422, comment.text
    assert client.get(details).status_code == 200


def test_repeated_sections_do_not_grow_export_history(
    client: TestClient, db: Session, setup, create_test_requirement_section
) -> None:
    """同じ章を繰り返し指定しても、履歴には1件だけ残す。"""
    member, _, project, document = setup
    section = create_test_requirement_section(document=document)
    authorize_as(client, member)
    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": "markdown", "section_ids": [section.id] * 5000},
    )
    assert response.status_code == 200, response.text
    log = db.scalar(
        select(RequirementChangeLog).where(RequirementChangeLog.action == "exported")
    )
    assert log is not None and log.new_value is not None
    assert log.new_value["section_ids"] == [section.id]
