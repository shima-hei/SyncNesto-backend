"""アプリケーション共通のエラーメッセージを定義するモジュール。"""

APPLICATION_ERROR = "Application error"
VERDICT_BASIS_CHANGED = (
    "確認表・対象・実行が変わりました。依頼を取り消して現在の内容で作成してください"
)
VERDICT_SOURCE_INVALID = (
    "確認対象または根拠を照合できません。再取得して確認してください"
)
VERDICT_NOT_READY = (
    "未確認・未解決の条件があります。合格・対象外の条件を確認してください"
)
VERDICT_REVIEW_EXPIRED = (
    "確認作業の有効期限または版が変わりました。確認を再開してください"
)
VERDICT_CHAIN_REQUIRED = "見直す依頼と判断を明示してください"
VERDICT_JUDGE_CHANGED = (
    "指定者の参加資格が変わりました。取消して新しい依頼を作成してください"
)
VERIFICATION_DISABLED = "要件の確認表は現在利用できません"
VERIFICATION_RETRY = "保存が競合しました。再取得して確認してください"
VERIFICATION_TARGET_INVALID = "確認対象の要件・項目・パターンを確認してください"
VERIFICATION_QUOTE_INVALID = "引用が固定した要件の本文と一致しません"
VERIFICATION_INCOMPLETE = "確認内容と確認方法をそろえてから対応を確認してください"
BAD_REQUEST = "Bad request"
AUDIT_LOG_DATE_RANGE_INVALID = "開始日時は終了日時より前にしてください"
UNAUTHORIZED = "Unauthorized"
AUTHENTICATION_REQUIRED = "Authentication required"
TOKEN_EXPIRED = "Token expired"
STALE_SESSION_TOKEN = "Session token expired while the session is still active"
INVALID_TOKEN = "Invalid token"
AUTHENTICATION_CONTEXT_CHANGED = (
    "ログイン状態が変わりました。ページを再読み込みしてください"
)
INVALID_CSRF_TOKEN = "Invalid CSRF token"
FORBIDDEN = "Forbidden"
NOT_FOUND = "Not found"
CONFLICT = "Conflict"
DUPLICATE_RESOURCE = "Resource already exists"
VERSION_CONFLICT = "Resource version conflict"
INVALID_CREDENTIALS = "Invalid email or password"
EMAIL_ALREADY_REGISTERED = "Email already registered"
EMAIL_UNAVAILABLE = "メールを送信できません。時間をおいて再度お試しください"
ACCOUNT_ACTION_INVALID = (
    "リンクが無効、期限切れ、または既に使用されています。再度申請してください"
)
ACCOUNT_ACTION_SAME_EMAIL = "現在と異なるメールアドレスを入力してください"
PASSWORD_CHECK_LOCKED = (
    "パスワードの確認に続けて失敗したため、しばらく待ってから再度お試しください"
)
MFA_CODE_LOCKED = (
    "認証コードの確認に続けて失敗したため、コードの入力を15分ほど停止しています。"
    "パスキーまたは復旧コードは利用できます"
)
MFA_RECOVERY_AFTER_EMAIL_CHANGE = (
    "運営者がメールアドレスを変更してから72時間は、追加認証の復旧を承認できません"
)
ACCOUNT_ACTION_RATE_LIMITED = "申請が多すぎます。1分ほど待って再度お試しください"

INVALID_SYSTEM_ROLE_KEY = "Invalid system role key: {role_key}"
GUEST_SYSTEM_ADMIN_NOT_ALLOWED = "Guest users cannot have system_admin role"
GUEST_INVITATION_FUTURE_EXPIRY = "参加期限を未来にしてください"
GUEST_INVITATION_PENDING = "この宛先への招待は返答待ちです"
GUEST_INVITATION_RECREATE = "期限・招待者を確認し、新しい招待を作成してください"
GUEST_INVITATION_LOGIN = "登録済みアカウントでログインしてください"
GUEST_INVITATION_REVOKE_PARTICIPATION = (
    "既存の参加を管理者が停止してから、新しく招待してください"
)

UNSUPPORTED_IMAGE_CONTENT_TYPE = "Unsupported image content type"
IMAGE_FILE_REQUIRED = "Image file is required"
IMAGE_FILE_TOO_LARGE = "Image file is too large"

