"""出力で保存値をそのまま見せず、読み手向けの表示名にすることを検証する。"""

import base64

import pytest

from app.models.requirement import RequirementChangeLog, RequirementTargetComment
from app.services import requirement_export_labels as labels
from tests.services.test_requirement_export_html import export, make_service

pytestmark = pytest.mark.no_db


def test_known_values_become_japanese_and_unknown_values_are_kept():
    """APIやMCPから入った対応表にない値は、消さずに残す。"""
    assert labels.priority("must") == "必須"
    assert labels.priority("won't") == labels.priority("wont") == "対象外"
    assert labels.requirement_type("non_functional") == "非機能要件"
    assert labels.section_type("open_issue") == "未決事項"
    assert labels.document_status("reviewing") == "レビュー中"
    assert labels.requirement_status("on_hold") == "保留"
    assert labels.priority("high") == "高"
    assert labels.priority("P1") == "P1"


def test_comment_and_change_log_lines_are_readable():
    """コメントと変更履歴の行に、内部の種別名を出さない。"""
    comment = RequirementTargetComment(
        target_type="requirement", target_id=3, author_id=2, is_resolved=True
    )
    change = RequirementChangeLog(
        action="comment.created", target_type="requirement_item", target_id=3
    )
    assert labels.comment_heading(comment) == "[解決済み] 要件:3 投稿者ID: 2"
    assert labels.change_log_summary(change) == "コメント作成 要件:3"


@pytest.mark.parametrize("kind", ["markdown", "html"])
def test_documents_do_not_expose_stored_values(monkeypatch, kind):
    """実際の出力に、保存値の種別・状態・優先度が残らない。"""
    service, _, _, _ = make_service(monkeypatch)
    content = export(service, kind, include_comments=True, include_change_logs=True)
    for raw in ("[open]", "[resolved]", "author=", "種別: functional"):
        assert raw not in content
    assert "ステータス: draft" not in content and "優先度: must" not in content


def test_pdf_still_renders(monkeypatch):
    """PDFの書体が新しい表示名を含めて描画できる。"""
    service, _, _, _ = make_service(monkeypatch)
    content = export(service, "pdf", include_comments=True, include_change_logs=True)
    assert base64.b64decode(content).startswith(b"%PDF-")
