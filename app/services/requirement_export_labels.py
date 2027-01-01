"""要件定義書の出力で、保存値を読み手向けの日本語へ置き換える。"""

from app.models.requirement import RequirementChangeLog, RequirementTargetComment

DOCUMENT_STATUS_LABELS = {
    "draft": "下書き",
    "reviewing": "レビュー中",
    "approved": "承認済み",
    "rejected": "差し戻し",
}
REQUIREMENT_STATUS_LABELS = {
    **DOCUMENT_STATUS_LABELS,
    "implementing": "実装中",
    "implemented": "実装済み",
    "tested": "テスト済み",
    "on_hold": "保留",
    "deprecated": "廃止",
}
PRIORITY_LABELS = {
    "must": "必須",
    "should": "推奨",
    "could": "任意",
    "won't": "対象外",
    "wont": "対象外",
    # 画面の選択肢にはないが、APIやMCPから保存されうる値。
    "high": "高",
    "medium": "中",
    "low": "低",
}
REQUIREMENT_TYPE_LABELS = {
    "business": "業務要件",
    "functional": "機能要件",
    "non_functional": "非機能要件",
    "screen": "画面要件",
    "data": "データ要件",
    "role": "権限要件",
    "operation": "運用要件",
    "migration": "移行要件",
    "constraint": "制約",
    "assumption": "前提条件",
    "integration": "外部連携",
    "report": "帳票要件",
}
SECTION_TYPE_LABELS = {
    "overview": "概要",
    "scope": "対象範囲",
    "business": "業務要件",
    "functional": "機能要件",
    "non_functional": "非機能要件",
    "security": "セキュリティ要件",
    "integration": "外部連携",
    "screen": "画面一覧",
    "data": "データ項目",
    "open_issue": "未決事項",
    "acceptance": "受け入れ条件",
}
TARGET_TYPE_LABELS = {
    "document": "要件定義書",
    "section": "セクション",
    "requirement": "要件",
    "requirement_item": "要件",
    "detail": "要件詳細",
    "link": "リンク",
    "relation": "関連",
    "review": "レビュー",
    "open_issue": "未決事項",
    "comment": "コメント",
}
ACTION_LABELS = {
    "created": "作成",
    "updated": "更新",
    "deleted": "削除",
    "exported": "出力",
    "sorted": "並び替え",
    "promoted_to_requirement": "要件へ昇格",
    "comment.created": "コメント作成",
    "comment.updated": "コメント更新",
    "comment.deleted": "コメント削除",
    "comment.resolved": "コメント解決",
    "comment.reopened": "コメント再オープン",
    "approval.requested": "承認依頼",
    "approval.approved": "承認",
    "approval.rejected": "差し戻し",
}


def _label(labels: dict[str, str], value: str) -> str:
    """対応表にない値は、情報を失わないようそのまま返す。"""
    return labels.get(value, value)


def document_status(value: str) -> str:
    """要件定義書とセクションの状態を返す。"""
    return _label(DOCUMENT_STATUS_LABELS, value)


def requirement_status(value: str) -> str:
    """要件の状態を返す。"""
    return _label(REQUIREMENT_STATUS_LABELS, value)


def requirement_type(value: str) -> str:
    """要件の種別を返す。"""
    return _label(REQUIREMENT_TYPE_LABELS, value)


def section_type(value: str) -> str:
    """セクションの種別を返す。"""
    return _label(SECTION_TYPE_LABELS, value)


def priority(value: str) -> str:
    """要件の優先度を返す。"""
    return _label(PRIORITY_LABELS, value)


def comment_heading(comment: RequirementTargetComment) -> str:
    """コメントの状態・対象・投稿者を1行にする。"""
    status = "解決済み" if comment.is_resolved else "未解決"
    target = _label(TARGET_TYPE_LABELS, comment.target_type)
    return f"[{status}] {target}:{comment.target_id} 投稿者ID: {comment.author_id}"


def change_log_summary(change: RequirementChangeLog) -> str:
    """変更履歴の操作と対象を1行にする。"""
    target = _label(TARGET_TYPE_LABELS, change.target_type)
    return f"{_label(ACTION_LABELS, change.action)} {target}:{change.target_id}"