PROJECT_CODE_ALREADY_EXISTS = "Project code already exists"
PROJECT_NOT_FOUND = "Project not found"
PROJECT_MEMBER_ALREADY_EXISTS = "Project member already exists"
PROJECT_MEMBER_NOT_FOUND = "Project member not found"
PROJECT_USER_INVALID = "Selected user must be an active project member"
PROJECT_ROLE_NOT_FOUND = "Project role not found"
LAST_PROJECT_ADMIN_REQUIRED = "At least one project admin is required"

USER_NOT_FOUND = "User not found"

TENANT_ACCESS_DENIED = "この組織にはアクセスできません"
TENANT_SELECTION_REQUIRED = "組織を選択してください（X-Tenant-ID）"
TENANT_INVITATION_PENDING = "この宛先への招待は返答待ちです。招待の一覧から送り直せます"
TENANT_INVITATION_UNAVAILABLE = (
    "この招待は利用できません。期限や取り消しの有無を招待した人に確認してください"
)
TENANT_INVITATION_LOGIN = "登録済みのアカウントでログインし、招待を承諾してください"
TENANT_MEMBER_EXISTS = "このユーザーは、すでにこの組織のメンバーです"
TENANT_IDENTITY_NOT_FOUND = "指定された有効なユーザーが見つかりません"
TENANT_STATUS_REQUIRED = "組織内の利用状態を選択してください"
TENANT_DISPLAY_NAME_REQUIRED = "組織内の表示名を入力してください"
LAST_TENANT_OWNER_REQUIRED = "最後の有効な組織所有者は変更・停止・削除できません"

REQUIREMENT_DOCUMENT_CODE_ALREADY_EXISTS = "Requirement document code already exists"
REQUIREMENT_DOCUMENT_NOT_FOUND = "Requirement document not found"
REQUIREMENT_ITEM_APPROVAL_FORBIDDEN = (
    "承認済みへの変更と承認者・承認日時の設定には、要件を承認する権限が必要です。"
)
REQUIREMENT_APPROVAL_NOT_FOUND = "Requirement approval not found"
REQUIREMENT_APPROVAL_ALREADY_DECIDED = "Requirement approval already decided"
REQUIREMENT_SECTION_NOT_FOUND = "Requirement section not found"
REQUIREMENT_CODE_ALREADY_EXISTS = "Requirement code already exists"
REQUIREMENT_NOT_FOUND = "Requirement not found"
REQUIREMENT_COMMENT_TARGET_NOT_FOUND = "Requirement comment target not found"
REQUIREMENT_TARGET_COMMENT_NOT_FOUND = "Requirement target comment not found"
UNSUPPORTED_REQUIREMENT_EXPORT_FORMAT = "Unsupported requirement export format"
REQUIREMENT_PDF_UNSUPPORTED_CONTENT = (
    "PDFを生成できません（{location}: {detail}）。HTML出力をご利用ください。"
)
REQUIREMENT_DETAIL_NOT_FOUND = "Requirement detail not found"
REQUIREMENT_LINK_NOT_FOUND = "Requirement link not found"
REQUIREMENT_LINK_URL_INVALID = (
    "成果物リンクは http:// または https:// で始まるURLを入力してください。"
)
REQUIREMENT_RELATION_NOT_FOUND = "Requirement relation not found"
REQUIREMENT_COMMENT_NOT_FOUND = "Requirement comment not found"
REQUIREMENT_REVIEW_NOT_FOUND = "Requirement review not found"

