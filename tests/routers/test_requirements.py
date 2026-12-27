"""要件定義APIのテスト。"""

import base64
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.project import Project, ProjectMember
from app.models.requirement import (
    Requirement,
    RequirementApproval,
    RequirementChangeLog,
    RequirementComment,
    RequirementDetail,
    RequirementDocument,
    RequirementLink,
    RequirementOpenIssue,
    RequirementRelation,
    RequirementReview,
    RequirementRevision,
    RequirementSection,
    RequirementTargetComment,
)
from app.models.task import RequirementTaskRelation, Task
from app.models.user import User
from tests.fakes.storage import FakeStorageService
from tests.helpers.auth import authorize_as


def test_read_requirement_document_returns_assignee_users(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
    monkeypatch,
) -> None:
    """要件定義書詳細が担当者の軽量ユーザー情報を返すことを確認する。"""
    from app.routers import requirements_shared

    monkeypatch.setattr(requirements_shared, "storage_service", FakeStorageService())
    viewer = create_test_user(email="viewer@example.com")
    author = create_test_user(email="author@example.com", name="Author")
    reviewer = create_test_user(email="reviewer@example.com", name="Reviewer")
    approver = create_test_user(email="approver@example.com", name="Approver")
    author.avatar_key = "users/author.png"
    reviewer.avatar_key = None
    approver.avatar_key = "users/approver.png"
    project = create_test_project(name="Project")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    document = create_test_requirement_document(project=project)
    document.author_id = author.id
    document.reviewer_id = reviewer.id
    document.approver_id = approver.id
    db.commit()
    authorize_as(client, viewer)

    response = client.get(
        f"/projects/{project.id}/requirement-documents/{document.id}",
    )

    assert response.status_code == 200
    assert response.json()["author"] == {
        "id": author.id,
        "email": "author@example.com",
        "name": "Author",
        "avatar_url": "https://example.com/users/author.png?signature=test",
        "user_type": "internal",
        "is_active": True,
    }
    assert response.json()["reviewer"] == {
        "id": reviewer.id,
        "email": "reviewer@example.com",
        "name": "Reviewer",
        "avatar_url": None,
        "user_type": "internal",
        "is_active": True,
    }
    assert response.json()["approver"] == {
        "id": approver.id,
        "email": "approver@example.com",
        "name": "Approver",
        "avatar_url": "https://example.com/users/approver.png?signature=test",
        "user_type": "internal",
        "is_active": True,
    }


def test_list_requirement_documents_returns_assignee_users(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
    monkeypatch,
) -> None:
    """要件定義書一覧が担当者の軽量ユーザー情報を返すことを確認する。"""
    from app.routers import requirements_shared

    monkeypatch.setattr(requirements_shared, "storage_service", FakeStorageService())
    viewer = create_test_user(email="viewer@example.com")
    author = create_test_user(email="author@example.com", name="Author")
    project = create_test_project(name="Project")
    assign_project_role(user=viewer, project=project, role_key="viewer")
    document = create_test_requirement_document(project=project)
    document.author_id = author.id
    db.commit()
    authorize_as(client, viewer)

    response = client.get(f"/projects/{project.id}/requirement-documents")

    assert response.status_code == 200
    assert response.json()["items"][0]["author"] == {
        "id": author.id,
        "email": "author@example.com",
        "name": "Author",
        "avatar_url": "https://example.com/default-avatar.png?signature=test",
        "user_type": "internal",
        "is_active": True,
    }
    assert response.json()["items"][0]["reviewer"] is None
    assert response.json()["items"][0]["approver"] is None


def test_create_requirement_document_allows_project_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """memberが要件定義書を作成できることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(project_code="REQ", name="Requirement Project")
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents",
        json={
            "title": "Requirements",
            "document_code": "RD-001",
            "purpose": "Manage requirements",
        },
    )

    assert response.status_code == 201
    assert response.json()["project_id"] == project.id
    assert response.json()["title"] == "Requirements"
    assert response.json()["document_code"] == "RD-001"
    assert response.json()["version"] == 1
    assert response.json()["created_by"] == user.id
    assert response.json()["updated_by"] == user.id


def test_create_requirement_document_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
) -> None:
    """viewerの要件定義書作成を拒否する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents",
        json={"title": "Requirements", "document_code": "RD-001"},
    )

    assert response.status_code == 403


def test_create_requirement_document_rejects_duplicate_document_code(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """重複document_codeでの要件定義書作成を409で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="member")
    create_test_requirement_document(project=project, document_code="RD-DUP")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents",
        json={"title": "Duplicate", "document_code": "RD-DUP"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Requirement document code already exists",
        "code": "DUPLICATE_RESOURCE",
    }


def test_create_requirement_document_rejects_deleted_duplicate_document_code(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """論理削除済み行と衝突するdocument_codeを409で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="member")
    deleted_document = create_test_requirement_document(
        project=project,
        document_code="RD-DELETED",
    )
    deleted_document.deleted_at = datetime.now(UTC)
    db.commit()
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents",
        json={"title": "Duplicate", "document_code": "RD-DELETED"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Requirement document code already exists",
        "code": "DUPLICATE_RESOURCE",
    }


def test_list_requirement_documents_allows_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """viewerが要件定義書一覧を取得できることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="viewer")
    create_test_requirement_document(project=project, title="A", document_code="RD-A")
    create_test_requirement_document(project=project, title="B", document_code="RD-B")
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}/requirement-documents?page_size=1")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["page_size"] == 1
    assert response.json()["items"][0]["document_code"] == "RD-A"


@pytest.mark.parametrize(
    "export_format,rich_html",
    [("markdown", False), ("html", False), ("pdf", False), ("html", True)],
)
def test_export_requirement_document_returns_formats_and_records_change_log(
    export_format: str,
    rich_html: bool,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """要件定義書をMarkdown出力でき、変更履歴が記録されることを確認する。"""

    monkeypatch.setenv(
        "REQUIREMENT_RICH_HTML_ENABLED", "true" if rich_html else "false"
    )
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(
        project=project,
        title="Syncnesto 要件定義書",
        document_code="RD-EXPORT",
    )
    first_section = create_test_requirement_section(
        document=document,
        title="業務要件",
        content="業務要件の本文",
        sort_order=10,
    )
    second_section = create_test_requirement_section(
        document=document,
        title="機能要件",
        content="機能要件の本文",
        sort_order=20,
    )
    db.add_all(
        [
            Requirement(
                document_id=document.id,
                section_id=first_section.id,
                requirement_code="REQ-020",
                requirement_type="business",
                title="業務フローを管理できる",
                description="業務フローを登録・参照できる。",
                rationale="登録内容の判断理由を残す。",
                acceptance_criteria="登録した内容を確認できる。",
            ),
            Requirement(
                document_id=document.id,
                section_id=first_section.id,
                requirement_code="REQ-010",
                requirement_type="business",
                title="先に確認する要件",
            ),
            Requirement(
                document_id=document.id,
                section_id=second_section.id,
                requirement_code="REQ-002",
                requirement_type="functional",
                title="ログインできる",
                description="登録済みユーザーがログインできる。",
            ),
            Requirement(
                document_id=document.id,
                requirement_code="REQ-999",
                requirement_type="functional",
                title="未分類要件",
            ),
            RequirementOpenIssue(
                document_id=document.id,
                issue_code="ISSUE-001",
                title="SSO範囲が未確定",
                status="open",
            ),
        ]
    )
    db.commit()
    create_test_requirement_target_comment(
        document=document,
        author=user,
        target_type="document",
        target_id=document.id,
        body="レビューコメント",
    )
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    paragraphs = []
    if export_format == "pdf":
        from app.services.requirement_export_rich_pdf import PdfBuilder

        original_paragraph = PdfBuilder.paragraph

        def recorded_paragraph(self, *args, **kwargs):
            paragraph = original_paragraph(self, *args, **kwargs)
            paragraphs.append(paragraph.getPlainText())
            return paragraph

        monkeypatch.setattr(PdfBuilder, "paragraph", recorded_paragraph)

    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": export_format, "include_comments": True},
    )

    assert response.status_code == 200
    assert response.json()["format"] == export_format
    content = response.json()["content"]
    if export_format == "html":
        content = unescape(re.sub(r"<[^>]+>", "", content))
    elif export_format == "pdf":
        pdf = base64.b64decode(content)
        assert pdf.startswith(b"%PDF-") and b"/ToUnicode" in pdf
        content = "\n".join(paragraphs)
    assert "Syncnesto 要件定義書" in content
    assert "REQ-020 業務フローを管理できる" in content
    assert content.index("REQ-010") < content.index("REQ-020")
    assert "登録内容の判断理由を残す。" in content
    assert "登録した内容を確認できる。" in content
    assert "REQ-002 ログインできる" in content
    assert "未分類要件" in content
    assert "REQ-999 未分類要件" in content
    assert "ISSUE-001 SSO範囲が未確定" in content
    assert "レビューコメント" in content
    assert content.index("業務要件") < content.index("機能要件")

    change_log = db.query(RequirementChangeLog).one()
    assert change_log.document_id == document.id
    assert change_log.target_type == "document"
    assert change_log.target_id == document.id
    assert change_log.action == "exported"
    assert change_log.changed_by == user.id
    assert change_log.new_value == {
        "format": export_format,
        "include_comments": True,
        "include_change_logs": False,
    }


def test_export_requirement_document_rejects_unsupported_format(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """未対応の要件定義書出力形式を400で拒否する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": "docx"},
    )

    assert response.status_code == 400
    assert response.json() == {
        "message": "Unsupported requirement export format",
        "code": "BAD_REQUEST",
    }


