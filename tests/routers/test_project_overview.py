"""横断概要の集計と履歴API。"""

from collections.abc import Callable
from datetime import date, timedelta

from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.models.qa import QaItem
from app.models.requirement import (
    Requirement,
    RequirementChangeLog,
    RequirementDocument,
)
from app.models.task import Task, TaskChangeLog
from app.models.test_design import (
    RequirementTestItem,
)
from app.models.test_design import (
    TestCase as CaseModel,
)
from app.models.test_design import (
    TestDesign as DesignModel,
)
from app.models.test_design import (
    TestExecution as ExecutionModel,
)
from app.models.test_design import (
    TestItem as ItemModel,
)
from app.models.user import User, UserType
from app.routers.projects import overview_service
from app.services.home import home_today
from app.services.test_design import TestDesignService as DesignService
from app.services.test_design_cases import case_sources, source_hash
from tests.helpers.auth import authorize_as


def test_overview_counts_current_entities_and_shows_project_activity(
    client: TestClient,
    db: Session,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    create_test_task: Callable[..., Task],
) -> None:
    """履歴実行数は現在のケース数に加えず、他案件は混入させない。"""
    user = create_test_user(email="overview@example.com")
    project = create_test_project(project_code="OVERVIEW")
    other = create_test_project(project_code="OTHER")
    assign_project_role(user=user, project=project, role_key="viewer")
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document, requirement_code="REQ-1")
    covered_requirement = create_test_requirement(
        document=document, requirement_code="REQ-2"
    )
    create_test_requirement(document=create_test_requirement_document(project=other))
    late = create_test_task(project=project, task_code="TASK-1", title="Late")
    late.due_date = date.today() - timedelta(days=3)
    bug = create_test_task(project=project, task_code="BUG-1", title="Issue")
    bug.task_type = "bug"
    create_test_task(project=other)
    db.add(
        RequirementChangeLog(
            document_id=document.id,
            target_type="requirement_item",
            target_id=requirement.id,
            action="updated",
            changed_by=user.id,
        )
    )
    db.add(
        TaskChangeLog(
            project_id=project.id,
            target_type="task",
            target_id=late.id,
            action="updated",
            changed_by=user.id,
        )
    )
    db.add(
        TaskChangeLog(
            project_id=project.id,
            target_type="task",
            target_id=bug.id,
            action="created",
            changed_by=user.id,
        )
    )

    design = DesignModel(
        project_id=project.id, name="Design", created_by=user.id, updated_by=user.id
    )
    db.add(design)
    db.flush()
    item = ItemModel(design_id=design.id, position=0, code="T001", content="Login")
    db.add(item)
    db.flush()
    db.add(
        AuditLog(
            tenant_id=project.tenant_id,
            event_type="test_design.updated",
            actor_user_id=user.id,
            project_id=project.id,
            resource_type="test_design",
            resource_id=design.id,
            extra_metadata={},
        )
    )
    db.add(
        RequirementTestItem(
            requirement_id=covered_requirement.id,
            item_id=item.id,
            created_by=user.id,
        )
    )
    db.commit()
    source = case_sources(DesignService().read(db, design))[str(item.id)]
    case = CaseModel(
        design_id=design.id,
        position=0,
        source_key=str(item.id),
        source=source,
        source_hash=source_hash(source),
        status="failed",
    )
    db.add(case)
    db.add(
        CaseModel(
            design_id=design.id,
            position=1,
            source_key="retired-item",
            source=source,
            source_hash=source_hash(source),
            status="passed",
        )
    )
    db.flush()
    db.add_all(
        [
            ExecutionModel(
                case_id=case.id,
                run_number=n,
                status="failed" if n == 2 else "passed",
                source=source,
                executed_by=user.id,
            )
            for n in (1, 2)
        ]
    )
    db.commit()
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}/overview")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["requirements"] == {"total": 2, "covered": 1, "uncovered": 1}
    assert data["tasks"] == {"total": 1, "done": 0, "overdue": 1, "blocked": 0}
    assert data["issues"] == {"total": 1, "open": 1}
    assert data["tests"] == {
        "total": 1,
        "executed": 1,
        "passed": 0,
        "failed": 1,
        "not_run": 0,
        "failed_without_issue": 1,
    }
    assert [item["kind"] for item in data["attention"]] == [
        "task_overdue",
        "test_failed_no_issue",
        "issue_open",
        "requirement_uncovered",
    ]
    kinds = {activity["kind"] for activity in data["activities"]}
    assert {"requirement", "task", "issue", "test_design", "test_execution"} <= kinds
    assert all(activity["actor_name"] == user.name for activity in data["activities"])

    history = client.get(f"/projects/{project.id}/activities?page_size=2")
    assert history.status_code == 200, history.text
    assert len(history.json()["items"]) == 2
    assert history.json()["has_more"] is True
    activities = f"/projects/{project.id}/activities"
    assert client.get(activities, params={"page": 100}).json()["items"] == []
    assert client.get(activities, params={"page": 101}).status_code == 400


