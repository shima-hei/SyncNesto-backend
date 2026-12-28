"""アプリケーション独自例外を定義するモジュール。"""

from pydantic import ValidationError

from app.core import error_messages


class AppError(Exception):
    """アプリケーション独自例外の基底クラス。"""

    message = error_messages.APPLICATION_ERROR
    code = "APP_ERROR"

    def __init__(self, message: str | None = None) -> None:
        """アプリケーション独自例外を初期化する。

        Args:
            message: 例外に設定する業務エラーメッセージ。
        """
        self.message = message or self.message
        super().__init__(self.message)


class BadRequestError(AppError):
    """リクエスト内容が不正な場合の例外。"""

    message = error_messages.BAD_REQUEST
    code = "BAD_REQUEST"


class McpInvalidInputError(BadRequestError):
    """MCPの引数の誤りを、入力値を含まない項目の位置と理由で返す。"""

    message = error_messages.MCP_INVALID_INPUT
    code = "MCP_INVALID_INPUT"

    max_details = 5
    max_detail_text = 300

    def __init__(self, details: list[str]) -> None:
        """AIが引数を直せるよう、schemaから得た位置と理由だけを保持する。"""
        super().__init__()
        self.details = details

    @classmethod
    def from_validation(
        cls, exc: ValidationError, prefix: str = ""
    ) -> "McpInvalidInputError":
        """入力値・内部の文脈を除き、引数の位置と理由だけを先頭から取り出す。"""
        details = []
        for error in exc.errors(
            include_url=False, include_input=False, include_context=False
        )[: cls.max_details]:
            location = prefix + "".join(
                f"[{part}]" if isinstance(part, int) else f".{part}"
                for part in error["loc"]
            )
            reason = error["msg"].removeprefix("Value error, ")
            details.append(
                f"{location.removeprefix('.') or '入力全体'}: {reason}"[
                    : cls.max_detail_text
                ]
            )
        return cls(details)


class SharedFileUnavailableError(AppError):
    """共有添付の実体・配信先・期限の整合を確認できない。"""

    message = error_messages.SHARED_FILE_UNAVAILABLE
    code = "SHARED_FILE_UNAVAILABLE"


class RequirementPdfExportError(BadRequestError):
    """内容を黙って変更せず、新PDFの生成を停止する。"""

    code = "REQUIREMENT_PDF_UNSUPPORTED_CONTENT"

    def __init__(self, location: str, detail: str) -> None:
        """原文を含めず、対象の識別子と失敗理由を返す。"""
        super().__init__(
            error_messages.REQUIREMENT_PDF_UNSUPPORTED_CONTENT.format(
                location=location, detail=detail
            )
        )


class ArtifactReleaseTooLargeError(AppError):
    """本文を切り捨てず、容量超過を明示する。"""

    message = error_messages.ARTIFACT_TOO_LARGE
    code = "ARTIFACT_RELEASE_TOO_LARGE"


class FixedApprovalTooLargeError(ArtifactReleaseTooLargeError):
    """承認・証拠を切り捨てず上限超過を返す。"""

    message = error_messages.FIXED_APPROVAL_TOO_LARGE
    code = "FIXED_APPROVAL_TOO_LARGE"


class DemoLimitError(AppError):
    """一時環境の共有容量・発行上限を超えた。"""

    message = "デモの利用上限に達しました。しばらく待って再度お試しください"
    code = "DEMO_LIMIT_REACHED"


class UnauthorizedError(AppError):
    """認証が必要、または認証情報が正しくない場合の例外。"""

    message = error_messages.UNAUTHORIZED
    code = "UNAUTHORIZED"


class AuthenticationRequiredError(UnauthorizedError):
    """認証トークンが存在しない場合の例外。"""

    message = error_messages.AUTHENTICATION_REQUIRED
    code = "AUTHENTICATION_REQUIRED"


class TokenExpiredError(UnauthorizedError):
    """認証トークンの有効期限が切れている場合の例外。"""

    message = error_messages.TOKEN_EXPIRED
    code = "TOKEN_EXPIRED"


class StaleSessionTokenError(UnauthorizedError):
    """リクエストのJWTは期限切れだが、DBセッションは有効。"""

    message = error_messages.STALE_SESSION_TOKEN
    code = "STALE_SESSION_TOKEN"


class InvalidTokenError(UnauthorizedError):
    """認証トークンが不正な場合の例外。"""

    message = error_messages.INVALID_TOKEN
    code = "INVALID_TOKEN"


class ForbiddenError(AppError):
    """操作権限がない場合の例外。"""

    message = error_messages.FORBIDDEN
    code = "FORBIDDEN"


class MfaRequiredError(ForbiddenError):
    """通常利用には追加認証が必要。"""

    message = error_messages.MFA_REQUIRED
    code = "MFA_REQUIRED"


class MfaInvalidError(BadRequestError):
    """追加認証の要求または応答が無効。"""

    message = error_messages.MFA_INVALID
    code = "MFA_INVALID"


class MfaUnavailableError(AppError):
    """追加認証の暗号鍵などが未設定。"""

    message = error_messages.MFA_UNAVAILABLE
    code = "MFA_UNAVAILABLE"


class CsrfTokenInvalidError(ForbiddenError):
    """CSRF tokenが不正な場合の例外。"""

    message = error_messages.INVALID_CSRF_TOKEN
    code = "CSRF_TOKEN_INVALID"


class PasswordChangeRequiredError(ForbiddenError):
    """本人の初回パスワード設定が必要な場合の例外。"""

    message = error_messages.PASSWORD_CHANGE_REQUIRED
    code = "PASSWORD_CHANGE_REQUIRED"