def test_export_requirement_document_returns_html(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """要件定義書をHTML出力できることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(
        project=project,
        title="HTML Export",
        document_code="RD-HTML",
    )
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": "html"},
    )

    assert response.status_code == 200
    assert response.json()["format"] == "html"
    assert "<!doctype html>" in response.json()["content"]
    assert "<h1>HTML Export</h1>" in response.json()["content"]
    assert "<li>文書コード: RD-HTML</li>" in response.json()["content"]


@pytest.mark.parametrize("rich_pdf", [False, True])
def test_export_requirement_document_returns_pdf_base64(
    rich_pdf: bool,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """要件定義書をPDF出力できることを確認する。"""

    monkeypatch.setenv("REQUIREMENT_RICH_PDF_ENABLED", "true" if rich_pdf else "false")
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project, title="PDF Export")
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": "pdf"},
    )

    assert response.status_code == 200
    assert response.json()["format"] == "pdf"
    pdf_bytes = base64.b64decode(response.json()["content"])
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_bytes


def test_rich_pdf_missing_character_returns_safe_error_without_export_history(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """既存400形式で対象を示し、欠字を含むPDFを成功記録しない。"""

    monkeypatch.setenv("REQUIREMENT_RICH_PDF_ENABLED", "true")
    user = create_test_user(email="pdf-viewer@example.com")
    project = create_test_project(name="PDF Project")
    document = create_test_requirement_document(project=project, title="秘密😀")
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)
    before = db.query(RequirementChangeLog).count()
    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": "pdf"},
    )
    assert response.status_code == 400
    assert set(response.json()) == {"message", "code"}
    assert response.json()["code"] == "REQUIREMENT_PDF_UNSUPPORTED_CONTENT"
    assert f"document:{document.id}" in response.json()["message"]
    assert "U+1F600" in response.json()["message"]
    assert "秘密" not in response.json()["message"]
    assert db.query(RequirementChangeLog).count() == before


def test_export_requirement_document_filters_sections(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """指定されたセクションだけを要件定義書出力に含めることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    first_section = RequirementSection(
        document_id=document.id,
        title="対象セクション",
        section_type="business",
        sort_order=10,
        status="draft",
    )
    second_section = RequirementSection(
        document_id=document.id,
        title="対象外セクション",
        section_type="system",
        sort_order=20,
        status="draft",
    )
    db.add_all([first_section, second_section])
    db.flush()
    db.add_all(
        [
            Requirement(
                document_id=document.id,
                section_id=first_section.id,
                requirement_code="REQ-IN",
                requirement_type="functional",
                title="出力対象",
            ),
            Requirement(
                document_id=document.id,
                section_id=second_section.id,
                requirement_code="REQ-OUT",
                requirement_type="functional",
                title="出力対象外",
            ),
        ]
    )
    db.commit()
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/exports",
        json={"format": "markdown", "section_ids": [first_section.id]},
    )

    assert response.status_code == 200
    assert "対象セクション" in response.json()["content"]
    assert "REQ-IN" in response.json()["content"]
    assert "対象外セクション" not in response.json()["content"]
    assert "REQ-OUT" not in response.json()["content"]


def test_update_requirement_document_rejects_stale_version(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """古いversionでの要件定義書更新を409で拒否し、最新情報を返す。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    assign_project_role(user=user, project=project, role_key="manager")
    document = create_test_requirement_document(project=project, title="Current")
    document.title = "Latest"
    document.version = 2
    db.commit()
    db.refresh(document)
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirement-documents/{document.id}",
        json={"title": "Stale", "version": 1},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "VERSION_CONFLICT"
    assert response.json()["current"]["id"] == document.id
    assert response.json()["current"]["title"] == "Latest"
    assert response.json()["current"]["version"] == 2


def test_create_requirement_section_allows_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """memberが要件定義セクションを作成できることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirement-documents/{document.id}/sections",
        json={
            "title": "業務要件",
            "section_type": "business",
            "content": "業務要件を記載する。",
            "sort_order": 10,
        },
    )

    assert response.status_code == 201
    assert response.json()["document_id"] == document.id
    assert response.json()["title"] == "業務要件"
    assert response.json()["section_type"] == "business"
    assert response.json()["content"] == "業務要件を記載する。"
    assert response.json()["sort_order"] == 10
    assert response.json()["version"] == 1
    assert response.json()["created_by"] == user.id


def test_list_requirement_sections_orders_by_sort_order(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
) -> None:
    """要件定義セクション一覧が表示順で返ることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    create_test_requirement_section(document=document, title="B", sort_order=20)
    create_test_requirement_section(document=document, title="A", sort_order=10)
    authorize_as(client, user)

    response = client.get(
        f"/projects/{project.id}/requirement-documents/{document.id}/sections"
    )

    assert response.status_code == 200
    assert [item["title"] for item in response.json()] == ["A", "B"]


def test_update_requirement_section_rejects_stale_version(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
    db: Session,
) -> None:
    """古いversionでのセクション更新を409で拒否し、最新情報を返す。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    section = create_test_requirement_section(document=document, title="Current")
    section.title = "Latest"
    section.version = 2
    db.commit()
    db.refresh(section)
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirement-sections/{section.id}",
        json={"title": "Stale", "version": 1},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "VERSION_CONFLICT"
    assert response.json()["current"]["id"] == section.id
    assert response.json()["current"]["title"] == "Latest"
    assert response.json()["current"]["version"] == 2


def test_update_requirement_section_sort_order(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
) -> None:
    """セクション表示順をまとめて更新できることを確認する。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    section_a = create_test_requirement_section(
        document=document,
        title="A",
        sort_order=10,
    )
    section_b = create_test_requirement_section(
        document=document,
        title="B",
        sort_order=20,
    )
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirement-documents/{document.id}"
        "/sections/sort-order",
        json={
            "items": [
                {
                    "section_id": section_a.id,
                    "sort_order": 20,
                    "version": section_a.version,
                },
                {
                    "section_id": section_b.id,
                    "sort_order": 10,
                    "version": section_b.version,
                },
            ],
        },
    )

    assert response.status_code == 200
    assert [item["title"] for item in response.json()] == ["B", "A"]
    assert [item["version"] for item in response.json()] == [2, 2]


def test_delete_requirement_section_soft_deletes(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
    db: Session,
) -> None:
    """要件定義セクション削除が論理削除で行われることを確認する。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    section = create_test_requirement_section(document=document)
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.delete(
        f"/projects/{project.id}/requirement-sections/{section.id}"
    )

    assert response.status_code == 204
    db.refresh(section)
    assert section.deleted_at is not None


def test_create_open_issue_allows_member_and_records_change_log(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """memberが未決事項を作成でき、変更履歴が記録されることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/open-issues",
        json={
            "document_id": document.id,
            "issue_code": "ISSUE-001",
            "title": "ログイン要件の範囲が未確定",
            "description": "SSOを含めるか確認する。",
            "impact_scope": "認証機能",
            "assignee_id": user.id,
            "due_date": "2026-06-30",
        },
    )

    assert response.status_code == 201
    assert response.json()["document_id"] == document.id
    assert response.json()["issue_code"] == "ISSUE-001"
    assert response.json()["status"] == "open"
    assert response.json()["created_by"] == user.id

    change_log = db.query(RequirementChangeLog).one()
    assert change_log.document_id == document.id
    assert change_log.target_type == "open_issue"
    assert change_log.action == "created"
    assert change_log.changed_by == user.id
    assert change_log.new_value is not None
    assert change_log.new_value["issue_code"] == "ISSUE-001"


def test_create_open_issue_rejects_duplicate_issue_code(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_open_issue: Callable[..., RequirementOpenIssue],
) -> None:
    """重複issue_codeでの未決事項作成を409で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    create_test_requirement_open_issue(document=document, issue_code="ISSUE-DUP")
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/open-issues",
        json={
            "document_id": document.id,
            "issue_code": "ISSUE-DUP",
            "title": "Duplicate",
        },
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Requirement open issue code already exists",
        "code": "DUPLICATE_RESOURCE",
    }


