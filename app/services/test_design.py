"""設計書の原子的保存、競合制御、ケースの独立管理。"""

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import get_args
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import error_messages
from app.core.exceptions import (
    AppError,
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    VersionConflictError,
)
from app.db.demo_scope import lock_active_demo
from app.db.read_cache import read_cache
from app.models.test_design import TestCase, TestDesign, TestExecution
from app.models.user import User
from app.repositories.project import ProjectRepository
from app.repositories.test_collaboration import TestCollaborationRepository
from app.repositories.test_design import SelectionChanges, TestDesignRepository
from app.schemas.test_design import (
    EntityInput,
    ExpectedSelectionPatch,
    ExpectedSelectionResult,
    TestCaseRead,
    TestCaseUpdate,
    TestDesignBulkRename,
    TestDesignBulkRenameResult,
    TestDesignCreate,
    TestDesignNameRead,
    TestDesignRead,
    TestDesignRenameFailure,
    TestDesignSummary,
    TestDesignUpdate,
)
from app.services.audit_log import AuditLogService
from app.services.authorization import AuthorizationService
from app.services.body_image import retain_body_images
from app.services.conflict import (
    raise_duplicate_after_rollback,
    raise_if_version_conflict,
)
from app.services.test_design_cases import (
    case_key,
    case_sources,
    case_targets,
    check_sources_size,
    present_case,
    source_hash,
    source_without_item_code,
    target_sources,
)


def _selection_changes(
    previous: Sequence[EntityInput], current: Sequence[EntityInput]
) -> SelectionChanges:
    """順序はpositionで比較し、変更のない選択は書き戻さない。"""
    removed = {row.id: row for row in previous}
    inserts = []
    for row in current:
        if removed.get(row.id) == row:
            del removed[row.id]
        else:
            inserts.append(row.model_dump())
    return SelectionChanges(
        remove=list(removed),
        replace_all=len(removed) == len(previous),
        insert=inserts,
    )