class InitialPasswordExpiredError(ForbiddenError):
    """初回パスワードの期限切れを通常のセッション失効と区別する。"""

    message = error_messages.INITIAL_PASSWORD_EXPIRED
    code = "INITIAL_PASSWORD_EXPIRED"


class InitialPasswordReuseError(BadRequestError):
    """本人の設定で初回パスワードを再使用する操作を拒否する。"""

    message = error_messages.INITIAL_PASSWORD_REUSE
    code = "INITIAL_PASSWORD_REUSE"


class NotFoundError(AppError):
    """対象リソースが存在しない場合の例外。"""

    message = error_messages.NOT_FOUND
    code = "NOT_FOUND"


class ConflictError(AppError):
    """リソースの状態が競合している場合の例外。"""

    message = error_messages.CONFLICT
    code = "CONFLICT"


class DuplicateResourceError(ConflictError):
    """一意であるべきリソースが既に存在する場合の例外。"""

    message = error_messages.DUPLICATE_RESOURCE
    code = "DUPLICATE_RESOURCE"


class QaGuestQuestionLimitError(ConflictError):
    """ゲスト1人が案件に登録できる質問の上限に達した。"""

    message = error_messages.QA_GUEST_QUESTION_LIMIT
    code = "QA_GUEST_QUESTION_LIMIT"


class QaGuestCommentLimitError(ConflictError):
    """ゲスト1人が1つの質問に投稿できるコメントの上限に達した。"""

    message = error_messages.QA_GUEST_COMMENT_LIMIT
    code = "QA_GUEST_COMMENT_LIMIT"


class FixedApprovalScopeConflictError(ConflictError):
    """確認した内容・版・根拠が変更された。"""

    message = error_messages.FIXED_APPROVAL_INVALID
    code = "APPROVAL_SCOPE_CONFLICT"


class FixedApprovalMigratedError(ConflictError):
    """旧方式での二重判断を拒否する。"""

    message = error_messages.FIXED_APPROVAL_MIGRATED
    code = "APPROVAL_MIGRATED"


class LegacyRequirementApprovalCreationDisabledError(ConflictError):
    """新規の要件承認は定義書全体の正式承認に集約する。"""

    message = error_messages.LEGACY_REQUIREMENT_APPROVAL_CREATION_DISABLED
    code = "LEGACY_REQUIREMENT_APPROVAL_CREATION_DISABLED"


class LegacyRequirementReviewCreationDisabledError(ConflictError):
    """新規の確認依頼は版に結び付いたレビューに集約する。"""

    message = error_messages.LEGACY_REQUIREMENT_REVIEW_CREATION_DISABLED
    code = "LEGACY_REQUIREMENT_REVIEW_CREATION_DISABLED"


class SpecificationUnresolvedCommentsError(ConflictError):
    """設計書の未解決指摘が承認を妨げている。"""

    message = error_messages.SPECIFICATION_UNRESOLVED_COMMENTS
    code = "SPECIFICATION_UNRESOLVED_COMMENTS"


class SpecificationReviewFieldsError(BadRequestError):
    """確認依頼・承認に必要な設計項目が不足している。"""

    message = error_messages.SPECIFICATION_REVIEW_FIELDS_REQUIRED
    code = "SPECIFICATION_REVIEW_FIELDS_REQUIRED"


class ObjectiveProjectionUpgradeError(ConflictError):
    """目標を落とさず固定するため新形式での再確認を求める。"""

    message = error_messages.OBJECTIVE_PROJECTION_UPGRADE
    code = "OBJECTIVE_PROJECTION_UPGRADE_REQUIRED"


class VersionConflictError(ConflictError):
    """更新対象のバージョンが最新ではない場合の例外。"""

    message = error_messages.VERSION_CONFLICT
    code = "VERSION_CONFLICT"

    def __init__(self, current: dict[str, object], message: str | None = None) -> None:
        """バージョン競合例外を初期化する。

        Args:
            current: DBに保存されている最新のリソース情報。
            message: 例外に設定する業務エラーメッセージ。
        """
        self.current = current
        super().__init__(message)


class LastProjectAdminRequiredError(ConflictError):
    """プロジェクト管理者が0人になる操作を拒否する例外。"""

    message = error_messages.LAST_PROJECT_ADMIN_REQUIRED
    code = "LAST_PROJECT_ADMIN_REQUIRED"


class InvalidCredentialsError(UnauthorizedError):
    """ログイン認証情報が正しくない場合の例外。"""

    message = error_messages.INVALID_CREDENTIALS
    code = "INVALID_CREDENTIALS"


class EmailAlreadyRegisteredError(BadRequestError):
    """指定されたメールアドレスが既に登録済みの場合の例外。"""

    message = error_messages.EMAIL_ALREADY_REGISTERED
    code = "EMAIL_ALREADY_REGISTERED"


class EmailUnavailableError(AppError):
    """メール設定が未完了、または配信APIが受け付けなかった場合の例外。"""

    message = error_messages.EMAIL_UNAVAILABLE
    code = "EMAIL_UNAVAILABLE"


class LocalEmailCaptureError(EmailUnavailableError):
    """既知の配送失敗と、受付が確定できない失敗を分ける。"""

    def __init__(self, *, uncertain: bool):
        """秘密やSMTP応答本文を例外へ保持しない。"""
        super().__init__()
        self.uncertain = uncertain


class AccountActionInvalidError(BadRequestError):
    """本人確認リンクが無効な場合の例外。ログインJWTとは区別する。"""

    message = error_messages.ACCOUNT_ACTION_INVALID
    code = "ACCOUNT_ACTION_INVALID"


class AccountActionRateLimitedError(AppError):
    """本人確認メールの申請回数が上限に達した場合の例外。"""

    message = error_messages.ACCOUNT_ACTION_RATE_LIMITED
    code = "RATE_LIMITED"