def test_create_open_issue_auto_numbers_issue_code_per_document(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """issue_code省略時に要件定義書単位で自動採番されることを確認する。"""
    user = create_test_user(email="issue-auto@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    first_response = client.post(
        f"/projects/{project.id}/open-issues",
        json={
            "document_id": document.id,
            "title": "First issue",
        },
    )
    second_response = client.post(
        f"/projects/{project.id}/open-issues",
        json={
            "document_id": document.id,
            "title": "Second issue",
        },
    )
    other_response = client.post(
        f"/projects/{project.id}/open-issues",
        json={
            "document_id": other_document.id,
            "title": "Other document issue",
        },
    )

    assert first_response.status_code == 201
    assert second_response.status_code == 201
    assert other_response.status_code == 201
    assert first_response.json()["issue_code"] == "ISSUE-001"
    assert second_response.json()["issue_code"] == "ISSUE-002"
    assert other_response.json()["issue_code"] == "ISSUE-001"


def test_list_open_issues_filters_by_document_status_assignee_and_dates(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """未決事項一覧が複数条件で絞り込みできることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    assignee = create_test_user(email="assignee@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    related_requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-RELATED",
        requirement_type="functional",
        title="Related",
    )
    other_related_requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-OTHER-RELATED",
        requirement_type="functional",
        title="Other Related",
    )
    db.add_all([related_requirement, other_related_requirement])
    db.flush()
    db.add_all(
        [
            RequirementOpenIssue(
                document_id=document.id,
                issue_code="ISSUE-A",
                title="A",
                status="open",
                assignee_id=assignee.id,
                due_date=datetime(2026, 6, 20, tzinfo=UTC).date(),
                related_requirement_id=related_requirement.id,
            ),
            RequirementOpenIssue(
                document_id=document.id,
                issue_code="ISSUE-B",
                title="B",
                status="closed",
                assignee_id=assignee.id,
                due_date=datetime(2026, 6, 25, tzinfo=UTC).date(),
                related_requirement_id=related_requirement.id,
            ),
            RequirementOpenIssue(
                document_id=other_document.id,
                issue_code="ISSUE-C",
                title="C",
                status="open",
                assignee_id=assignee.id,
                due_date=datetime(2026, 6, 20, tzinfo=UTC).date(),
                related_requirement_id=related_requirement.id,
            ),
            RequirementOpenIssue(
                document_id=document.id,
                issue_code="ISSUE-D",
                title="D",
                status="open",
                assignee_id=assignee.id,
                due_date=datetime(2026, 7, 1, tzinfo=UTC).date(),
                related_requirement_id=other_related_requirement.id,
            ),
        ]
    )
    db.commit()
    authorize_as(client, user)

    response = client.get(
        f"/projects/{project.id}/open-issues"
        f"?document_id={document.id}&status=open&assignee_id={assignee.id}"
        "&due_date_from=2026-06-01&due_date_to=2026-06-30"
        f"&related_requirement_id={related_requirement.id}"
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["issue_code"] == "ISSUE-A"


def test_update_open_issue_rejects_stale_version(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_open_issue: Callable[..., RequirementOpenIssue],
    db: Session,
) -> None:
    """古いversionでの未決事項更新を409で拒否し、最新情報を返す。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    issue = create_test_requirement_open_issue(document=document, title="Current")
    issue.title = "Latest"
    issue.version = 2
    db.commit()
    db.refresh(issue)
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/open-issues/{issue.id}",
        json={"title": "Stale", "version": 1},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "VERSION_CONFLICT"
    assert response.json()["current"]["id"] == issue.id
    assert response.json()["current"]["title"] == "Latest"
    assert response.json()["current"]["version"] == 2


def test_promote_open_issue_to_requirement(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
    create_test_requirement_open_issue: Callable[..., RequirementOpenIssue],
    db: Session,
) -> None:
    """未決事項を要件へ昇格できることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    section = create_test_requirement_section(document=document)
    issue = create_test_requirement_open_issue(
        document=document,
        issue_code="ISSUE-001",
        title="SSO対応範囲",
    )
    issue.description = "SSOを初期リリースに含めるか未決。"
    issue.assignee_id = user.id
    db.commit()
    db.refresh(issue)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/open-issues/{issue.id}/promote-to-requirement",
        json={
            "version": issue.version,
            "requirement_type": "functional",
            "section_id": section.id,
            "priority": "must",
            "resolution": "初期リリースに含める。",
            "reason": "方針決定",
        },
    )

    assert response.status_code == 201
    assert response.json()["document_id"] == document.id
    assert response.json()["section_id"] == section.id
    assert response.json()["requirement_code"] == "REQ-001"
    assert response.json()["title"] == "SSO対応範囲"
    assert response.json()["owner_id"] == user.id

    db.refresh(issue)
    assert issue.status == "resolved"
    assert issue.related_requirement_id == response.json()["id"]
    assert issue.resolution == "初期リリースに含める。"

    promoted_log = (
        db.query(RequirementChangeLog)
        .filter(RequirementChangeLog.action == "promoted_to_requirement")
        .one()
    )
    assert promoted_log.target_type == "open_issue"
    assert promoted_log.target_id == issue.id
    assert promoted_log.new_value is not None
    assert promoted_log.new_value["requirement_code"] == "REQ-001"


def test_list_requirement_change_logs_allows_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """viewerが要件定義変更履歴を取得できることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_project = create_test_project(name="Other")
    other_document = create_test_requirement_document(project=other_project)
    assign_project_role(user=user, project=project, role_key="viewer")
    db.add_all(
        [
            RequirementChangeLog(
                document_id=document.id,
                target_type="open_issue",
                target_id=1,
                action="created",
                changed_by=user.id,
            ),
            RequirementChangeLog(
                document_id=other_document.id,
                target_type="open_issue",
                target_id=2,
                action="created",
                changed_by=user.id,
            ),
        ]
    )
    db.commit()
    authorize_as(client, user)

    response = client.get(f"/projects/{project.id}/change-logs?target_type=open_issue")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["document_id"] == document.id
    assert response.json()["items"][0]["target_type"] == "requirement_open_issue"
    assert response.json()["items"][0]["changed_by_user"]["email"] == (
        "viewer@example.com"
    )


def test_list_requirement_change_logs_filters_by_actor_and_changed_at(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """変更履歴一覧がchanged_by/changed_at範囲で絞り込みできることを確認する。"""
    viewer = create_test_user(email="viewer@example.com")
    actor = create_test_user(email="actor@example.com")
    other_actor = create_test_user(email="other-actor@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=viewer, project=project, role_key="viewer")
    base_time = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    db.add_all(
        [
            RequirementChangeLog(
                document_id=document.id,
                target_type="requirement_item",
                target_id=1,
                action="updated",
                changed_by=actor.id,
                changed_at=base_time,
            ),
            RequirementChangeLog(
                document_id=document.id,
                target_type="requirement_item",
                target_id=2,
                action="updated",
                changed_by=actor.id,
                changed_at=base_time - timedelta(days=2),
            ),
            RequirementChangeLog(
                document_id=document.id,
                target_type="requirement_item",
                target_id=3,
                action="updated",
                changed_by=other_actor.id,
                changed_at=base_time,
            ),
        ]
    )
    db.commit()
    authorize_as(client, viewer)

    response = client.get(
        f"/projects/{project.id}/change-logs"
        f"?changed_by={actor.id}"
        "&changed_at_from=2026-05-31T00:00:00Z"
        "&changed_at_to=2026-06-02T00:00:00Z"
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["target_id"] == 1
    assert response.json()["items"][0]["target_type"] == "requirement"


def test_requirement_change_logs_normalize_action_and_values(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件定義変更履歴APIが安定コードと表示補助値を返すことを確認する。"""
    viewer = create_test_user(email="requirement-log-viewer@example.com")
    actor = create_test_user(email="requirement-log-actor@example.com")
    assignee = create_test_user(
        email="requirement-log-assignee@example.com",
        name="Assignee User",
    )
    project = create_test_project(name="Requirement Log Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=viewer, project=project, role_key="viewer")
    db.add_all(
        [
            RequirementChangeLog(
                document_id=document.id,
                target_type="requirement_item",
                target_id=1,
                action="updated",
                field_name="priority",
                old_value={"priority": "should"},
                new_value={"priority": "must"},
                changed_by=actor.id,
            ),
            RequirementChangeLog(
                document_id=document.id,
                target_type="comment",
                target_id=2,
                action="comment.resolved",
                field_name="assignee_id",
                old_value={"assignee_id": None},
                new_value={"assignee_id": assignee.id},
                changed_by=actor.id,
            ),
        ]
    )
    db.commit()
    authorize_as(client, viewer)

    response = client.get(f"/projects/{project.id}/change-logs")

    assert response.status_code == 200
    items = response.json()["items"]
    priority_log = next(item for item in items if item["field_name"] == "priority")
    assert priority_log["target_type"] == "requirement"
    assert priority_log["old_value"] == {"code": "should", "label": "Should"}
    assert priority_log["new_value"] == {"code": "must", "label": "Must"}
    comment_log = next(
        item for item in items if item["target_type"] == "requirement_comment"
    )
    assert comment_log["action"] == "comment_resolved"
    assert comment_log["new_value"] == {
        "id": assignee.id,
        "label": "Assignee User",
    }
    assert comment_log["changed_by_user"]["email"] == (
        "requirement-log-actor@example.com"
    )
    filtered_response = client.get(
        f"/projects/{project.id}/change-logs"
        "?target_type=requirement_comment&action=comment_resolved"
    )
    assert filtered_response.status_code == 200
    assert filtered_response.json()["total"] == 1
    assert filtered_response.json()["items"][0]["target_type"] == (
        "requirement_comment"
    )
    assert filtered_response.json()["items"][0]["action"] == "comment_resolved"


def test_requirement_document_update_change_log_uses_updated_fields_snapshot(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件定義書更新履歴が差分スナップショット形式で1件だけ作られる。"""
    user = create_test_user(email="document-log-manager@example.com")
    project = create_test_project(name="Document Log Project")
    document = create_test_requirement_document(
        project=project,
        title="Before",
    )
    document.purpose = "旧目的"
    db.commit()
    db.refresh(document)
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirement-documents/{document.id}",
        json={
            "version": document.version,
            "title": "After",
            "purpose": "新目的",
        },
    )
    assert response.status_code == 200

    logs_response = client.get(f"/projects/{project.id}/change-logs")

    assert logs_response.status_code == 200
    body = logs_response.json()
    assert body["total"] == 1
    log = body["items"][0]
    assert log["target_type"] == "requirement_document"
    assert log["action"] == "updated"
    assert log["field_name"] is None
    assert log["old_value"] == {
        "snapshot": {
            "purpose": "旧目的",
            "title": "Before",
        }
    }
    assert log["new_value"] == {
        "updated_fields": ["purpose", "title"],
        "snapshot": {
            "purpose": "新目的",
            "title": "After",
        },
    }


def test_requirement_section_update_change_log_uses_updated_fields_snapshot(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
) -> None:
    """セクション更新履歴が差分スナップショット形式で1件だけ作られる。"""
    user = create_test_user(email="section-log-manager@example.com")
    project = create_test_project(name="Section Log Project")
    document = create_test_requirement_document(project=project)
    section = create_test_requirement_section(
        document=document,
        title="Before",
        status="draft",
    )
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirement-sections/{section.id}",
        json={
            "version": section.version,
            "title": "After",
            "status": "review",
        },
    )
    assert response.status_code == 200

    logs_response = client.get(f"/projects/{project.id}/change-logs")

    assert logs_response.status_code == 200
    body = logs_response.json()
    assert body["total"] == 1
    log = body["items"][0]
    assert log["target_type"] == "requirement_section"
    assert log["action"] == "updated"
    assert log["field_name"] is None
    assert log["old_value"] == {
        "snapshot": {
            "status": "draft",
            "title": "Before",
        }
    }
    assert log["new_value"] == {
        "updated_fields": ["status", "title"],
        "snapshot": {
            "status": "review",
            "title": "After",
        },
    }


def test_requirement_update_change_log_uses_updated_fields_snapshot(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件更新履歴が差分スナップショット形式で1件だけ作られる。"""
    user = create_test_user(email="requirement-log-manager@example.com")
    project = create_test_project(name="Requirement Log Project")
    document = create_test_requirement_document(project=project)
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-LOG",
        requirement_type="functional",
        title="Before",
        priority="should",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirements/{requirement.id}",
        json={
            "version": requirement.version,
            "title": "After",
            "priority": "must",
            "reason": "優先度見直し",
        },
    )
    assert response.status_code == 200

    logs_response = client.get(f"/projects/{project.id}/change-logs")

    assert logs_response.status_code == 200
    body = logs_response.json()
    assert body["total"] == 1
    log = body["items"][0]
    assert log["target_type"] == "requirement"
    assert log["action"] == "updated"
    assert log["field_name"] is None
    assert log["old_value"] == {
        "snapshot": {
            "priority": "should",
            "title": "Before",
        }
    }
    assert log["new_value"] == {
        "updated_fields": ["priority", "title"],
        "snapshot": {
            "priority": "must",
            "title": "After",
        },
    }
    assert log["reason"] == "優先度見直し"


def test_open_issue_update_change_log_uses_updated_fields_snapshot(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_open_issue: Callable[..., RequirementOpenIssue],
) -> None:
    """未決事項更新履歴が差分スナップショット形式で1件だけ作られる。"""
    user = create_test_user(email="issue-log-manager@example.com")
    project = create_test_project(name="Issue Log Project")
    document = create_test_requirement_document(project=project)
    issue = create_test_requirement_open_issue(
        document=document,
        title="Before",
        status="open",
    )
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/open-issues/{issue.id}",
        json={
            "version": issue.version,
            "title": "After",
            "status": "resolved",
            "reason": "解決済み",
        },
    )
    assert response.status_code == 200

    logs_response = client.get(f"/projects/{project.id}/change-logs")

    assert logs_response.status_code == 200
    body = logs_response.json()
    assert body["total"] == 1
    log = body["items"][0]
    assert log["target_type"] == "requirement_open_issue"
    assert log["action"] == "updated"
    assert log["field_name"] is None
    assert log["old_value"] == {
        "snapshot": {
            "status": "open",
            "title": "Before",
        }
    }
    assert log["new_value"] == {
        "updated_fields": ["status", "title"],
        "snapshot": {
            "status": "resolved",
            "title": "After",
        },
    }
    assert log["reason"] == "解決済み"


def test_request_and_approve_requirement_approval_records_change_logs(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """承認申請と承認ができ、変更履歴が記録されることを確認する。"""
    monkeypatch.setattr(settings, "legacy_requirement_approval_creation_enabled", True)
    requester = create_test_user(email="requester@example.com")
    approver = create_test_user(email="approver@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=requester, project=project, role_key="manager")
    assign_project_role(user=approver, project=project, role_key="manager")
    authorize_as(client, requester)

    request_response = client.post(
        f"/projects/{project.id}/approvals/request",
        json={
            "target_type": "document",
            "target_id": document.id,
            "approver_id": approver.id,
            "comment": "承認をお願いします。",
        },
    )

    assert request_response.status_code == 201
    approval_id = request_response.json()["id"]
    assert request_response.json()["document_id"] == document.id
    assert request_response.json()["status"] == "requested"
    assert request_response.json()["requested_by"] == requester.id
    assert request_response.json()["approver_id"] == approver.id
    monkeypatch.setattr(settings, "legacy_requirement_approval_creation_enabled", False)
    blocked = client.post(
        f"/projects/{project.id}/approvals/request",
        json={
            "target_type": "document",
            "target_id": document.id,
            "approver_id": approver.id,
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "LEGACY_REQUIREMENT_APPROVAL_CREATION_DISABLED"

    authorize_as(client, approver)
    approve_response = client.post(
        f"/projects/{project.id}/approvals/{approval_id}/approve",
        json={"comment": "承認します。"},
    )

    assert approve_response.status_code == 200
    assert approve_response.json()["status"] == "approved"
    assert approve_response.json()["approved_at"] is not None
    assert approve_response.json()["comment"] == "承認します。"

    actions = [
        row[0]
        for row in db.query(RequirementChangeLog.action)
        .order_by(RequirementChangeLog.id)
        .all()
    ]
    assert actions == ["approval.requested", "approval.approved"]


def test_list_requirement_approvals_filters_and_rejects_decided_retry(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """承認一覧の絞り込みと判断済み承認の再判断拒否を確認する。"""
    user = create_test_user(email="manager@example.com")
    approver = create_test_user(email="approver@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="manager")
    db.add_all(
        [
            RequirementApproval(
                document_id=document.id,
                target_type="document",
                target_id=document.id,
                status="rejected",
                approver_id=approver.id,
                requested_by=user.id,
            ),
            RequirementApproval(
                document_id=other_document.id,
                target_type="document",
                target_id=other_document.id,
                status="requested",
                approver_id=approver.id,
                requested_by=user.id,
            ),
        ]
    )
    db.commit()
    rejected_approval = (
        db.query(RequirementApproval)
        .filter(RequirementApproval.document_id == document.id)
        .one()
    )
    authorize_as(client, user)

    list_response = client.get(
        f"/projects/{project.id}/approvals"
        f"?target_type=document&target_id={document.id}&status=rejected"
        f"&approver_id={approver.id}"
    )
    retry_response = client.post(
        f"/projects/{project.id}/approvals/{rejected_approval.id}/approve",
        json={"comment": "再承認"},
    )

    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert list_response.json()["items"][0]["id"] == rejected_approval.id
    assert retry_response.status_code == 400
    assert retry_response.json() == {
        "message": "Requirement approval already decided",
        "code": "BAD_REQUEST",
    }


def test_create_target_comment_for_section_records_change_log(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
    db: Session,
) -> None:
    """セクションへコメントでき、変更履歴が記録されることを確認する。"""
    user = create_test_user(email="member@example.com", name="Comment Member")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    section = create_test_requirement_section(document=document)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "section",
            "target_id": section.id,
            "target_anchor": {"field": "content", "label": "section-content:p1"},
            "body": "この章の説明を補足してください。",
        },
    )

    assert response.status_code == 201
    assert response.json()["document_id"] == document.id
    assert response.json()["target_type"] == "section"
    assert response.json()["target_id"] == section.id
    assert response.json()["target_anchor"] == {
        "field": "content",
        "label": "section-content:p1",
    }
    assert response.json()["body"] == "この章の説明を補足してください。"
    assert response.json()["author_id"] == user.id
    assert response.json()["author"] == {
        "id": user.id,
        "name": "Comment Member",
        "email": "member@example.com",
        "avatar_url": None,
    }
    assert response.json()["is_resolved"] is False
    assert response.json()["version"] == 1

    change_log = (
        db.query(RequirementChangeLog)
        .filter(RequirementChangeLog.action == "comment.created")
        .one()
    )
    assert change_log.document_id == document.id
    assert change_log.target_type == "comment"
    assert change_log.target_id == response.json()["id"]
    assert change_log.new_value is not None
    assert change_log.new_value["target_anchor"] == {
        "field": "content",
        "label": "section-content:p1",
    }
    assert change_log.new_value["body"] == "この章の説明を補足してください。"


def test_create_target_comment_accepts_requirement_detail_anchor(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    db: Session,
) -> None:
    """対象要件に属する実現内容アンカーへコメントできることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document)
    detail = RequirementDetail(
        requirement_id=requirement.id,
        detail_type="screen_operation",
        detail_json={"screen_name": "ログイン画面"},
    )
    db.add(detail)
    db.commit()
    db.refresh(detail)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "requirement_item",
            "target_id": requirement.id,
            "target_anchor": {
                "kind": "requirement_detail",
                "detail_id": detail.id,
                "label": "画面・操作: ログイン画面",
            },
            "body": "この画面に説明を追加してください。",
        },
    )

    assert response.status_code == 201
    assert response.json()["target_anchor"]["detail_id"] == detail.id


def test_create_target_comment_rejects_requirement_link_anchor_from_other_requirement(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    db: Session,
) -> None:
    """別要件の関連成果物アンカーを404で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document)
    other_requirement = create_test_requirement(document=document)
    link = RequirementLink(
        requirement_id=other_requirement.id,
        linked_type="api",
        linked_id="POST /auth/login",
        status="completed",
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "requirement_item",
            "target_id": requirement.id,
            "target_anchor": {
                "kind": "requirement_link",
                "link_id": link.id,
                "label": "関連成果物: POST /auth/login",
            },
            "body": "確認してください。",
        },
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Requirement comment target not found",
        "code": "NOT_FOUND",
    }


def test_create_target_comment_rejects_unlinked_requirement_task_anchor(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    create_test_task: Callable[..., Task],
) -> None:
    """対象要件に紐づかないタスクアンカーを404で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document)
    task = create_test_task(project=project, task_code="TASK-001")
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "requirement_item",
            "target_id": requirement.id,
            "target_anchor": {
                "kind": "requirement_task",
                "task_id": task.id,
                "label": "関連タスク: TASK-001",
            },
            "body": "確認してください。",
        },
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Requirement comment target not found",
        "code": "NOT_FOUND",
    }