QA_ITEM_NOT_FOUND = "Q&Aが見つかりません"
QA_CODE_ALREADY_EXISTS = "Q&A IDが重複しました。もう一度登録してください"
QA_CATEGORY_NOT_FOUND = "分類が見つかりません"
QA_CATEGORY_NAME_EXISTS = "同じ名称の分類があります"
QA_COMMENT_NOT_FOUND = "コメントが見つかりません"
QA_IMAGE_FORBIDDEN = "画像の添付は社内メンバーだけが利用できます"
QA_LINK_NOT_FOUND = "関連が見つかりません"
QA_LINK_EXISTS = "この項目はすでに関連付けられています"
QA_LINK_TARGET_INVALID = "関連付ける項目が見つからないか、閲覧できません"
QA_TRANSITION_INVALID = "現在の状態ではこの操作はできません"
QA_ACTION_FORBIDDEN = "この操作は質問者・回答者または管理者だけが行えます"
QA_PROXY_REASON_REQUIRED = "代理で解決する場合は理由を入力してください"
QA_ANSWERER_INVALID = "回答者には案件のメンバーを指定してください"
QA_EXPORT_TOO_MANY = "出力できるのは10,000件までです。条件を絞り込んでください"
QA_IMPORT_GUEST_FORBIDDEN = "ゲストはCSVを取り込めません"
QA_IMPORT_INVALID = "CSVを読み取れませんでした。形式を確認してください"
QA_IMPORT_EMPTY = "取り込む行がありません"
QA_IMPORT_TITLE_COLUMN_REQUIRED = "1行目に「件名」の列が必要です"
QA_IMPORT_TOO_MANY = "一度に取り込めるのは1,000行までです"
QA_IMPORT_ABORTED = (
    "誤りのある行があるため、取り込みを中止しました。何も登録していません"
)
QA_IMPORT_NOTHING = "登録できる行がありません"
QA_IMPORT_EXISTING_ROW = "IDのある行は登録済みの質問です。新規の質問だけ取り込めます"
QA_IMPORT_TITLE_REQUIRED = "件名を入力してください"
QA_IMPORT_TITLE_TOO_LONG = "件名は255文字以内にしてください"
QA_IMPORT_QUESTION_TOO_LONG = "質問内容は20,000文字以内にしてください"
QA_IMPORT_VISIBILITY_INVALID = "公開範囲は「社内限定」か「顧客公開」で入力してください"
QA_IMPORT_DUE_DATE_INVALID = "回答希望日はYYYY-MM-DDの形式で入力してください"
QA_IMPORT_CATEGORY_NOT_FOUND = "分類「{name}」が見つかりません"
QA_IMPORT_ANSWERER_NOT_FOUND = "回答者「{name}」が案件のメンバーに見つかりません"
QA_IMPORT_ANSWERER_AMBIGUOUS = (
    "回答者「{name}」に同じ名前の人が複数います。メールアドレスで指定してください"
)
QA_IMPORT_ANSWERER_GUEST = "社内限定の質問の回答者に、ゲストは指定できません"
QA_VISIBILITY_FORBIDDEN = "公開範囲は管理者だけが設定できます"
QA_COMMENT_AUDIENCE_INVALID = "顧客向けコメントは顧客公開の質問にだけ投稿できます"
QA_COMMENT_REPLY_AUDIENCE = "返信の公開先は、返信先のコメントと同じにしてください"
QA_GUEST_QUESTION_LIMIT = (
    "登録できる質問の上限に達しました。解決した質問が増えると、また登録できます"
)
QA_GUEST_COMMENT_LIMIT = "この質問に投稿できるコメントの上限に達しました"
QA_MENTION_GUEST_FORBIDDEN = "社内向けの内容でゲストをメンションすることはできません"
QA_REQUIREMENT_FORBIDDEN = (
    "要件定義書との紐付けは要件を編集できる社内メンバーだけが設定できます"
)
QA_REQUIREMENT_DOCUMENT_NOT_FOUND = "要件定義書が見つかりません"
QA_REQUIREMENT_DOCUMENT_REQUIRED = "要件へ反映するには要件定義書を紐付けてください"
QA_BLOCKS_APPROVAL_REQUIRES_DOCUMENT = (
    "承認前に解決が必要にするには要件定義書を選んでください"
)
TODO_NOT_FOUND = "ToDoが見つかりません"
TODO_TITLE_REQUIRED = "ToDo内容を入力してください"
TODO_ASSIGNEE_INVALID = "担当者には案件の社内メンバーを指定してください"
TODO_ALREADY_PROMOTED = "このToDoはタスク化済みです"
TODO_LINK_TARGET_INVALID = "関連付ける項目が見つからないか、閲覧できません"