def test_overview_requires_membership(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
) -> None:
    """非参加者へ横断情報を公開しない。"""
    user = create_test_user(email="outsider-overview@example.com")
    project = create_test_project()
    authorize_as(client, user)
    assert client.get(f"/projects/{project.id}/overview").status_code == 403
    assert client.get(f"/projects/{project.id}/activities").status_code == 403


def test_overview_omits_domain_without_read_permission(
    client: TestClient,
    monkeypatch: MonkeyPatch,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """個別ドメインを閲覧できない場合、ゼロ件と誤表示せず非表示にする。"""
    user = create_test_user(email="limited-overview@example.com")
    project = create_test_project()
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)
    monkeypatch.setattr(
        overview_service,
        "_can",
        lambda _db, _user, _project_id, code: code != "test_case:read",
    )
    response = client.get(f"/projects/{project.id}/overview")
    assert response.status_code == 200, response.text
    assert response.json()["tests"] is None
    assert response.json()["tasks"]["total"] == 0


def group_map(data: dict) -> dict[str, dict]:
    """種類を名前で引けるようにする。"""
    return {group["kind"]: group for group in data["attention_groups"]}


def add_qa(db: Session, project: Project, number: int, **values) -> QaItem:
    """採番と状態を指定してQ&Aを直接登録する。承認前の扱いには要件定義書が必須。"""
    if values.get("blocks_approval"):
        document = RequirementDocument(
            project_id=project.id, document_code=f"DOC-{number}", title="要件定義書"
        )
        db.add(document)
        db.flush()
        values["requirement_document_id"] = document.id
    item = QaItem(
        project_id=project.id,
        qa_code=f"QA-{number}",
        title=values.pop("title", f"質問{number}"),
        **values,
    )
    db.add(item)
    db.flush()
    return item


def test_attention_groups_keep_every_kind_visible(
    client: TestClient,
    db: Session,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    create_test_task: Callable[..., Task],
) -> None:
    """期限超過が多くてもほかの種類を隠さない（AC-14）。他案件は数えない。"""
    user = create_test_user(email="groups@example.com", name="担当 花子")
    project = create_test_project(project_code="GROUPS")
    other = create_test_project(project_code="GROUPS-OTHER")
    assign_project_role(user=user, project=project, role_key="viewer")
    today = home_today("Asia/Tokyo")
    for n in range(12):
        task = create_test_task(
            project=project, task_code=f"TASK-{n}", title=f"超過{n}"
        )
        task.due_date = today - timedelta(days=n + 1)
        task.assignee_id = user.id if n == 11 else None
    create_test_task(project=project, task_code="TASK-B").status = "blocked"
    for n in range(2):
        bug = create_test_task(project=project, task_code=f"BUG-{n}")
        bug.task_type = "bug"
        bug.priority = "critical" if n == 0 else "low"
    document = create_test_requirement_document(project=project)
    for n in range(3):
        create_test_requirement(document=document, requirement_code=f"REQ-{n}")
    create_test_task(project=other, task_code="OTHER").due_date = today - timedelta(90)
    add_qa(db, other, 1, due_date=today - timedelta(days=90), blocks_approval=True)
    db.commit()
    authorize_as(client, user)

    data = client.get(f"/projects/{project.id}/overview").json()
    assert data["today"] == today.isoformat()
    assert [(g["kind"], g["total"]) for g in data["attention_groups"]] == [
        ("task_blocked", 1),
        ("task_overdue", 12),
        ("issue_open", 2),
        ("requirement_uncovered", 3),
    ]
    groups = group_map(data)
    overdue = groups["task_overdue"]
    assert overdue["oldest_due_date"] == (today - timedelta(days=12)).isoformat()
    assert [item["title"] for item in overdue["items"]] == ["超過11", "超過10", "超過9"]
    assert [item["owner_name"] for item in overdue["items"]] == [
        "担当 花子",
        None,
        None,
    ]
    assert groups["issue_open"]["items"][0]["code"] == "BUG-0"
    assert data["tasks"]["overdue"] == 12 and data["issues"]["open"] == 2
    # 以前の画面が読む行には、追加した項目を混ぜない。
    assert len(data["attention"]) == 10
    assert set(data["attention"][0]) == {
        "kind",
        "code",
        "title",
        "state",
        "target_id",
        "document_id",
        "design_id",
    }