def test_create_target_comment_accepts_requirement_task_anchor(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    create_test_task: Callable[..., Task],
    db: Session,
) -> None:
    """対象要件に紐づくタスクアンカーへコメントできることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    requirement = create_test_requirement(document=document)
    task = create_test_task(project=project, task_code="TASK-001")
    relation = RequirementTaskRelation(
        requirement_id=requirement.id,
        task_id=task.id,
        relation_type="implements",
        created_by=user.id,
    )
    db.add(relation)
    db.commit()
    db.refresh(relation)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "requirement_item",
            "target_id": requirement.id,
            "target_anchor": {
                "kind": "requirement_task",
                "relation_id": relation.id,
                "task_id": task.id,
                "label": "関連タスク: TASK-001",
            },
            "body": "このタスクで確認してください。",
        },
    )

    assert response.status_code == 201
    assert response.json()["target_anchor"]["relation_id"] == relation.id
    assert response.json()["target_anchor"]["task_id"] == task.id


def test_create_target_comment_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """viewerの汎用コメント作成を拒否する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "document",
            "target_id": document.id,
            "body": "コメント",
        },
    )

    assert response.status_code == 403


def test_create_target_comment_rejects_target_from_other_project(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """別プロジェクトの対象へのコメント作成を404で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(project_code="A", name="Project A")
    other_project = create_test_project(project_code="B", name="Project B")
    other_document = create_test_requirement_document(project=other_project)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/comments",
        json={
            "target_type": "document",
            "target_id": other_document.id,
            "body": "コメント",
        },
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Requirement comment target not found",
        "code": "NOT_FOUND",
    }


def test_list_target_comments_allows_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
) -> None:
    """viewerが対象コメント一覧を取得できることを確認する。"""
    viewer = create_test_user(email="viewer@example.com")
    author = create_test_user(email="author@example.com", name="Requirement Author")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=viewer, project=project, role_key="viewer")
    create_test_requirement_target_comment(
        document=document,
        author=author,
        target_type="document",
        target_id=document.id,
        body="First",
    )
    create_test_requirement_target_comment(
        document=document,
        author=author,
        target_type="document",
        target_id=document.id,
        body="Second",
    )
    authorize_as(client, viewer)

    response = client.get(
        f"/projects/{project.id}/comments?target_type=document&target_id={document.id}"
    )

    assert response.status_code == 200
    assert [item["body"] for item in response.json()] == ["First", "Second"]
    assert [item["author"]["name"] for item in response.json()] == [
        "Requirement Author",
        "Requirement Author",
    ]


def test_update_target_comment_rejects_stale_version(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """古いversionでのコメント更新を409で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=user,
        target_type="document",
        target_id=document.id,
        body="Current",
    )
    comment.body = "Latest"
    comment.version = 2
    db.commit()
    db.refresh(comment)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/comments/{comment.id}",
        json={"body": "Stale", "version": 1},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "VERSION_CONFLICT"
    assert response.json()["current"]["id"] == comment.id
    assert response.json()["current"]["body"] == "Latest"
    assert response.json()["current"]["version"] == 2