TASK_CODE_ALREADY_EXISTS = "Task code already exists"
TASK_NOT_FOUND = "Task not found"
TASK_PHASE_NOT_FOUND = "工程が見つかりません"
TASK_ESTIMATE_BASELINE_MISSING = "基準にする見積を保存してください"
TASK_PHASE_FILTER_CONFLICT = "工程IDは工程に所属するタスクの絞り込みにだけ指定できます"
TASK_PHASE_TRANSFER_STALE = "所属タスクか工程が更新されました。対象を再確認してください"
TASK_PHASE_TRANSFER_SAME = "現在の工程と異なる移動先を選択してください"
GANTT_ORDER_INVALID_TARGET = "この位置には並べ替えできません"
TASK_PHASE_ARCHIVED = "アーカイブされた工程へ新しく割り当てることはできません"
TASK_PHASE_NAME_EXISTS = (
    "同じ名称の工程があります。アーカイブ済みの工程も確認してください"
)
TASK_COMMENT_NOT_FOUND = "Task comment not found"
TASK_TAGS_REQUIRED = "タグを空にする場合は空の配列を指定してください。"
TASK_PARENT_NOT_FOUND = "Parent task not found"
TASK_PARENT_FILTER_CONFLICT = "parent_task_id and root_only cannot be used together"
TASK_PARENT_SELF_REFERENCE = "Task cannot be its own parent"
TASK_PARENT_CYCLE = "Task parent creates a cycle"
TASK_RELATION_NOT_FOUND = "Task relation not found"
TASK_DEPENDENCY_NOT_FOUND = "Task dependency not found"
TASK_DEPENDENCY_INVALID = "Task dependency is invalid"
TASK_DEPENDENCY_CYCLE = "Task dependency creates a cycle"
TASK_DONE_PROGRESS_INVALID = "Done task progress must be 100"
TASK_PLANNING_DATES_INVALID = "Task start date must not be after due date"
TASK_PLANNING_ASSIGNEE_INVALID = "Task assignee must be an active project member"
TASK_REPORTER_INVALID = "Task reporter must be an active project member"
MILESTONE_NOT_FOUND = "Milestone not found"
BOARD_NOT_FOUND = "Board not found"
BOARD_COLUMN_NOT_FOUND = "Board column not found"
TEST_DESIGN_LINK_IMMUTABLE = (
    "既存の紐付け先は変更できません。新しい紐付けを作成してください"
)
TEST_DESIGN_INVALID_ID = "設計内のIDまたは関連が競合しています"
TEST_DESIGN_SELECTION_LIMIT = "期待値の選択は設計書全体で10,000件までです"
TEST_DESIGN_SOURCE_INACTIVE = "生成元が削除または無効化されているため更新できません"

COMMENT_MENTION_INVALID = "メンションの位置または表示名が本文と一致しません。"
COMMENT_MENTION_USER_UNAVAILABLE = (
    "このコメントでメンションできないユーザーが含まれています。"
)
NOTIFICATION_NOT_FOUND = "通知が見つかりません"
FILE_UPLOAD_INVALID = "アップロードの許可が無効または期限切れです"
FILE_UPLOAD_MISMATCH = "アップロードしたファイルの形式またはサイズが一致しません"
FILE_UPLOAD_MISSING = "アップロードしたファイルが見つかりません"
FILE_UPLOAD_UNAVAILABLE = "直接アップロードは現在利用できません"
FILE_UPLOAD_STORAGE_ERROR = "一時ファイルの削除に失敗しました"
PASSWORD_CHANGE_REQUIRED = "利用を開始する前に、ご自身のパスワードを設定してください"
INITIAL_PASSWORD_EXPIRED = (
    "初回パスワードの有効期限が切れています。メールでパスワードを再設定してください"
)
INITIAL_PASSWORD_REUSE = "初回パスワードとは異なるパスワードを設定してください"
DOCUMENT_NOT_FOUND = "資料が見つかりません"
DOCUMENT_TARGET_NOT_FOUND = "この案件の有効な関連先が見つかりません"
DOCUMENT_LINK_LIMIT = "1文書の関連付けは50件までです"
DOCUMENT_ATTACHMENT_LIMIT = "1文書の添付は20件までです"
DOCUMENT_FILE_INVALID = (
    "添付の名前・形式・内容・サイズが一致しません。"
    "PDF・PNG・JPEG・WebP・UTF-8テキスト・JSONを20MiB以下で指定してください"
)
TRASH_NOT_FOUND = "削除されたデータが見つかりません。最新の一覧を確認してください。"
TRASH_EXPIRED = "保持期限を過ぎているため復元できません。"
TRASH_PARENT_DELETED = "親のデータを先に復元してください。"
MCP_INVALID_INPUT = "MCPの入力を確認してください"
MCP_KEY_REUSED = "同じ再送キーを異なる操作に使用できません"
MCP_DRAFT_ONLY = "MCPで作成する要件定義は下書きにしてください"
MCP_TASK_CODE_MISMATCH = "タスクコードが一致しません。対象を再確認してください"
MCP_INVALID_ANCHOR = "指摘する対象・フィールド・セルを指定してください"
MCP_STALE_QUOTE = "引用箇所が変わりました。再取得してレビューしてください"
MCP_EXISTING_ID = "追加操作に既存のIDを使用できません"
MCP_PREVIEW_EXPIRED = "日程プレビューの期限が切れました。再計画してください"
MFA_REQUIRED = "追加認証を完了してください"
MFA_INVALID = (
    "認証情報を確認してください。期限が切れた場合はログインからやり直してください"
)
MFA_UNAVAILABLE = "追加認証の設定を確認できません。運営者にお問い合わせください"
MFA_LAST_FACTOR = "最後の認証手段は削除できません。先に別の手段を登録してください"