def test_attention_groups_count_twice_but_show_rows_once(
    client: TestClient,
    db: Session,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_task: Callable[..., Task],
) -> None:
    """重複する項目は件数に両方で数え、行は上の種類にだけ出す（AC-15・AC-16）。"""
    asker = create_test_user(email="asker-groups@example.com", name="質問者")
    answerer = create_test_user(email="answerer-groups@example.com", name="回答者")
    project = create_test_project(project_code="OVERLAP")
    assign_project_role(user=asker, project=project, role_key="viewer")
    today = home_today("Asia/Tokyo")
    task = create_test_task(project=project, task_code="TASK-1")
    task.status = "blocked"
    task.due_date = today - timedelta(days=2)
    due_today = create_test_task(project=project, task_code="TASK-2")
    due_today.due_date = today
    people = {"asker_id": asker.id, "answerer_id": answerer.id}
    for n, status in enumerate(
        ("awaiting_confirmation", "awaiting_answer", "resolved", "withdrawn"), 1
    ):
        add_qa(
            db,
            project,
            n,
            status=status,
            blocks_approval=True,
            due_date=today - timedelta(days=4) if n != 1 else None,
            **people,
        )
    db.commit()
    authorize_as(client, asker)

    data = client.get(f"/projects/{project.id}/overview").json()
    assert data["qa"] == {
        "total": 4,
        "unresolved": 2,
        "overdue": 1,
        "blocks_approval": 2,
    }
    groups = group_map(data)
    assert list(groups) == [
        "qa_blocks_approval",
        "task_blocked",
        "task_overdue",
        "qa_overdue",
    ]
    # 期限なしは最後。回答待ちは回答者、確認待ちは質問者が担当。
    assert [
        (item["code"], item["owner_name"], item["state"])
        for item in groups["qa_blocks_approval"]["items"]
    ] == [("QA-2", "回答者", "回答待ち"), ("QA-1", "質問者", "確認待ち")]
    for kind in ("task_overdue", "qa_overdue"):
        assert groups[kind]["total"] == 1 and groups[kind]["items"] == []
    assert data["tasks"]["overdue"] == 1

    listed = client.get(
        f"/projects/{project.id}/qa-items",
        params={
            "blocks_approval": "true",
            "status": ["awaiting_answer", "awaiting_confirmation"],
        },
    ).json()
    assert {row["qa_code"] for row in listed["items"]} == {"QA-1", "QA-2"}
    summary = client.get(
        f"/projects/{project.id}/qa-items/summary", params={"blocks_approval": "false"}
    ).json()
    assert summary["total"] == 0


def test_overview_hides_internal_qa_from_guest(
    client: TestClient,
    db: Session,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """ゲスト種別は顧客公開だけを数え、承認前の扱いを件数からも推測できない（AC-21）。"""
    guest = create_test_user(email="guest-groups@example.com")
    guest.user_type = UserType.GUEST
    project = create_test_project(project_code="GUEST")
    assign_project_role(user=guest, project=project, role_key="viewer")
    late = home_today("Asia/Tokyo") - timedelta(days=1)
    for n in range(1, 7):
        add_qa(
            db,
            project,
            n,
            title="顧客公開" if n > 4 else "社内限定",
            visibility="customer" if n > 4 else "internal",
            blocks_approval=n in (1, 5),
            due_date=late,
        )
    db.commit()
    authorize_as(client, guest)

    response = client.get(f"/projects/{project.id}/overview")
    data = response.json()
    assert data["qa"] == {
        "total": 2,
        "unresolved": 2,
        "overdue": 2,
        "blocks_approval": None,
    }
    groups = group_map(data)
    assert list(groups) == ["qa_overdue"]
    assert [item["code"] for item in groups["qa_overdue"]["items"]] == ["QA-5", "QA-6"]
    assert "社内限定" not in response.text
    # 条件に使っても、付いている件数が分からない。
    for value in ("true", "false"):
        listed = client.get(
            f"/projects/{project.id}/qa-items", params={"blocks_approval": value}
        ).json()
        assert listed["total"] == 2
        assert all(row["blocks_approval"] is False for row in listed["items"])


def test_overview_groups_follow_read_permissions(
    client: TestClient,
    db: Session,
    monkeypatch: MonkeyPatch,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    create_test_task: Callable[..., Task],
) -> None:
    """閲覧権限のない領域は、指標も種類も返さない（AC-22）。"""
    user = create_test_user(email="partial-groups@example.com")
    project = create_test_project(project_code="PARTIAL")
    assign_project_role(user=user, project=project, role_key="viewer")
    create_test_task(project=project, task_code="TASK-1").status = "blocked"
    create_test_requirement(document=create_test_requirement_document(project=project))
    add_qa(db, project, 1, blocks_approval=True)
    db.commit()
    authorize_as(client, user)
    for code, field, kind in (
        ("qa:read", "qa", "qa_blocks_approval"),
        ("task:read", "tasks", "task_blocked"),
        ("requirement:read", "requirements", "requirement_uncovered"),
    ):
        monkeypatch.setattr(
            overview_service, "_can", lambda _db, _user, _id, asked: asked != code
        )
        data = client.get(f"/projects/{project.id}/overview").json()
        assert data[field] is None
        assert set(group_map(data)) == {
            "qa_blocks_approval",
            "task_blocked",
            "requirement_uncovered",
        } - {kind}


def test_overview_today_uses_requested_timezone(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """期限の判定日は引数の地域の暦日で、不正な地域は受け付けない。"""
    user = create_test_user(email="zone-overview@example.com")
    project = create_test_project(project_code="ZONE")
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)
    url = f"/projects/{project.id}/overview"
    # この2地域は常に暦日が異なる（UTC+14とUTC-11）。
    days = {
        client.get(url, params={"timezone": zone}).json()["today"]
        for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago")
    }
    assert len(days) == 2
    assert client.get(url, params={"timezone": "invalid"}).status_code == 422
