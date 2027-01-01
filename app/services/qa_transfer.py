"""Q&AのExcel・CSV出力とCSV取り込み（QA-009）。

出力は一覧と同じ絞り込みで全件を書き出す。ゲスト種別と招待ゲストの出力は顧客公開の
質問だけにし、関連項目の列を除く。取り込みは新規の質問だけを対象にし、プレビューでは
何も登録しない。確定時は同じ本文を検証し直し、1つのtransactionで登録する。
"""

import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import BadRequestError, ForbiddenError
from app.models.qa import QaCategory, QaItem, QaItemLink
from app.models.user import User, UserType
from app.repositories.comment_mention import CommentMentionRepository
from app.repositories.guest_name import mark_guest_names
from app.repositories.qa import QaListFilters, QaRepository
from app.schemas.qa import (
    QaImportCommit,
    QaImportCreated,
    QaImportPreview,
    QaImportResult,
    QaImportRow,
    QaItemCreate,
    QaItemRead,
    QaUserRead,
    QaVisibility,
)
from app.services.audit_log import AuditLogService
from app.services.body_image import without_body_images
from app.services.gantt_workbook import Sheet, _pack
from app.services.qa import QaService, is_guest
from app.services.qa_guest_notice import QaGuestAccess

EXPORT_LIMIT = 10_000
IMPORT_MAX_ROWS = 1_000
ZONE = ZoneInfo("Asia/Tokyo")
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"

COLUMNS = (
    "ID",
    "件名",
    "質問内容",
    "分類",
    "質問者",
    "回答者",
    "回答希望日",
    "ステータス",
    "回答内容",
    "回答日",
    "解決日",
    "公開範囲",
    "関連項目",
)
# xlsxの列幅（半角文字数）。日本語は1文字が約2幅。
COLUMN_WIDTHS = (9, 30, 50, 14, 14, 14, 12, 11, 50, 17, 17, 10, 24)
STATUS_LABELS = {
    "awaiting_answer": "回答待ち",
    "awaiting_confirmation": "確認待ち",
    "resolved": "解決済み",
    "withdrawn": "取り下げ",
}
VISIBILITY_LABELS = {"internal": "社内限定", "customer": "顧客公開"}
VISIBILITY_VALUES: dict[str, QaVisibility] = {
    "": "internal",
    "社内限定": "internal",
    "internal": "internal",
    "顧客公開": "customer",
    "customer": "customer",
}
KIND_LABELS = {
    "project": "案件",
    "requirement_document": "要件定義書",
    "requirement": "要件",
    "specification": "設計",
    "task": "タスク",
    "test_design": "テスト設計",
    "test_item": "テスト項目",
    "test_case": "テストケース",
    "document": "資料",
    "document_attachment": "資料の添付",
}
IMPORT_HEADERS = {
    "ID": "code",
    "件名": "title",
    "質問内容": "question",
    "分類": "category",
    "回答者": "answerer",
    "回答希望日": "due_date",
    "公開範囲": "visibility",
}
# 表計算ソフトが数式として解釈する先頭文字。出力時に「'」を付け、取り込み時に外す。
# 前にある空白・改行・制御文字は読み飛ばされ、全角の記号も数式になる場合がある。
FORMULA_PATTERN = re.compile(r"[\s\x00-\x1f]*[=+\-@＝＋－＠]|[\t\r\n]")
DATE_PATTERN = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")


@dataclass(frozen=True)
class QaExportFile:
    content: bytes
    media_type: str
    extension: str


def _local(value: datetime | None) -> str:
    return value.astimezone(ZONE).strftime("%Y-%m-%d %H:%M") if value else ""


def _guard(value: str) -> str:
    return f"'{value}" if FORMULA_PATTERN.match(value) else value


def _unguard(value: str) -> str:
    return value[1:] if value[:1] == "'" and FORMULA_PATTERN.match(value[1:]) else value


