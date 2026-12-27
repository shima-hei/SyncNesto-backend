"""実行履歴に属する非公開エビデンスを管理する。"""

from datetime import datetime, timezone
from pathlib import PurePath
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.test_design import TestEvidence, TestExecution
from app.repositories.test_collaboration import TestCollaborationRepository
from app.schemas.file_upload import FileUploadPlan, FileUploadRequest
from app.schemas.test_collaboration import TestEvidenceRead, TestExecutionRead
from app.services.audit_log import AuditLogService
from app.services.file_upload import FileUploadService
from app.services.storage import StorageService
from app.services.test_design import TestDesignService
from app.services.test_design_cases import build_executor_profiles

ALLOWED_TYPES = {
    "image/png": (".png", b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": (".jpg", b"\xff\xd8\xff"),
    "image/webp": (".webp", b"RIFF"),
    "application/pdf": (".pdf", b"%PDF-"),
    "text/plain": (".txt", None),
    "application/json": (".json", None),
    "application/zip": (".zip", b"PK\x03\x04"),
}
MAX_BYTES = 20 * 1024 * 1024
MAX_FILES_PER_EXECUTION = 20


class TestEvidenceService:
    """ケース・実行の所属を確認してファイルを操作する。"""

    def __init__(self, storage: StorageService | None = None) -> None:
        """RepositoryとS3操作を初期化する。"""
        self.repository = TestCollaborationRepository()
        self.designs = TestDesignService()
        self.storage = storage or StorageService()

    def _case_execution(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID | None = None,
    ) -> tuple[object, TestExecution | None]:
        """プロジェクト内のケースと任意の実行を検証する。"""
        self.designs.get(db, project_id, design_id)
        case = self.repository.case(db, design_id, case_id)
        if case is None:
            raise NotFoundError()
        execution = (
            self.repository.execution(db, case_id, execution_id)
            if execution_id
            else None
        )
        if execution_id and execution is None:
            raise NotFoundError()
        return case, execution

    def list_executions(
        self, db: Session, project_id: int, design_id: int, case_id: UUID
    ) -> list[TestExecutionRead]:
        """実行履歴と証跡件数を返す。"""
        self._case_execution(db, project_id, design_id, case_id)
        rows = self.repository.executions_with_counts(db, case_id)
        executors = build_executor_profiles(db, (row.executed_by for row, _ in rows))
        responses = []
        for row, evidence_count in rows:
            executor = executors.get(row.executed_by)
            responses.append(
                TestExecutionRead(
                    id=row.id,
                    case_id=row.case_id,
                    run_number=row.run_number,
                    design_version_at_execution=row.design_version_at_execution,
                    status=row.status,
                    actual_result=row.actual_result,
                    notes=row.notes,
                    source=row.source,
                    executed_by=row.executed_by,
                    executed_by_name=executor.name if executor is not None else None,
                    executed_by_avatar_url=(
                        executor.avatar_url if executor is not None else None
                    ),
                    executed_at=row.executed_at,
                    evidence_count=evidence_count,
                )
            )
        return responses

    def list_evidence(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
    ) -> list[TestEvidenceRead]:
        """指定実行の証跡一覧を返す。"""
        self._case_execution(db, project_id, design_id, case_id, execution_id)
        rows = self.repository.evidence(db, execution_id)
        names = self.repository.user_names(db, {row.uploaded_by for row in rows})
        return [
            TestEvidenceRead.model_validate(row).model_copy(
                update={"uploaded_by_name": names.get(row.uploaded_by)}
            )
            for row in rows
        ]

    def _validate_metadata(
        self, filename: str, content_type: str, byte_size: int
    ) -> tuple[str, str]:
        """送信前に証跡用の形式、容量、ファイル名を検証する。"""
        filename = PurePath(filename.replace("\\", "/")).name.strip()
        if (
            not filename
            or len(filename) > 255
            or byte_size <= 0
            or byte_size > MAX_BYTES
        ):
            raise BadRequestError("エビデンスの名前またはサイズが不正です")
        spec = ALLOWED_TYPES.get(content_type)
        if spec is None:
            raise BadRequestError("このファイル形式は添付できません")
        extension, _ = spec
        if not filename.lower().endswith(
            (extension, ".jpeg" if extension == ".jpg" else extension)
        ):
            raise BadRequestError("ファイル名と形式が一致しません")
        return filename, extension

    def _validate_file(
        self, filename: str, content_type: str, content: bytes
    ) -> tuple[str, str]:
        """メタデータと実際の証跡内容を検証する。"""
        filename, extension = self._validate_metadata(
            filename, content_type, len(content)
        )
        _, signature = ALLOWED_TYPES[content_type]
        if signature and not content.startswith(signature):
            raise BadRequestError("ファイル内容と形式が一致しません")
        if content_type == "image/webp" and content[8:12] != b"WEBP":
            raise BadRequestError("ファイル内容と形式が一致しません")
        if content_type in ("text/plain", "application/json"):
            try:
                content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise BadRequestError("テキストはUTF-8で保存してください") from exc
        return filename, extension

    def plan_upload(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
        data: FileUploadRequest,
        actor_id: int,
    ) -> FileUploadPlan:
        """所属と件数を確認して環境ごとの送信方式を返す。"""
        self._case_execution(db, project_id, design_id, case_id, execution_id)
        self._validate_metadata(data.filename, data.content_type, data.byte_size)
        if len(self.repository.evidence(db, execution_id)) >= MAX_FILES_PER_EXECUTION:
            raise BadRequestError("1回の実行に添付できるファイルは20件までです")
        return FileUploadService(self.storage.for_session(db)).plan(
            data,
            user_id=actor_id,
            scope=f"evidence:{project_id}:{design_id}:{case_id}:{execution_id}",
        )

    def complete_upload(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
        token: str,
        actor_id: int,
    ) -> TestEvidenceRead:
        """一時ファイルを検証し、再上書きできない保存先へ登録する。"""
        self._case_execution(db, project_id, design_id, case_id, execution_id)
        storage = self.storage.for_session(db)
        uploads = FileUploadService(storage)
        upload_id, data, key = uploads.verify(
            token,
            user_id=actor_id,
            scope=f"evidence:{project_id}:{design_id}:{case_id}:{execution_id}",
        )
        self.repository.lock_execution(db, execution_id)
        existing = self.repository.evidence_upload(db, upload_id)
        if existing is not None:
            if existing.deleted_at is not None:
                raise NotFoundError()
            names = self.repository.user_names(db, {existing.uploaded_by})
            return TestEvidenceRead.model_validate(existing).model_copy(
                update={"uploaded_by_name": names.get(existing.uploaded_by)}
            )
        self._validate_metadata(data.filename, data.content_type, data.byte_size)
        try:
            content = storage.read_uploaded_object(
                key=key, content_type=data.content_type, byte_size=data.byte_size
            )
            return self.upload(
                db,
                project_id,
                design_id,
                case_id,
                execution_id,
                data.filename,
                data.content_type,
                content,
                actor_id,
                evidence_id=upload_id,
            )
        finally:
            uploads.discard(key)

    def upload(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
        filename: str,
        content_type: str,
        content: bytes,
        actor_id: int,
        *,
        evidence_id: UUID | None = None,
    ) -> TestEvidenceRead:
        """実行に対して検証済みファイルを登録する。"""
        self._case_execution(db, project_id, design_id, case_id, execution_id)
        self.repository.lock_execution(db, execution_id)
        existing = self.repository.evidence(db, execution_id)
        if len(existing) >= MAX_FILES_PER_EXECUTION:
            raise BadRequestError("1回の実行に添付できるファイルは20件までです")
        filename, extension = self._validate_file(filename, content_type, content)
        evidence_id = evidence_id or uuid4()
        storage = self.storage.for_session(db)
        key = storage.object_key(
            f"projects/{project_id}/test-cases/{case_id}/executions/"
            f"{execution_id}/{evidence_id}{extension}"
        )
        storage.upload_private_object(
            key=key, content=content, content_type=content_type
        )
        evidence = TestEvidence(
            id=evidence_id,
            execution_id=execution_id,
            storage_key=key,
            filename=filename,
            content_type=content_type,
            byte_size=len(content),
            uploaded_by=actor_id,
        )
        db.add(evidence)
        try:
            db.commit()
        except Exception:
            db.rollback()
            self.storage.delete_object(key)
            raise
        names = self.repository.user_names(db, {actor_id})
        return TestEvidenceRead.model_validate(evidence).model_copy(
            update={"uploaded_by_name": names.get(actor_id)}
        )

    def get_evidence(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
        evidence_id: UUID,
    ) -> TestEvidence:
        """所属と有効性を確認して証跡を取得する。"""
        self._case_execution(db, project_id, design_id, case_id, execution_id)
        evidence = self.repository.evidence_by_id(db, execution_id, evidence_id)
        if evidence is None:
            raise NotFoundError()
        return evidence

    def download_url(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
        evidence_id: UUID,
    ) -> str:
        """認可済み証跡の短期URLを返す。"""
        evidence = self.get_evidence(
            db, project_id, design_id, case_id, execution_id, evidence_id
        )
        return self.storage.for_session(db).private_object_url(evidence.storage_key)

    def delete(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        execution_id: UUID,
        evidence_id: UUID,
        actor_id: int,
    ) -> None:
        """明示的な削除要求で証跡を論理削除し、操作者を記録する。"""
        evidence = self.get_evidence(
            db, project_id, design_id, case_id, execution_id, evidence_id
        )
        evidence.deleted_at = datetime.now(timezone.utc)
        AuditLogService().record(
            db,
            event_type="test_evidence.deleted",
            actor_user_id=actor_id,
            project_id=project_id,
            resource_type="test_design",
            resource_id=design_id,
            metadata={
                "case_id": str(case_id),
                "execution_id": str(execution_id),
                "evidence_id": str(evidence_id),
                "uploaded_by": evidence.uploaded_by,
            },
            commit=False,
        )
        db.commit()