def test_update_target_comment_rejects_non_author(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """投稿者以外のmemberによるコメント更新を403で拒否する。"""
    author = create_test_user(email="author@example.com")
    other_user = create_test_user(email="other@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=author,
        target_type="document",
        target_id=document.id,
        body="Original",
    )
    assign_project_role(user=author, project=project, role_key="member")
    assign_project_role(user=other_user, project=project, role_key="member")
    authorize_as(client, other_user)

    response = client.patch(
        f"/projects/{project.id}/comments/{comment.id}",
        json={"body": "Updated by other", "version": comment.version},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"
    db.refresh(comment)
    assert comment.body == "Original"


def test_update_target_comment_rejects_operator_without_project_membership(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
) -> None:
    """運営者権限だけではコメントを更新できない。"""
    author = create_test_user(
        email="author@example.com",
        name="Comment Author",
    )
    system_admin = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=author,
        target_type="document",
        target_id=document.id,
        body="Original",
    )
    authorize_as(client, system_admin)

    response = client.patch(
        f"/projects/{project.id}/comments/{comment.id}",
        json={"body": "Moderated", "version": comment.version},
    )

    assert response.status_code == 403


def test_resolve_and_reopen_target_comment(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """コメントの解決と再オープンができることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=user,
        target_type="document",
        target_id=document.id,
    )
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    resolve_response = client.post(
        f"/projects/{project.id}/comments/{comment.id}/resolve",
        json={"version": comment.version, "reason": "対応済み"},
    )
    reopen_response = client.post(
        f"/projects/{project.id}/comments/{comment.id}/reopen",
        json={"version": resolve_response.json()["version"], "reason": "再確認"},
    )

    assert resolve_response.status_code == 200
    assert resolve_response.json()["is_resolved"] is True
    assert reopen_response.status_code == 200
    assert reopen_response.json()["is_resolved"] is False
    assert reopen_response.json()["version"] == 3

    actions = [
        row[0]
        for row in db.query(RequirementChangeLog.action)
        .order_by(RequirementChangeLog.id)
        .all()
    ]
    assert actions == ["comment.resolved", "comment.reopened"]


def test_delete_target_comment_soft_deletes(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """コメント削除が論理削除で行われることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=user,
        target_type="document",
        target_id=document.id,
    )
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.delete(f"/projects/{project.id}/comments/{comment.id}")

    assert response.status_code == 204
    db.refresh(comment)
    assert comment.deleted_at is not None

    change_log = (
        db.query(RequirementChangeLog)
        .filter(RequirementChangeLog.action == "comment.deleted")
        .one()
    )
    assert change_log.target_id == comment.id


def test_delete_target_comment_rejects_non_author(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """投稿者以外のmemberによるコメント削除を403で拒否する。"""
    author = create_test_user(email="author@example.com")
    other_user = create_test_user(email="other@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=author,
        target_type="document",
        target_id=document.id,
    )
    assign_project_role(user=author, project=project, role_key="member")
    assign_project_role(user=other_user, project=project, role_key="member")
    authorize_as(client, other_user)

    response = client.delete(f"/projects/{project.id}/comments/{comment.id}")

    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"
    db.refresh(comment)
    assert comment.deleted_at is None


def test_delete_target_comment_rejects_operator_without_project_membership(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_target_comment: Callable[..., RequirementTargetComment],
    db: Session,
) -> None:
    """運営者権限だけではコメントを削除できない。"""
    author = create_test_user(email="author@example.com")
    system_admin = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    comment = create_test_requirement_target_comment(
        document=document,
        author=author,
        target_type="document",
        target_id=document.id,
    )
    authorize_as(client, system_admin)

    response = client.delete(f"/projects/{project.id}/comments/{comment.id}")

    assert response.status_code == 403
    db.refresh(comment)
    assert comment.deleted_at is None


def test_create_requirement_allows_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
) -> None:
    """memberが要件を作成できることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    section = create_test_requirement_section(document=document)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "section_id": section.id,
            "requirement_code": "REQ-001",
            "requirement_type": "functional",
            "title": "Login",
            "description": "User can login.",
        },
    )

    assert response.status_code == 201
    assert response.json()["document_id"] == document.id
    assert response.json()["section_id"] == section.id
    assert response.json()["requirement_code"] == "REQ-001"
    assert response.json()["requirement_type"] == "functional"
    assert response.json()["title"] == "Login"
    assert response.json()["version"] == 1
    assert response.json()["created_by"] == user.id


def test_requirement_returns_owner_summary_and_keeps_owner_id_input(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    monkeypatch,
) -> None:
    """担当者の要約が各レスポンスに入り、解除時はnullになる。"""
    from app.routers import requirements_shared

    monkeypatch.setattr(requirements_shared, "storage_service", FakeStorageService())
    user = create_test_user(email="owner@example.com", name="担当 太郎")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="manager")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "requirement_type": "functional",
            "title": "担当者表示",
            "owner_id": user.id,
        },
    )
    assert response.status_code == 201
    expected_owner = {
        "id": user.id,
        "name": "担当 太郎",
        "email": "owner@example.com",
        "avatar_url": "https://example.com/default-avatar.png?signature=test",
        "user_type": "internal",
        "is_active": True,
    }
    assert response.json()["owner"] == expected_owner
    requirement_id = response.json()["id"]
    path = f"/projects/{project.id}/requirements/{requirement_id}"
    assert client.get(path).json()["owner"] == expected_owner
    assert (
        client.get(f"{path}/summary").json()["requirement"]["owner"] == expected_owner
    )
    listed = client.get(f"/projects/{project.id}/requirements").json()["items"]
    assert listed[0]["owner"] == expected_owner

    updated = client.patch(path, json={"version": 1, "title": "更新後"})
    assert updated.status_code == 200
    assert updated.json()["owner"] == expected_owner
    cleared = client.patch(path, json={"version": 2, "owner_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["owner_id"] is None
    assert cleared.json()["owner"] is None


def test_requirement_list_batches_owners_and_handles_deleted_users(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement: Callable[..., Requirement],
    db: Session,
    monkeypatch,
) -> None:
    """同一担当者を一括取得し、未設定・削除済み担当者は要約に含めない。"""
    from app.routers import requirements_shared

    monkeypatch.setattr(requirements_shared, "storage_service", FakeStorageService())
    viewer = create_test_user(email="viewer@example.com")
    owner = create_test_user(email="owner@example.com", name="担当者")
    deleted = create_test_user(email="deleted@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=viewer, project=project, role_key="viewer")
    for code, owner_id in [
        ("REQ-A", owner.id),
        ("REQ-B", owner.id),
        ("REQ-C", deleted.id),
        ("REQ-D", None),
    ]:
        requirement = create_test_requirement(document=document, requirement_code=code)
        requirement.owner_id = owner_id
    deleted.deleted_at = datetime.now(UTC)
    db.commit()
    authorize_as(client, viewer)

    calls: list[list[int]] = []
    original = requirements_shared.user_service.list_users_by_ids

    def collect_users(session: Session, user_ids: list[int]) -> list[User]:
        calls.append(user_ids)
        return original(session, user_ids)

    monkeypatch.setattr(
        requirements_shared.user_service, "list_users_by_ids", collect_users
    )
    response = client.get(f"/projects/{project.id}/requirements")
    assert response.status_code == 200
    assert len(calls) == 1
    assert set(calls[0]) == {owner.id, deleted.id}
    items = {item["requirement_code"]: item for item in response.json()["items"]}
    assert items["REQ-A"]["owner"]["name"] == "担当者"
    assert items["REQ-B"]["owner"]["id"] == owner.id
    assert items["REQ-C"]["owner"] is None
    assert items["REQ-D"]["owner"] is None
    assert items["REQ-C"]["owner_id"] == deleted.id


def test_create_requirement_rejects_document_from_other_project(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """別プロジェクトのdocument_idを使った要件作成を拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(project_code="A", name="Project A")
    other_project = create_test_project(project_code="B", name="Project B")
    document = create_test_requirement_document(project=other_project)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "requirement_code": "REQ-001",
            "requirement_type": "functional",
            "title": "Login",
        },
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Requirement document not found",
        "code": "NOT_FOUND",
    }