class QaExportService:
    """一覧の現在の絞り込み結果を、xlsxまたはCSV（UTF-8・BOM付き）で返す。"""

    def __init__(self) -> None:
        self.repository = QaRepository()
        self.qa = QaService()

    def export(
        self,
        db: Session,
        user: User,
        project_id: int,
        filters: QaListFilters,
        *,
        sort: str,
        file_format: str,
    ) -> QaExportFile:
        rows = self.rows(db, user, project_id, filters, sort=sort)
        if file_format == "csv":
            return QaExportFile(self._csv(rows), CSV_MEDIA_TYPE, "csv")
        return QaExportFile(self._xlsx(rows), XLSX_MEDIA_TYPE, "xlsx")

    def rows(
        self,
        db: Session,
        user: User,
        project_id: int,
        filters: QaListFilters,
        *,
        sort: str,
    ) -> list[list[str]]:
        """見出し行を含む表。ゲスト種別には顧客公開の質問だけを返し、関連項目を除く。"""
        guest = is_guest(user)
        if guest:
            filters = QaListFilters(**{**filters.__dict__, "customer_only": True})
        items, total = self.repository.page(
            db,
            project_id,
            filters,
            sort=sort,
            page=1,
            page_size=EXPORT_LIMIT,
            today=date.today(),
        )
        if total > EXPORT_LIMIT:
            raise BadRequestError(error_messages.QA_EXPORT_TOO_MANY)
        reads = self.qa.presenter.items(db, items, guest=guest)
        if guest:
            return [list(COLUMNS[:-1]), *(self._cells(read)[:-1] for read in reads)]
        links = self._links(db, user, project_id, items)
        return [
            list(COLUMNS),
            *(self._cells(read, links.get(read.id, [])) for read in reads),
        ]

    def _cells(self, read: QaItemRead, links: list[str] | None = None) -> list[str]:
        return [
            read.qa_code,
            read.title,
            read.question,
            read.category.name if read.category else "",
            read.asker.name if read.asker else "",
            read.answerer.name if read.answerer else "",
            read.due_date.isoformat() if read.due_date else "",
            STATUS_LABELS.get(read.status, read.status),
            read.answer or "",
            _local(read.answered_at),
            _local(read.resolved_at),
            VISIBILITY_LABELS.get(read.visibility, read.visibility),
            "\n".join(links or []),
        ]

    def _links(
        self, db: Session, user: User, project_id: int, items: list[QaItem]
    ) -> dict[int, list[str]]:
        """閲覧できる関連先だけを「種類 ID」で返す。詳細画面の関連と同じ照合を使う。"""
        if not items:
            return {}
        links = list(
            db.scalars(
                select(QaItemLink)
                .where(QaItemLink.qa_item_id.in_([item.id for item in items]))
                .order_by(QaItemLink.qa_item_id, QaItemLink.id)
            )
        )
        readable = self.qa._resolve(db, user, project_id, links)
        result: dict[int, list[str]] = defaultdict(list)
        for link in links:
            target = readable.get((link.target_kind, link.target_id))
            if target is not None:
                label = KIND_LABELS.get(link.target_kind, link.target_kind)
                result[link.qa_item_id].append(f"{label} {target.code or target.id}")
        return result

    def _xlsx(self, rows: list[list[str]]) -> bytes:
        columns = len(rows[0]) if rows else 0
        sheet = Sheet(
            widths=COLUMN_WIDTHS[:columns], freeze_header=True, auto_filter=True
        )
        for row in rows:
            sheet.row(list(row))
        return _pack({"Q&A": sheet})

    def _csv(self, rows: list[list[str]]) -> bytes:
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\r\n")
        for row in rows:
            writer.writerow([_guard(cell) for cell in row])
        return stream.getvalue().encode("utf-8-sig")


@dataclass
class _Context:
    categories: dict[str, int]
    members: list[User]
    participants: list[User]
    names: dict[int, str]
    can_manage: bool