# API・画面設計書
DESIGN_PROXY_REASON_REQUIRED = (
    "承認依頼中の設計です。依頼先以外の方が承認を記録する場合は理由を入力してください"
)
DESIGN_APPROVAL_REQUEST_CHANGED = (
    "この設計の承認依頼が更新されました。画面を更新して確認してください"
)
SPECIFICATION_NOT_FOUND = "設計書が見つかりません。"
SPECIFICATION_REVISION_NOT_FOUND = "版が見つかりません。"
SPECIFICATION_NOT_IMPLEMENTED = "実装済みの版がありません。比べる版を指定してください。"
SPECIFICATION_NO_REVISION_PLAN = "取りやめる改修案がありません。"
SPECIFICATION_WITHDRAW_INVALID = (
    "今の実装の内容を、そのまま保存できません。編集画面で項目ごとに戻してください。"
)
SPECIFICATION_WORDING_WITH_PLAN = (
    "改修予定がある設計は、記載の直しも改修案として保存してください。"
)
SPECIFICATION_KIND_IMMUTABLE = "設計書の種類は変更できません。"
SPECIFICATION_UNRESOLVED_COMMENTS = (
    "未解決の指摘があります。修正内容を確認してから解決してください。"
)
SPECIFICATION_COMMENT_TARGET_INVALID = "指摘箇所とコメントを確認してください。"
SPECIFICATION_COMMENT_LIMIT = "設計書あたりの指摘の上限は500件です。"
SPECIFICATION_COMMENT_NOT_FOUND = "指摘が見つかりません。"
SPECIFICATION_TARGET_NOT_FOUND = "関連先が見つかりません。"
SPECIFICATION_SELF_LINK = "設計書自身を関連先にはできません。"
SPECIFICATION_LINK_NOT_FOUND = "関連が見つかりません。"
SPECIFICATION_REVIEW_FIELDS_REQUIRED = (
    "目的とパスを記入してからレビューを依頼してください。"
)
SPECIFICATION_LINK_LIMIT = "関連先の上限は200件です。"
ARTIFACT_CURSOR_INVALID = "固定版の読み取り位置が無効です。最初から取得してください"
PUBLICATION_SOURCE_INVALID = (
    "固定版の構成を公開用に検証できません。元の固定版を確認してください。"
)
ARTIFACT_SOURCE_OVERLAP = "固定対象に同じ内容が重複しています"
ARTIFACT_TOO_LARGE = "固定対象が保存または分割取得の上限を超えています"
ARTIFACT_TEST_GRAPH_INVALID = (
    "テスト設計の参照関係を確認できません。元の設計を確認してください"
)
ARTIFACT_RETRY_CONFLICT = "同時操作が発生しました。同じ操作IDで再試行してください"
PRESERVATION_BUSY = "添付の保全処理が実行中です。しばらくして再試行してください"
PRESERVATION_CANCELLED = "この添付保全は取り消されています"
PRESERVATION_NOT_READY = "添付の保全が完了していません"
PRESERVATION_IMMUTABLE = "保全完了後の添付構成は変更・取消できません"
PRESERVATION_PLAN_CHANGED = (
    "選択した資料または添付が変更されています。構成を確認し直してください"
)
FIXED_APPROVAL_INVALID = "固定した承認対象または確認内容が一致しません"
LEGACY_REQUIREMENT_APPROVAL_CREATION_DISABLED = (
    "要件の新規承認は、要件定義書の「正式承認を依頼」から申請してください"
)
LEGACY_REQUIREMENT_REVIEW_CREATION_DISABLED = (
    "新しいレビューは、要件定義書または個別要件の「レビューを依頼」から作成してください"
)
FIXED_APPROVAL_MIGRATED = (
    "この申請は新方式へ移行済みです。承認履歴から移行先を確認してください"
)
FIXED_APPROVAL_TOO_LARGE = "承認・移行のデータが容量上限を超えています"
FIXED_APPROVAL_REASON_REQUIRED = "差し戻し・取消・例外には理由を入力してください"
FIXED_APPROVAL_CANDIDATE_INVALID = (
    "指定先はこの内容を判断する権限を持つ別の本人にしてください"
)
SHARED_FILE_UNAVAILABLE = "添付を取得できません。時間をおいてもう一度操作してください"
NOTIFICATION_EMAIL_UNAVAILABLE = (
    "この環境では、この通知先へのメール配信を有効にできません"
)
OBJECTIVE_REASON_REQUIRED = "参照文書の変更・解除理由を入力してください。"
OBJECTIVE_PROJECTION_UPGRADE = "目標を含む内容はv2で再プレビューしてください。"
PROJECT_SCHEDULE_RANGE_INVALID = "表示期間は開始日から最大12週間で指定してください。"
REQUIREMENT_DOCUMENT_CREATION_KEY_CONFLICT = (
    "同じ送信の内容が異なります。元の内容で作成結果を確認してください。"
)
REQUIREMENT_DOCUMENT_CREATION_TARGET_DELETED = (
    "作成済みの文書は削除されています。この送信では再作成しません。"
)
TASK_TYPE_NOT_FOUND = "タスク種別が見つかりません。"
TASK_TYPE_UNAVAILABLE = "この種別は選択できません。別の種別を選んでください。"
TASK_TYPE_NAME_EXISTS = "同じ名前の種別が既にあります。"
TASK_RETURN_REASON_REQUIRED = "差し戻し理由を入力してください。"
TASK_RETURN_CREATE_INVALID = "差し戻しは作成済みのタスクに理由を付けて行ってください。"
REQUIREMENT_WORKFLOW_INVALID_PARTICIPANT = (
    "現在の権限で対象を確認できる案件メンバーを選択してください。"
)
REQUIREMENT_WORKFLOW_DUPLICATE_ATTACHMENT = "同じ添付資料を重複して選択できません。"
REQUIREMENT_FORMAL_APPROVAL_PENDING = "この要件定義書には既に承認待ちの依頼があります。"
REQUIREMENT_FORMAL_APPROVAL_BLOCKED = "対応必須の指摘または未決事項を確認してください。"
REQUIREMENT_FORMAL_APPROVAL_REVIEW_REQUIRED = (
    "承認対象と同じ内容のレビューを完了してください。"
)
REQUIREMENT_FORMAL_APPROVAL_CLOSED = "この正式承認には既に判断が記録されています。"
REQUIREMENT_FORMAL_APPROVAL_INVALID_EXCEPTION = (
    "例外の対象、担当者、対応期限を確認してください。"
)

REQUIREMENT_REVIEW_CLOSED = "このレビューの回答は締め切られています。"
REQUIREMENT_REVIEW_THREAD_LIMIT = (
    "未解決の指摘が100件に達しています。解決してから追加してください。"
)
REQUIREMENT_REVIEW_BLOCKED = "修正依頼中の要件は確認済みにできません。"
REQUIREMENT_REVIEW_INCOMPLETE = "未確認の要件があります。確認してから提出してください。"
REQUIREMENT_REVIEW_INVALID_ANCHOR = "指定の位置と固定版の本文が一致しません。"
REQUIREMENT_REVIEW_CONCURRENT = "別の操作と競合しました。最新の状態を確認してください。"