class TestDesignService:
    """所属確認とトランザクション境界を管理する。"""

    def __init__(self) -> None:
        """Repositoryを初期化する。"""
        self.repository = TestDesignRepository()

    def require_project(self, db: Session, project_id: int) -> None:
        """削除済みプロジェクトを除外する。"""
        if ProjectRepository().get_by_id(db, project_id) is None:
            raise NotFoundError()

    def get(
        self, db: Session, project_id: int, design_id: int, *, lock: bool = False
    ) -> TestDesign:
        """プロジェクト所属を検証して設計を返す。"""
        self.require_project(db, project_id)
        design = self.repository.get(db, project_id, design_id, lock=lock)
        if design is None:
            raise NotFoundError()
        return design

    def read(self, db: Session, design: TestDesign) -> TestDesignRead:
        """構造化データをAPI形式へ変換する。"""
        return TestDesignRead(
            **TestDesignSummary.model_validate(design).model_dump(),
            **self.repository.graph(db, design.id),
        )

    def _locked_case_design(self, db: Session, design: TestDesign) -> TestDesignRead:
        """ロック済みの設計からケースの生成・影響判定に使う情報だけを取得する。"""
        return TestDesignRead(
            **TestDesignSummary.model_validate(design).model_dump(),
            **self.repository.graph(db, design.id, cases_only=True),
        )

    def list_designs(self, db: Session, project_id: int) -> list[TestDesignSummary]:
        """プロジェクト内の一覧を返す。"""
        self.require_project(db, project_id)
        counts = self.repository.design_counts(db, project_id)
        return self._summaries(self.repository.list_designs(db, project_id), counts)

    def page_designs(
        self, db: Session, project_id: int, offset: int, limit: int
    ) -> tuple[list[TestDesignSummary], int]:
        """指定されたページの設計だけを取得し、項目と組み合わせ数を集計する。"""
        self.require_project(db, project_id)
        total = self.repository.count_designs(db, project_id)
        if offset >= total:
            return [], total
        rows = self.repository.list_designs(db, project_id, offset=offset, limit=limit)
        counts = self.repository.design_counts(db, project_id, [row.id for row in rows])
        return self._summaries(rows, counts), total

    @staticmethod
    def _summaries(
        rows: list[TestDesign], counts: dict[int, tuple[int, int]]
    ) -> list[TestDesignSummary]:
        """設計一覧の表示項目を既存APIと揃える。"""
        return [
            TestDesignSummary.model_validate(row).model_copy(
                update={
                    "item_count": counts.get(row.id, (0, 0))[0],
                    "expanded_case_count": counts.get(row.id, (0, 0))[1],
                }
            )
            for row in rows
        ]

    def page_component(
        self, db: Session, design: TestDesign, component: str, offset: int, limit: int
    ) -> tuple[list[dict], int]:
        """取得ページを既存の構成要素の項目スキーマで検証・変換する。"""
        rows, total = self.repository.page_entities(
            db, design.id, component, offset, limit
        )
        (schema,) = get_args(TestDesignUpdate.model_fields[component].annotation)
        return [
            schema.model_validate(row).model_dump(mode="json") for row in rows
        ], total

    def audit(
        self,
        db: Session,
        design: TestDesign,
        actor_id: int,
        action: str,
        *,
        commit: bool = True,
    ) -> None:
        """入力本文を含めず重要操作を記録する。"""
        AuditLogService().record(
            db,
            event_type=f"test_design.{action}",
            actor_user_id=actor_id,
            project_id=design.project_id,
            resource_type="test_design",
            resource_id=design.id,
            commit=commit,
            defer_flush=not commit,
        )

    def create(
        self, db: Session, project_id: int, data: TestDesignCreate, actor_id: int
    ) -> TestDesignRead:
        """空の設計書を作成する。"""
        self.require_project(db, project_id)
        retain_body_images(db, project_id, "test_design", actor_id, data.description)
        design = TestDesign(
            project_id=project_id,
            created_by=actor_id,
            updated_by=actor_id,
            **data.model_dump(),
        )
        db.add(design)
        db.commit()
        self.audit(db, design, actor_id, "created")
        return self.read(db, design)

    def check_version(self, db: Session, design: TestDesign, version: int) -> None:
        """最新の設計全体を伴う競合エラーを返す。"""
        if design.version != version:
            raise_if_version_conflict(
                current_version=design.version,
                requested_version=version,
                current=self.read(db, design).model_dump(mode="json"),
            )

    def _lock_for_edit(
        self, db: Session, project_id: int, design_id: int, user: User
    ) -> TestDesign:
        """待機中の権限変更を考慮し、設計書ロック後にも権限を確認する。"""
        authorization = AuthorizationService()
        if db.info.get("demo_id") is not None:
            lock_active_demo(db)
        design = self.get(db, project_id, design_id, lock=True)
        session = db.info["auth_session"]
        db.refresh(session)
        db.refresh(user)
        now = datetime.now(timezone.utc)
        with read_cache(db):
            if (
                session.revoked_at is not None
                or session.user_id != user.id
                or min(session.expires_at, session.absolute_expires_at) <= now
                or not user.is_active
                or user.deleted_at is not None
                or user.password_change_required
                or not all(
                    authorization.has_project_permission(
                        db,
                        user=user,
                        project_id=project_id,
                        permission_code=code,
                    )
                    for code in ("test_plan:read", "test_plan:update")
                )
            ):
                raise ForbiddenError()
        return design

    def bulk_rename(
        self, db: Session, project_id: int, data: TestDesignBulkRename, user: User
    ) -> TestDesignBulkRenameResult:
        """1行ずつロック・権限・版を確認し、確定後にだけ次へ進む。"""
        result = TestDesignBulkRenameResult(project_id=project_id, saved=[])
        for change in data.changes:
            try:
                design = self._lock_for_edit(db, project_id, change.id, user)
                raise_if_version_conflict(
                    current_version=design.version,
                    requested_version=change.version,
                    current=lambda: TestDesignNameRead.model_validate(
                        design
                    ).model_dump(),
                )
                original = self._locked_case_design(db, design)
                retain_body_images(
                    db, project_id, "test_design", user.id, design.description
                )
                design.name = change.name
                design.version += 1
                design.updated_by = user.id
                self._sync_cases(db, original)
                self.audit(db, design, user.id, "updated", commit=False)
                saved = TestDesignNameRead.model_validate(design)
                db.commit()
                result.saved.append(saved)
            except (AppError, IntegrityError) as exc:
                db.rollback()
                error = exc if isinstance(exc, AppError) else BadRequestError()
                result.failed = TestDesignRenameFailure(
                    id=change.id,
                    code=error.code,
                    message=error.message,
                    current=TestDesignNameRead.model_validate(exc.current)
                    if isinstance(exc, VersionConflictError)
                    else None,
                )
                break
        return result

    def patch_expected_selections(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        data: ExpectedSelectionPatch,
        user: User,
    ) -> ExpectedSelectionResult:
        """期待値の選択・設計版・生成ケース・監査を一緒に確定する。"""
        design = self._lock_for_edit(db, project_id, design_id, user)
        self.check_version(db, design, data.version)
        current = self.repository.expected_selections(db, design.id)
        removed = set(data.remove_ids)
        if not removed.issubset(row.id for row in current):
            raise BadRequestError(error_messages.TEST_DESIGN_INVALID_ID)
        changed_patterns = {row.pattern_id for row in current if row.id in removed}
        changed_patterns.update(row.pattern_id for row in data.add)
        if len(current) - len(removed) + len(data.add) > 10000:
            raise BadRequestError(error_messages.TEST_DESIGN_SELECTION_LIMIT)
        if data.add:
            patterns, expected = self.repository.selection_tables(
                db,
                design.id,
                {row.pattern_id for row in data.add},
                {row.expected_value_id for row in data.add},
            )
            if any(
                row.pattern_id not in patterns
                or row.expected_value_id not in expected
                or patterns[row.pattern_id] != expected[row.expected_value_id]
                for row in data.add
            ):
                raise BadRequestError(error_messages.TEST_DESIGN_INVALID_ID)
        try:
            self.repository.apply_expected_selections(
                db,
                design.id,
                SelectionChanges(
                    remove=data.remove_ids,
                    replace_all=False,
                    insert=[row.model_dump() for row in data.add],
                ),
            )
            design.version += 1
            design.updated_by = user.id
            db.flush()
            self._sync_selection_cases(db, design, changed_patterns)
            self.audit(db, design, user.id, "updated", commit=False)
            result = ExpectedSelectionResult.model_validate(
                {
                    "id": design.id,
                    "project_id": project_id,
                    "version": design.version,
                    "updated_at": design.updated_at,
                    "expected_selections": self.repository.expected_selections(
                        db, design.id
                    ),
                }
            )
            db.commit()
        except IntegrityError as exc:
            raise_duplicate_after_rollback(
                db, error_messages.TEST_DESIGN_INVALID_ID, exc
            )
        return result

    def update(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        data: TestDesignUpdate,
        actor_id: int,
    ) -> TestDesignRead:
        """ロック後にversionを検証し、一括編集を原子的に保存する。"""
        design = self.get(db, project_id, design_id, lock=True)
        self.check_version(db, design, data.version)
        old = self.read(db, design)
        old_links = {row.id: (row.item_id, row.pattern_id) for row in old.links}
        if any(
            row.id in old_links and old_links[row.id] != (row.item_id, row.pattern_id)
            for row in data.links
        ):
            raise BadRequestError(error_messages.TEST_DESIGN_LINK_IMMUTABLE)
        try:
            retain_body_images(
                db, project_id, "test_design", actor_id, data.description
            )
            rename_only = old.name != data.name and all(
                getattr(old, field) == getattr(data, field)
                for field in TestDesignUpdate.model_fields
                if field != "name"
            )
            if not rename_only:
                selections = {
                    "values": _selection_changes(old.values, data.values),
                    "expected_selections": _selection_changes(
                        old.expected_selections, data.expected_selections
                    ),
                }
                self.repository.replace_graph(
                    db,
                    design.id,
                    data.model_dump(exclude=set(selections)),
                    selections=selections,
                )
            design.name = data.name
            design.description = data.description
            design.version += 1
            design.updated_by = actor_id
            db.flush()
            # 名称変更でも未生成ケースは補完する。構造はロック後の取得結果を使う。
            self._sync_cases(
                db, old if rename_only else self._locked_case_design(db, design)
            )
            db.commit()
        except IntegrityError as exc:
            raise_duplicate_after_rollback(
                db, error_messages.TEST_DESIGN_INVALID_ID, exc
            )
        self.audit(db, design, actor_id, "updated")
        return self.read(db, design)

    def _sync_selection_cases(
        self, db: Session, design: TestDesign, changed_patterns: set[UUID]
    ) -> None:
        """設計書のロック中に、選択が変わった組み合わせの全項目を同期する。"""
        partial = TestDesignRead(
            **TestDesignSummary.model_validate(design).model_dump(),
            **self.repository.graph(
                db, design.id, cases_only=True, value_patterns=changed_patterns
            ),
        )
        targets = case_targets(partial)
        if not targets:
            return
        existing = self.repository.case_ids(db, design.id)
        if any(key not in existing for key, _, _ in targets):
            # 旧データの未生成ケースには他の組み合わせの因子値と生成順も必要。
            self._sync_cases(db, self._locked_case_design(db, design))
            return
        affected = [
            target
            for target in targets
            if target[2] is not None and target[2].id in changed_patterns
        ]
        if affected:
            sources = target_sources(partial, affected)
            cases = self.repository.cases(
                db, design.id, ids={existing[key] for key in sources}
            )
            self._apply_case_sources(db, design.id, sources, cases)

    def _sync_cases(self, db: Session, design: TestDesignRead) -> None:
        """保存した設計をケースへ反映し、実行情報と変更影響の基準は保持する。"""
        sources = case_sources(design)
        cases = self.repository.cases(db, design.id)
        self._apply_case_sources(db, design.id, sources, cases)

    def _apply_case_sources(
        self,
        db: Session,
        design_id: int,
        sources: dict[str, dict],
        cases: list[TestCase],
    ) -> None:
        """実行結果と前回確認済みの内容を維持し、差があるケースだけを更新する。"""
        check_sources_size(sources)
        existing = {case_key(row): row for row in cases}
        for position, (key, source) in enumerate(sources.items()):
            row = existing.get(key)
            if row is None:
                db.add(
                    TestCase(
                        design_id=design_id,
                        source_key=key,
                        source=source,
                        acknowledged_source=source,
                        source_hash=source_hash(source),
                        position=len(cases) + position,
                    )
                )
            elif row.source != source:
                was_acknowledged = source_hash(row.source) == row.source_hash
                if row.acknowledged_source is None and was_acknowledged:
                    # 旧ケースでも、この更新前なら確認済みの内容を復元できる。
                    row.acknowledged_source = row.source
                if was_acknowledged and source_without_item_code(
                    row.source
                ) == source_without_item_code(source):
                    row.source_hash = source_hash(source)
                    row.acknowledged_source = source
                row.source = source
                row.version += 1

    def delete(
        self, db: Session, project_id: int, design_id: int, version: int, actor_id: int
    ) -> None:
        """設計書を一覧から除外し、ケースと議論の履歴は保持する。"""
        design = self.get(db, project_id, design_id, lock=True)
        self.check_version(db, design, version)
        design.deleted_at = datetime.now(timezone.utc)
        design.updated_by = actor_id
        design.version += 1
        db.commit()
        self.audit(db, design, actor_id, "deleted")

    def list_cases(
        self, db: Session, project_id: int, design_id: int
    ) -> list[TestCaseRead]:
        """変更影響付きのケース一覧を返す。"""
        design = self.get(db, project_id, design_id)
        sources = case_sources(self.read(db, design))
        cases = self.repository.cases(db, design_id)
        names = self.repository.executor_names(
            db, {row.executed_by for row in cases if row.executed_by is not None}
        )
        return [
            present_case(
                row,
                sources,
                names.get(row.executed_by) if row.executed_by is not None else None,
            )
            for row in cases
        ]

    def generate(
        self, db: Session, project_id: int, design_id: int, version: int, actor_id: int
    ) -> list[TestCaseRead]:
        """有効な紐付けから未生成ケースだけを追加する。"""
        design = self.get(db, project_id, design_id, lock=True)
        self.check_version(db, design, version)
        sources = case_sources(self.read(db, design))
        check_sources_size(sources)
        cases = self.repository.cases(db, design_id)
        existing = {case_key(row) for row in cases}
        for link_id, source in sources.items():
            if link_id not in existing:
                case = TestCase(
                    design_id=design_id,
                    source_key=link_id,
                    source=source,
                    acknowledged_source=source,
                    source_hash=source_hash(source),
                    position=len(cases),
                )
                db.add(case)
                cases.append(case)
        db.commit()
        self.audit(db, design, actor_id, "cases_generated")
        names = self.repository.executor_names(
            db, {row.executed_by for row in cases if row.executed_by is not None}
        )
        return [
            present_case(
                row,
                sources,
                names.get(row.executed_by) if row.executed_by is not None else None,
            )
            for row in cases
        ]

    def update_case(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        data: TestCaseUpdate,
        actor_id: int,
    ) -> TestCaseRead:
        """元の設計を変更せず個別の結果を保存する。"""
        design = self.get(db, project_id, design_id, lock=True)
        case = self.repository.case(db, design_id, case_id)
        if case is None:
            raise NotFoundError()
        sources = case_sources(
            self._locked_case_design(db, design), only_key=case_key(case)
        )

        def current() -> dict[str, object]:
            """競合時のみ更新前の実行者名を取得する。"""
            executor_id = case.executed_by
            name = (
                self.repository.executor_names(db, {executor_id}).get(executor_id)
                if executor_id is not None
                else None
            )
            return present_case(case, sources, name).model_dump(mode="json")

        raise_if_version_conflict(
            current_version=case.version,
            requested_version=data.version,
            current=current,
        )
        case.status, case.actual_result, case.notes = (
            data.status,
            data.actual_result,
            data.notes,
        )
        case.executed_by = actor_id
        case.executed_at = datetime.now(timezone.utc)
        latest_run = TestCollaborationRepository().latest_run_number(db, case.id)
        db.add(
            TestExecution(
                case_id=case.id,
                run_number=latest_run + 1,
                design_version_at_execution=design.version,
                status=data.status,
                actual_result=data.actual_result,
                notes=data.notes,
                source=case.source,
                executed_by=actor_id,
                executed_at=case.executed_at,
            )
        )
        case.version += 1
        db.commit()
        self.audit(db, design, actor_id, "case_updated")
        names = self.repository.executor_names(db, {actor_id})
        return present_case(case, sources, names.get(actor_id))

    def refresh_case(
        self,
        db: Session,
        project_id: int,
        design_id: int,
        case_id: UUID,
        version: int,
        actor_id: int,
    ) -> TestCaseRead:
        """明示操作でケースの設計内容を更新し、既存結果は保持する。"""
        design = self.get(db, project_id, design_id, lock=True)
        case = self.repository.case(db, design_id, case_id)
        if case is None:
            raise NotFoundError()
        key = case_key(case)
        sources = case_sources(self.read(db, design), only_key=key)
        executor_names = self.repository.executor_names(
            db, {case.executed_by} if case.executed_by is not None else set()
        )
        raise_if_version_conflict(
            current_version=case.version,
            requested_version=version,
            current=present_case(
                case,
                sources,
                executor_names.get(case.executed_by)
                if case.executed_by is not None
                else None,
            ).model_dump(mode="json"),
        )
        if key not in sources:
            raise BadRequestError(error_messages.TEST_DESIGN_SOURCE_INACTIVE)
        case.source = sources[key]
        case.acknowledged_source = case.source
        case.source_hash = source_hash(case.source)
        case.version += 1
        db.commit()
        self.audit(db, design, actor_id, "case_refreshed")
        return present_case(
            case,
            sources,
            executor_names.get(case.executed_by)
            if case.executed_by is not None
            else None,
        )