class QaImportService:
    """CSVから新規の質問を登録する。プレビューは検証だけで、何も保存しない。"""

    def __init__(self) -> None:
        self.qa = QaService()
        self.audit = AuditLogService()

    def preview(
        self, db: Session, user: User, project_id: int, content: str
    ) -> QaImportPreview:
        rows = [row for row, _ in self._parse(db, user, project_id, content)]
        invalid = sum(1 for row in rows if row.errors)
        return QaImportPreview(
            rows=rows, total=len(rows), valid=len(rows) - invalid, invalid=invalid
        )

    def commit(
        self, db: Session, user: User, project_id: int, data: QaImportCommit
    ) -> QaImportResult:
        """``skip`` は誤りのない行だけ、``abort`` は誤りがなければ全件を登録する。"""
        parsed = self._parse(db, user, project_id, data.content)
        skipped = [row for row, create in parsed if create is None]
        if skipped and data.on_error == "abort":
            raise BadRequestError(error_messages.QA_IMPORT_ABORTED)
        created: list[QaImportCreated] = []
        for row, create in parsed:
            if create is None:
                continue
            item = self.qa.create(db, user, project_id, create, commit=False)
            created.append(
                QaImportCreated(line=row.line, id=item.id, qa_code=item.qa_code)
            )
        if not created:
            raise BadRequestError(error_messages.QA_IMPORT_NOTHING)
        self.audit.record(
            db,
            event_type="qa_item.imported",
            actor_user_id=user.id,
            project_id=project_id,
            resource_type="project",
            resource_id=project_id,
            metadata={"created": len(created), "skipped": len(skipped)},
            commit=False,
        )
        db.commit()
        return QaImportResult(created=created, skipped=skipped)

    # ---- 読み取りと検証 ----

    def _parse(
        self, db: Session, user: User, project_id: int, content: str
    ) -> list[tuple[QaImportRow, QaItemCreate | None]]:
        if is_guest(user):
            raise ForbiddenError(error_messages.QA_IMPORT_GUEST_FORBIDDEN)
        if "\x00" in content:
            # UTF-16などのCSVを別の文字コードで読むと混ざり、DBにも保存できない。
            raise BadRequestError(error_messages.QA_IMPORT_INVALID)
        reader = csv.reader(io.StringIO(content.removeprefix("\ufeff"), newline=""))
        try:
            header = next(reader, None)
            if header is None:
                raise BadRequestError(error_messages.QA_IMPORT_EMPTY)
            positions: dict[str, int] = {}
            for index, name in enumerate(header):
                key = IMPORT_HEADERS.get(name.strip())
                if key is not None:
                    positions.setdefault(key, index)
            if "title" not in positions:
                raise BadRequestError(error_messages.QA_IMPORT_TITLE_COLUMN_REQUIRED)
            records: list[tuple[int, list[str]]] = []
            for line, record in enumerate(reader, 2):
                if not any(cell.strip() for cell in record):
                    continue
                if len(records) >= IMPORT_MAX_ROWS:
                    raise BadRequestError(error_messages.QA_IMPORT_TOO_MANY)
                records.append((line, record))
        except csv.Error as exc:
            raise BadRequestError(error_messages.QA_IMPORT_INVALID) from exc
        if not records:
            raise BadRequestError(error_messages.QA_IMPORT_EMPTY)
        context = self._context(db, user, project_id)
        return [self._row(context, positions, line, record) for line, record in records]

    def _context(self, db: Session, user: User, project_id: int) -> _Context:
        categories = {
            category.name: category.id
            for category in db.scalars(
                select(QaCategory).where(
                    QaCategory.project_id == project_id,
                    QaCategory.deleted_at.is_(None),
                )
            )
        }
        members = (
            CommentMentionRepository()
            .eligible_users(db, project_id, "qa:read")
            .order_by(User.id)
            .all()
        )
        guest_ids = [row.id for row in QaGuestAccess().answerers(db, project_id)]
        participants = (
            list(db.scalars(select(User).where(User.id.in_(guest_ids))))
            if guest_ids
            else []
        )
        return _Context(
            categories=categories,
            members=members,
            participants=participants,
            names=mark_guest_names(
                db, project_id, {u.id: u.name for u in [*members, *participants]}
            ),
            can_manage=self.qa.can_manage(db, user, project_id),
        )

    def _row(
        self,
        context: _Context,
        positions: dict[str, int],
        line: int,
        record: list[str],
    ) -> tuple[QaImportRow, QaItemCreate | None]:
        def cell(key: str) -> str:
            index = positions.get(key)
            if index is None or index >= len(record):
                return ""
            return _unguard(record[index].strip())

        errors: list[str] = []
        if cell("code"):
            errors.append(error_messages.QA_IMPORT_EXISTING_ROW)
        title = cell("title")
        if not title:
            errors.append(error_messages.QA_IMPORT_TITLE_REQUIRED)
        elif len(title) > 255:
            errors.append(error_messages.QA_IMPORT_TITLE_TOO_LONG)
        question = cell("question")
        if len(question) > 20000:
            errors.append(error_messages.QA_IMPORT_QUESTION_TOO_LONG)

        visibility = VISIBILITY_VALUES.get(cell("visibility"))
        if visibility is None:
            errors.append(error_messages.QA_IMPORT_VISIBILITY_INVALID)
            visibility = "internal"
        elif visibility == "customer" and not context.can_manage:
            errors.append(error_messages.QA_VISIBILITY_FORBIDDEN)

        category_name = cell("category") or None
        category_id = None
        if category_name is not None:
            category_id = context.categories.get(category_name)
            if category_id is None:
                errors.append(
                    error_messages.QA_IMPORT_CATEGORY_NOT_FOUND.format(
                        name=category_name
                    )
                )

        due_date = None
        if due_text := cell("due_date"):
            due_date = self._date(due_text)
            if due_date is None:
                errors.append(error_messages.QA_IMPORT_DUE_DATE_INVALID)

        answerer = None
        if answerer_text := cell("answerer"):
            answerer, error = self._answerer(context, answerer_text, visibility)
            if error:
                errors.append(error)

        row = QaImportRow(
            line=line,
            title=title,
            question=question,
            category=category_name,
            answerer=QaUserRead(id=answerer.id, name=context.names[answerer.id])
            if answerer
            else None,
            due_date=due_date,
            visibility=visibility,
            errors=errors,
        )
        if errors:
            return row, None
        return row, QaItemCreate(
            title=title,
            # 出力した案件の画像は、取り込み先の本文から参照できない。
            question=without_body_images(question, "出力元のQ&A"),
            answerer_id=answerer.id if answerer else None,
            due_date=due_date,
            category_id=category_id,
            visibility=visibility,
        )

    def _date(self, value: str) -> date | None:
        match = DATE_PATTERN.match(value)
        if match is None:
            return None
        try:
            return date(*(int(part) for part in match.groups()))
        except ValueError:
            return None

    def _answerer(
        self, context: _Context, value: str, visibility: str
    ) -> tuple[User | None, str | None]:
        """メールアドレス（大文字小文字を区別しない）か氏名の完全一致で探す。

        社内限定の質問では社内ユーザーだけ、顧客公開の質問では参加中の招待ゲストも候補にする。
        """
        everyone = {user.id: user for user in [*context.members, *context.participants]}
        pool = [
            user
            for user in everyone.values()
            if visibility == "customer" or user.user_type == UserType.INTERNAL
        ]
        lowered = value.lower()

        def find(users: list[User]) -> list[User]:
            by_email = [user for user in users if (user.email or "").lower() == lowered]
            # 書き出した一覧も取り込めるよう、ゲストの印が付いた氏名も受け付ける。
            return by_email or [
                user for user in users if value in (user.name, context.names[user.id])
            ]

        matches = find(pool)
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, error_messages.QA_IMPORT_ANSWERER_AMBIGUOUS.format(name=value)
        if find(list(everyone.values())):
            return None, error_messages.QA_IMPORT_ANSWERER_GUEST
        return None, error_messages.QA_IMPORT_ANSWERER_NOT_FOUND.format(name=value)