def test_create_requirement_rejects_section_from_other_document(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_section: Callable[..., RequirementSection],
) -> None:
    """別要件定義書のsection_idを使った要件作成を拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_document = create_test_requirement_document(project=project)
    other_section = create_test_requirement_section(document=other_document)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "section_id": other_section.id,
            "requirement_code": "REQ-001",
            "requirement_type": "functional",
            "title": "Login",
        },
    )

    assert response.status_code == 404
    assert response.json() == {
        "message": "Requirement section not found",
        "code": "NOT_FOUND",
    }


def test_create_requirement_rejects_duplicate_requirement_code(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """重複requirement_codeでの要件作成を409で拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    db.add(
        Requirement(
            document_id=document.id,
            requirement_code="REQ-DUP",
            requirement_type="functional",
            title="Existing",
        )
    )
    db.commit()
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "requirement_code": "REQ-DUP",
            "requirement_type": "functional",
            "title": "Duplicate",
        },
    )

    assert response.status_code == 409
    assert response.json() == {
        "message": "Requirement code already exists",
        "code": "DUPLICATE_RESOURCE",
    }


def test_create_requirement_auto_numbers_requirement_code_per_document(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
) -> None:
    """requirement_code省略時に要件定義書単位で自動採番されることを確認する。"""
    user = create_test_user(email="requirement-auto@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    authorize_as(client, user)

    first_response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "requirement_type": "functional",
            "title": "First requirement",
        },
    )
    second_response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": document.id,
            "requirement_type": "functional",
            "title": "Second requirement",
        },
    )
    other_response = client.post(
        f"/projects/{project.id}/requirements",
        json={
            "document_id": other_document.id,
            "requirement_type": "functional",
            "title": "Other document requirement",
        },
    )

    assert first_response.status_code == 201
    assert second_response.status_code == 201
    assert other_response.status_code == 201
    assert first_response.json()["requirement_code"] == "REQ-001"
    assert second_response.json()["requirement_code"] == "REQ-002"
    assert other_response.json()["requirement_code"] == "REQ-001"


def test_list_requirements_filters_by_document_status_priority_and_owner(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件一覧が複数条件で絞り込みできることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    owner = create_test_user(email="owner@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    other_document = create_test_requirement_document(project=project)
    section = RequirementSection(
        document_id=document.id,
        title="Section",
        section_type="business",
        sort_order=10,
        status="draft",
    )
    db.add(section)
    db.flush()
    assign_project_role(user=user, project=project, role_key="viewer")
    db.add_all(
        [
            Requirement(
                document_id=document.id,
                section_id=section.id,
                requirement_code="REQ-A",
                requirement_type="functional",
                title="A",
                status="approved",
                priority="must",
                owner_id=owner.id,
            ),
            Requirement(
                document_id=document.id,
                requirement_code="REQ-B",
                requirement_type="business",
                title="B",
                status="draft",
                priority="must",
                owner_id=owner.id,
            ),
            Requirement(
                document_id=other_document.id,
                requirement_code="REQ-C",
                requirement_type="functional",
                title="C",
                status="approved",
                priority="must",
                owner_id=owner.id,
            ),
        ]
    )
    db.commit()
    authorize_as(client, user)

    response = client.get(
        f"/projects/{project.id}/requirements"
        f"?document_id={document.id}&section_id={section.id}&status=approved"
        f"&priority=must&owner_id={owner.id}"
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["requirement_code"] == "REQ-A"
    counts_path = (
        f"/projects/{project.id}/requirement-documents/{document.id}/item-counts"
    )
    counts = client.get(counts_path)
    assert counts.status_code == 200, counts.text
    assert counts.json() == {
        "total": 2,
        "unclassified": 1,
        "sections": [{"section_id": section.id, "count": 1}],
    }
    unclassified = client.get(
        f"/projects/{project.id}/requirements",
        params={"document_id": document.id, "unclassified": "true"},
    )
    assert unclassified.status_code == 200, unclassified.text
    assert unclassified.json()["total"] == 1
    assert unclassified.json()["items"][0]["requirement_code"] == "REQ-B"
    conflicting = client.get(
        f"/projects/{project.id}/requirements",
        params={
            "document_id": document.id,
            "section_id": section.id,
            "unclassified": "true",
        },
    )
    assert conflicting.status_code == 400
    section.deleted_at = datetime.now(UTC)
    db.commit()
    assert client.get(counts_path).json() == {
        "total": 2,
        "unclassified": 2,
        "sections": [],
    }
    remaining = client.get(
        f"/projects/{project.id}/requirements",
        params={"document_id": document.id, "unclassified": "true"},
    )
    assert remaining.status_code == 200, remaining.text
    assert {item["requirement_code"] for item in remaining.json()["items"]} == {
        "REQ-A",
        "REQ-B",
    }


def test_list_requirements_sorts_before_pagination(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件一覧がページング前にDB側でソートされることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    db.add_all(
        [
            Requirement(
                document_id=document.id,
                requirement_code="REQ-002",
                requirement_type="functional",
                title="Beta",
            ),
            Requirement(
                document_id=document.id,
                requirement_code="REQ-003",
                requirement_type="functional",
                title="Charlie",
            ),
            Requirement(
                document_id=document.id,
                requirement_code="REQ-001",
                requirement_type="functional",
                title="Alpha",
            ),
        ]
    )
    db.commit()
    authorize_as(client, user)

    response = client.get(
        f"/projects/{project.id}/requirements"
        f"?document_id={document.id}&page=1&page_size=2&sort=code_asc"
    )

    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert [item["requirement_code"] for item in response.json()["items"]] == [
        "REQ-001",
        "REQ-002",
    ]


def test_update_requirement_creates_revision(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件更新時に改訂履歴が作成されることを確認する。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="manager")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Before",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirements/{requirement.id}",
        json={
            "title": "After",
            "version": requirement.version,
            "change_summary": "タイトル変更",
            "reason": "表現調整",
        },
    )

    assert response.status_code == 200
    assert response.json()["title"] == "After"
    assert response.json()["version"] == 2

    revisions = db.query(RequirementRevision).all()
    assert len(revisions) == 1
    assert revisions[0].requirement_id == requirement.id
    assert revisions[0].version == 2
    assert revisions[0].changed_by == user.id
    assert revisions[0].change_summary == "タイトル変更"
    assert revisions[0].reason == "表現調整"
    assert revisions[0].before_value is not None
    assert revisions[0].after_value is not None
    assert revisions[0].before_value["title"] == "Before"
    assert revisions[0].after_value["title"] == "After"


def test_requirement_approval_fields_require_approve_permission(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    create_test_requirement_open_issue: Callable[..., RequirementOpenIssue],
) -> None:
    """承認権限のない編集者は、作成・更新・昇格のどれでも承認済みにできない。"""
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    issue = create_test_requirement_open_issue(
        document=document, issue_code="ISSUE-001", title="未決"
    )
    member = create_test_user(email="member@example.com")
    admin = create_test_user(email="admin@example.com")
    assign_project_role(user=member, project=project, role_key="member")
    assign_project_role(user=admin, project=project, role_key="project_admin")
    approvals: list[dict] = [
        {"status": "approved"},
        {"approved_by": admin.id},
        {"approved_at": "2026-12-01T00:00:00Z"},
    ]
    root = f"/projects/{project.id}/requirements"
    creation = {
        "document_id": document.id,
        "requirement_type": "functional",
        "title": "要件",
    }

    authorize_as(client, member)
    created = client.post(root, json=creation)
    assert created.status_code == 201
    url = f"{root}/{created.json()['id']}"
    for fields in approvals:
        assert client.post(root, json=creation | fields).status_code == 403
        assert client.patch(url, json={"version": 1} | fields).status_code == 403
    promote = f"/projects/{project.id}/open-issues/{issue.id}/promote-to-requirement"
    response = client.post(promote, json={"version": 1, "status": "approved"})
    assert response.status_code == 403
    assert client.get(url).json()["status"] == "draft"

    authorize_as(client, admin)
    approval = {
        "status": "approved",
        "approved_by": admin.id,
        "approved_at": "2026-12-01T01:02:03Z",
    }
    approved = client.patch(url, json={"version": 1} | approval)
    assert approved.status_code == 200

    # 編集画面は未変更の項目も送り、承認日時は秒を落とす。本文の編集は止めない。
    authorize_as(client, member)
    echoed = approval | {"approved_at": "2026-12-01T01:02"}
    edited = client.patch(url, json={"version": 2, "title": "改題"} | echoed)
    assert edited.status_code == 200, edited.text
    assert edited.json()["title"] == "改題"
    assert edited.json()["approved_at"] == approved.json()["approved_at"]
    assert (
        client.patch(url, json={"version": 3, "approved_by": member.id}).status_code
        == 403
    )
    withdrawn = client.patch(
        url,
        json={
            "version": 3,
            "status": "draft",
            "approved_by": None,
            "approved_at": None,
        },
    )
    assert withdrawn.status_code == 200
    assert withdrawn.json()["approved_by"] is None


def test_update_requirement_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """viewerの要件更新を拒否する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Before",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    response = client.patch(
        f"/projects/{project.id}/requirements/{requirement.id}",
        json={"title": "After", "version": requirement.version},
    )

    assert response.status_code == 403


def test_list_requirement_revisions_allows_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """viewerが要件改訂履歴を取得できることを確認する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Title",
    )
    db.add(requirement)
    db.flush()
    revision = RequirementRevision(
        requirement_id=requirement.id,
        version=1,
        changed_by=user.id,
        before_value=None,
        after_value={"title": "Title"},
    )
    db.add(revision)
    db.commit()
    authorize_as(client, user)

    response = client.get(
        f"/projects/{project.id}/requirements/{requirement.id}/revisions"
    )

    assert response.status_code == 200
    assert response.json()[0]["requirement_id"] == requirement.id
    assert response.json()[0]["version"] == 1
    assert response.json()[0]["after_value"] == {"title": "Title"}


def test_requirement_detail_crud_allows_manager(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """managerが要件詳細を作成、取得、更新、削除できることを確認する。"""
    user = create_test_user(email="manager@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="manager")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="screen",
        title="Screen",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    create_response = client.post(
        f"/projects/{project.id}/requirements/{requirement.id}/details",
        json={
            "detail_type": "screen",
            "detail_json": {"screen_name": "ログイン画面", "url_path": "/login"},
        },
    )
    detail_id = create_response.json()["id"]
    list_response = client.get(
        f"/projects/{project.id}/requirements/{requirement.id}/details"
    )
    update_response = client.patch(
        f"/projects/{project.id}/requirements/{requirement.id}/details/{detail_id}",
        json={"detail_json": {"screen_name": "ログイン", "url_path": "/login"}},
    )
    delete_response = client.delete(
        f"/projects/{project.id}/requirements/{requirement.id}/details/{detail_id}"
    )

    assert create_response.status_code == 201
    assert create_response.json()["detail_type"] == "screen"
    assert list_response.status_code == 200
    assert list_response.json()[0]["id"] == detail_id
    assert update_response.status_code == 200
    assert update_response.json()["detail_json"]["screen_name"] == "ログイン"
    assert delete_response.status_code == 204
    assert db.get(RequirementDetail, detail_id) is None


def test_create_requirement_detail_rejects_viewer(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """viewerの要件詳細作成を拒否する。"""
    user = create_test_user(email="viewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="screen",
        title="Screen",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements/{requirement.id}/details",
        json={"detail_type": "screen", "detail_json": {"screen_name": "Login"}},
    )

    assert response.status_code == 403


def test_requirement_link_create_list_delete_allows_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """memberが要件リンクを作成、取得、削除できることを確認する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    create_response = client.post(
        f"/projects/{project.id}/requirements/{requirement.id}/links",
        json={
            "linked_type": "api",
            "linked_id": "POST /auth/login",
            "linked_url": "https://example.com/api/auth-login",
            "status": "completed",
        },
    )
    link_id = create_response.json()["id"]
    list_response = client.get(
        f"/projects/{project.id}/requirements/{requirement.id}/links"
    )
    update_response = client.patch(
        f"/projects/{project.id}/requirements/{requirement.id}/links/{link_id}",
        json={
            "linked_id": "POST /auth/login updated",
            "linked_url": "https://example.com/api/auth-login-updated",
            "status": "verified",
        },
    )
    delete_response = client.delete(
        f"/projects/{project.id}/requirements/{requirement.id}/links/{link_id}"
    )

    assert create_response.status_code == 201
    assert create_response.json()["linked_type"] == "api"
    assert create_response.json()["linked_id"] == "POST /auth/login"
    assert create_response.json()["linked_url"] == "https://example.com/api/auth-login"
    assert create_response.json()["status"] == "completed"
    assert list_response.status_code == 200
    assert list_response.json()[0]["id"] == link_id
    assert list_response.json()[0]["status"] == "completed"
    assert update_response.status_code == 200
    assert update_response.json()["linked_id"] == "POST /auth/login updated"
    assert (
        update_response.json()["linked_url"]
        == "https://example.com/api/auth-login-updated"
    )
    assert update_response.json()["status"] == "verified"
    assert delete_response.status_code == 204
    assert db.get(RequirementLink, link_id) is None


def test_requirement_link_accepts_only_web_urls(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """新しい値はhttp(s)に限り、制限前の値は変更しなければ残せる。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.flush()
    old = RequirementLink(
        requirement_id=requirement.id,
        linked_type="document",
        linked_id="設計書",
        linked_url="社内共有フォルダ",
        status="completed",
    )
    db.add(old)
    db.commit()
    authorize_as(client, user)
    base = f"/projects/{project.id}/requirements/{requirement.id}/links"
    body = {"linked_type": "document", "linked_id": "設計書", "status": "completed"}
    for url in (
        "javascript:alert(1)",
        "data:text/html,x",
        "//example.com",
        "/projects/1",
        "https://",
        "https://user:pass@example.com",
        "https://example.com/a b",
        "https://[bad",
    ):
        assert client.post(base, json={**body, "linked_url": url}).status_code == 400
        changed = client.patch(f"{base}/{old.id}", json={"linked_url": url})
        assert changed.status_code == 400, url
    for url in (None, "", "http://example.com", "HTTPS://example.com/設計?a=1#b"):
        assert client.post(base, json={**body, "linked_url": url}).status_code == 201
    kept = client.patch(
        f"{base}/{old.id}",
        json={"linked_url": "社内共有フォルダ", "status": "verified"},
    )
    assert kept.status_code == 200
    assert kept.json()["linked_url"] == "社内共有フォルダ"
    assert client.patch(f"{base}/{old.id}", json={"status": "x"}).status_code == 200


def test_requirement_relation_create_list_delete_allows_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """memberが要件関連を作成、取得、削除できることを確認する。"""
    user = create_test_user(email="member@example.com", name="Relation Creator")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    source_requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-SOURCE",
        requirement_type="functional",
        title="Source",
    )
    target_requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-TARGET",
        requirement_type="functional",
        title="Target",
    )
    db.add_all([source_requirement, target_requirement])
    db.commit()
    db.refresh(source_requirement)
    db.refresh(target_requirement)
    authorize_as(client, user)

    create_response = client.post(
        f"/projects/{project.id}/requirements/{source_requirement.id}/relations",
        json={
            "target_type": "requirement_item",
            "target_id": str(target_requirement.id),
            "relation_type": "depends_on",
            "description": "対象要件に依存する。",
        },
    )
    relation_id = create_response.json()["id"]
    list_response = client.get(
        f"/projects/{project.id}/requirements/{source_requirement.id}/relations"
    )
    delete_response = client.delete(
        f"/projects/{project.id}/requirements/{source_requirement.id}"
        f"/relations/{relation_id}"
    )

    assert create_response.status_code == 201
    assert create_response.json()["document_id"] == document.id
    assert create_response.json()["source_requirement_id"] == source_requirement.id
    assert create_response.json()["target_id"] == str(target_requirement.id)
    assert create_response.json()["relation_type"] == "depends_on"
    assert create_response.json()["target_summary"] == {
        "id": str(target_requirement.id),
        "code": "REQ-TARGET",
        "title": "Target",
    }
    assert create_response.json()["created_by_user"] == {
        "id": user.id,
        "name": "Relation Creator",
        "email": "member@example.com",
        "avatar_url": None,
    }
    assert list_response.status_code == 200
    assert list_response.json()[0]["id"] == relation_id
    assert list_response.json()[0]["target_summary"] == {
        "id": str(target_requirement.id),
        "code": "REQ-TARGET",
        "title": "Target",
    }
    assert list_response.json()[0]["created_by_user"]["name"] == "Relation Creator"
    assert delete_response.status_code == 204
    assert db.get(RequirementRelation, relation_id) is None

    actions = [
        row[0]
        for row in db.query(RequirementChangeLog.action)
        .order_by(RequirementChangeLog.id)
        .all()
    ]
    assert actions == ["created", "deleted"]


def test_requirement_comment_create_list_delete_allows_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """memberが要件コメントを作成、取得、削除できることを確認する。"""
    user = create_test_user(email="member@example.com", name="Requirement Commenter")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    create_response = client.post(
        f"/projects/{project.id}/requirements/{requirement.id}/comments",
        json={"comment": "確認してください"},
    )
    comment_id = create_response.json()["id"]
    list_response = client.get(
        f"/projects/{project.id}/requirements/{requirement.id}/comments"
    )
    delete_response = client.delete(
        f"/projects/{project.id}/requirements/{requirement.id}/comments/{comment_id}"
    )

    assert create_response.status_code == 201
    assert create_response.json()["user_id"] == user.id
    assert create_response.json()["user"] == {
        "id": user.id,
        "name": "Requirement Commenter",
        "email": "member@example.com",
        "avatar_url": None,
    }
    assert create_response.json()["comment"] == "確認してください"
    assert list_response.status_code == 200
    assert list_response.json()[0]["id"] == comment_id
    assert list_response.json()[0]["user"]["name"] == "Requirement Commenter"
    assert delete_response.status_code == 204
    assert db.get(RequirementComment, comment_id) is None


def test_requirement_comment_delete_rejects_non_author(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """投稿者以外のmemberによる要件コメント削除を403で拒否する。"""
    author = create_test_user(email="author@example.com")
    other_user = create_test_user(email="other@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.flush()
    comment = RequirementComment(
        requirement_id=requirement.id,
        user_id=author.id,
        comment="Author comment",
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    assign_project_role(user=author, project=project, role_key="member")
    assign_project_role(user=other_user, project=project, role_key="member")
    authorize_as(client, other_user)

    response = client.delete(
        f"/projects/{project.id}/requirements/{requirement.id}/comments/{comment.id}"
    )

    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"
    assert db.get(RequirementComment, comment.id) is not None


def test_requirement_comment_delete_rejects_operator_without_project_membership(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """運営者権限だけでは要件コメントを削除できない。"""
    author = create_test_user(email="author@example.com")
    system_admin = create_test_user(
        email="admin@example.com",
        system_role="system_admin",
    )
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.flush()
    comment = RequirementComment(
        requirement_id=requirement.id,
        user_id=author.id,
        comment="Author comment",
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    comment_id = comment.id
    authorize_as(client, system_admin)

    response = client.delete(
        f"/projects/{project.id}/requirements/{requirement.id}/comments/{comment_id}"
    )

    assert response.status_code == 403
    db.expire_all()
    assert db.get(RequirementComment, comment_id) is not None


def test_requirement_review_crud_allows_manager(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """managerが要件レビューを作成、取得、更新、削除できることを確認する。"""
    user = create_test_user(email="manager@example.com")
    reviewer = create_test_user(email="reviewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="manager")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    path = f"/projects/{project.id}/requirements/{requirement.id}/reviews"
    data = {
        "reviewer_id": reviewer.id,
        "status": "pending",
        "comment": "レビューお願いします",
    }
    blocked = client.post(path, json=data)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "LEGACY_REQUIREMENT_REVIEW_CREATION_DISABLED"
    monkeypatch.setattr(settings, "legacy_requirement_review_creation_enabled", True)
    create_response = client.post(path, json=data)
    monkeypatch.setattr(settings, "legacy_requirement_review_creation_enabled", False)
    review_id = create_response.json()["id"]
    list_response = client.get(
        f"/projects/{project.id}/requirements/{requirement.id}/reviews"
    )
    update_response = client.patch(
        f"/projects/{project.id}/requirements/{requirement.id}/reviews/{review_id}",
        json={"status": "approved", "comment": "OK"},
    )
    delete_response = client.delete(
        f"/projects/{project.id}/requirements/{requirement.id}/reviews/{review_id}"
    )

    assert create_response.status_code == 201
    assert create_response.json()["reviewer_id"] == reviewer.id
    assert list_response.status_code == 200
    assert list_response.json()[0]["id"] == review_id
    assert update_response.status_code == 200
    assert update_response.json()["status"] == "approved"
    assert update_response.json()["comment"] == "OK"
    assert delete_response.status_code == 204
    assert db.get(RequirementReview, review_id) is None


def test_create_requirement_review_rejects_member(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """memberの要件レビュー作成を拒否する。"""
    user = create_test_user(email="member@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="member")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.commit()
    db.refresh(requirement)
    authorize_as(client, user)

    response = client.post(
        f"/projects/{project.id}/requirements/{requirement.id}/reviews",
        json={"reviewer_id": user.id, "status": "pending"},
    )

    assert response.status_code == 403


def test_read_requirement_summary_returns_related_resources_with_latest_limits(
    client: TestClient,
    create_test_user: Callable[..., User],
    create_test_project: Callable[..., Project],
    assign_project_role: Callable[..., ProjectMember],
    create_test_requirement_document: Callable[..., RequirementDocument],
    db: Session,
) -> None:
    """要件summaryが関連情報をまとめて返し、コメントと履歴を直近20件に絞ることを確認する。"""
    user = create_test_user(email="viewer@example.com", name="Summary Viewer")
    reviewer = create_test_user(email="reviewer@example.com")
    project = create_test_project(name="Project")
    document = create_test_requirement_document(project=project)
    assign_project_role(user=user, project=project, role_key="viewer")
    requirement = Requirement(
        document_id=document.id,
        requirement_code="REQ-001",
        requirement_type="functional",
        title="Login",
    )
    db.add(requirement)
    db.flush()
    db.add(
        RequirementDetail(
            requirement_id=requirement.id,
            detail_type="screen",
            detail_json={"screen_name": "ログイン画面"},
        )
    )
    db.add(
        RequirementLink(
            requirement_id=requirement.id,
            linked_type="api",
            linked_id="POST /auth/login",
            linked_url="https://example.com/api/auth-login",
            status="verified",
        )
    )
    db.add(
        RequirementReview(
            requirement_id=requirement.id,
            reviewer_id=reviewer.id,
            status="pending",
        )
    )
    for index in range(21):
        db.add(
            RequirementComment(
                requirement_id=requirement.id,
                user_id=user.id,
                comment=f"comment-{index}",
            )
        )
        db.add(
            RequirementRevision(
                requirement_id=requirement.id,
                version=index + 1,
                changed_by=user.id,
                before_value=None,
                after_value={"title": f"Title {index}"},
            )
        )
    db.commit()
    authorize_as(client, user)

    response = client.get(
        f"/projects/{project.id}/requirements/{requirement.id}/summary"
    )

    assert response.status_code == 200
    assert response.json()["requirement"]["id"] == requirement.id
    assert response.json()["details"][0]["detail_json"] == {
        "screen_name": "ログイン画面"
    }
    assert response.json()["links"][0]["linked_id"] == "POST /auth/login"
    assert response.json()["links"][0]["linked_url"] == (
        "https://example.com/api/auth-login"
    )
    assert response.json()["links"][0]["status"] == "verified"
    assert response.json()["reviews"][0]["reviewer_id"] == reviewer.id
    assert len(response.json()["comments"]) == 20
    assert response.json()["comments"][0]["comment"] == "comment-1"
    assert response.json()["comments"][0]["user"]["name"] == "Summary Viewer"
    assert response.json()["comments"][-1]["comment"] == "comment-20"
    assert response.json()["comments"][-1]["user"]["name"] == "Summary Viewer"
    assert len(response.json()["revisions"]) == 20
    assert response.json()["revisions"][0]["version"] == 2
    assert response.json()["revisions"][-1]["version"] == 21
