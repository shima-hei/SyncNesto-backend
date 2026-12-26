"""テスト設計のDBアクセス。commitはServiceが管理する。"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.orm import Session

from app.models.test_design import (
    ExpectedValue,
    Factor,
    FactorLevel,
    PatternTable,
    TestCase,
    TestDesign,
    TestDesignColumn,
    TestDesignLayout,
    TestItem,
    TestItemPattern,
    TestPattern,
    TestPatternExpectedValue,
    TestPatternValue,
)
from app.models.user import User

ENTITY_MODELS = {
    "pattern_tables": PatternTable,
    "items": TestItem,
    "factors": Factor,
    "levels": FactorLevel,
    "patterns": TestPattern,
    "values": TestPatternValue,
    "links": TestItemPattern,
    "columns": TestDesignColumn,
    "expected_values": ExpectedValue,
    "expected_selections": TestPatternExpectedValue,
}


@dataclass(frozen=True)
class SelectionChanges:
    """ロック中の設計書で削除・変更する選択と、変更後・新規の選択。"""

    remove: list[UUID]
    replace_all: bool
    insert: list[dict]


class TestDesignRepository:
    """設計書と独立した子エンティティを読み書きする。"""

    def design_counts(
        self, db: Session, project_id: int, design_ids: list[int] | None = None
    ) -> dict[int, tuple[int, int]]:
        """有効な組み合わせ数を集計し、生成前のケース数を返す。"""
        if design_ids == []:
            return {}
        tables = (
            select(TestPattern.table_id, func.count().label("n"))
            .where(TestPattern.enabled.is_(True), TestPattern.deleted_at.is_(None))
            .group_by(TestPattern.table_id)
        )
        legacy = (
            select(
                TestItemPattern.item_id,
                func.count()
                .filter(TestPattern.enabled.is_(True), TestPattern.deleted_at.is_(None))
                .label("n"),
            )
            .join(TestPattern, TestPattern.id == TestItemPattern.pattern_id)
            .group_by(TestItemPattern.item_id)
        )
        if design_ids is not None:
            tables = tables.where(TestPattern.design_id.in_(design_ids))
            legacy = legacy.where(TestItemPattern.design_id.in_(design_ids))
        tables = tables.subquery()
        legacy = legacy.subquery()
        query = (
            select(
                TestItem.design_id,
                func.count(),
                func.sum(
                    case(
                        (
                            TestItem.pattern_table_id.is_not(None),
                            func.coalesce(tables.c.n, 0),
                        ),
                        else_=func.coalesce(legacy.c.n, 1),
                    )
                ),
            )
            .join(TestDesign, TestDesign.id == TestItem.design_id)
            .outerjoin(tables, tables.c.table_id == TestItem.pattern_table_id)
            .outerjoin(legacy, legacy.c.item_id == TestItem.id)
            .where(
                TestDesign.project_id == project_id,
                TestDesign.deleted_at.is_(None),
                TestItem.is_spacer.is_(False),
                TestItem.deleted_at.is_(None),
            )
            .group_by(TestItem.design_id)
        )
        if design_ids is not None:
            query = query.where(TestItem.design_id.in_(design_ids))
        return {
            design_id: (int(items), int(cases))
            for design_id, items, cases in db.execute(query)
        }

    def list_designs(
        self,
        db: Session,
        project_id: int,
        *,
        offset: int = 0,
        limit: int | None = None,
    ) -> list[TestDesign]:
        """設計一覧を返す。"""
        query = (
            select(TestDesign)
            .where(TestDesign.project_id == project_id, TestDesign.deleted_at.is_(None))
            .order_by(TestDesign.updated_at.desc(), TestDesign.id)
        )
        if limit is not None:
            query = query.offset(offset).limit(limit)
        return list(db.scalars(query))

    def count_designs(self, db: Session, project_id: int) -> int:
        """有効な設計の合計を返す。"""
        return (
            db.scalar(
                select(func.count())
                .select_from(TestDesign)
                .where(
                    TestDesign.project_id == project_id, TestDesign.deleted_at.is_(None)
                )
            )
            or 0
        )

    def get(
        self, db: Session, project_id: int, design_id: int, *, lock: bool = False
    ) -> TestDesign | None:
        """プロジェクトスコープで取得し、更新時は行をロックする。"""
        query = (
            select(TestDesign)
            .where(
                TestDesign.id == design_id,
                TestDesign.project_id == project_id,
                TestDesign.deleted_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if lock:
            query = query.with_for_update()
        return db.scalar(query)

    def graph(
        self,
        db: Session,
        design_id: int,
        *,
        cases_only: bool = False,
        value_patterns: set[UUID] | None = None,
    ) -> dict:
        """設計全体、またはロック済みの設計のケース生成に必要な情報を取得する。"""
        if value_patterns is not None and not cases_only:
            raise ValueError("因子値の絞り込みはケース同期専用です")

        def entities(model):
            return list(
                db.scalars(
                    select(model)
                    .where(
                        model.design_id == design_id,
                        *(
                            [model.deleted_at.is_(None)]
                            if hasattr(model, "deleted_at")
                            else []
                        ),
                    )
                    .order_by(model.position, model.id)
                )
            )

        def rows(model):
            if model is TestPattern and value_patterns is not None:
                # 全組合せの有効性と生成漏れを確認するが、各行の変更追跡は不要。
                return list(
                    db.execute(
                        select(
                            model.id,
                            model.position,
                            model.table_id,
                            model.code,
                            model.description,
                            model.notes,
                            model.enabled,
                        )
                        .where(model.design_id == design_id, model.deleted_at.is_(None))
                        .order_by(model.position, model.id)
                    ).mappings()
                )
            # 大量の選択行は表示・比較専用。所属条件を適用するORM列を指定し、
            # 変更対象ではない10万件をSessionの管理下に置かない。
            if model in (TestPatternValue, TestPatternExpectedValue):
                fields = (
                    (TestPatternValue.factor_id, TestPatternValue.level_id)
                    if model is TestPatternValue
                    else (TestPatternExpectedValue.expected_value_id,)
                )
                query = select(
                    model.id, model.position, model.pattern_id, *fields
                ).where(model.design_id == design_id)
                if model is TestPatternValue and value_patterns is not None:
                    query = query.where(model.pattern_id.in_(value_patterns))
                return list(
                    db.execute(query.order_by(model.position, model.id)).mappings()
                )
            return entities(model)

        result: dict = {}
        if cases_only:
            items = entities(TestItem)
            links = entities(TestItemPattern)
            result.update(items=items, links=links, columns=entities(TestDesignColumn))
            # 単独の項目だけなら未使用の表・因子・期待値はケースに含まれない。
            # 新形式の参照と旧形式のリンクのどちらかがあれば全関連を読み込む。
            if not links and not any(item.pattern_table_id for item in items):
                return {name: result.get(name, []) for name in ENTITY_MODELS} | {
                    "layout": {}
                }
        for name, model in ENTITY_MODELS.items():
            if name not in result:
                result[name] = rows(model)
        if cases_only:
            return {**result, "layout": {}}
        layout = db.get(TestDesignLayout, design_id)
        result["layout"] = layout.data if layout else {}
        return result

    def _entities(self, name: str, design_id: int):
        """構成別ページ用に有効行を全体取得と同じ順序で選ぶ。"""
        model = ENTITY_MODELS[name]
        query = select(model).where(model.design_id == design_id)
        if hasattr(model, "deleted_at"):
            query = query.where(model.deleted_at.is_(None))
        return query.order_by(model.position, model.id)

    def page_entities(
        self, db: Session, design_id: int, name: str, offset: int, limit: int
    ):
        """指定された構成の該当ページと有効な件数だけを読む。"""
        query = self._entities(name, design_id)
        total = (
            db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
            or 0
        )
        if offset >= total:
            return [], total
        return list(db.scalars(query.offset(offset).limit(limit))), total

    def expected_selections(
        self, db: Session, design_id: int
    ) -> list[TestPatternExpectedValue]:
        """設計書の選択だけを通常取得と同じ順序で返す。"""
        model = TestPatternExpectedValue
        return list(
            db.scalars(
                select(model)
                .where(model.design_id == design_id)
                .order_by(model.position, model.id)
            )
        )

    def selection_tables(
        self, db: Session, design_id: int, patterns: set[UUID], expected: set[UUID]
    ) -> tuple[dict[UUID, UUID | None], dict[UUID, UUID | None]]:
        """同じ設計書に現存する組み合わせと期待値の所属表を返す。"""
        active = select(PatternTable.id).where(
            PatternTable.design_id == design_id, PatternTable.deleted_at.is_(None)
        )

        def tables(
            model: type[TestPattern] | type[ExpectedValue], ids: set[UUID]
        ) -> dict[UUID, UUID | None]:
            return {
                key: table
                for key, table in db.execute(
                    select(model.id, model.table_id).where(
                        model.design_id == design_id,
                        model.deleted_at.is_(None),
                        model.id.in_(ids),
                        model.table_id.is_(None) | model.table_id.in_(active),
                    )
                )
            }

        return tables(TestPattern, patterns), tables(ExpectedValue, expected)

    def apply_expected_selections(
        self, db: Session, design_id: int, changes: SelectionChanges
    ) -> None:
        """解除を先に反映し、同じ組み合わせの再選択を許容する。"""
        model = TestPatternExpectedValue
        if changes.remove:
            db.execute(
                delete(model).where(
                    model.design_id == design_id, model.id.in_(changes.remove)
                )
            )
        db.add_all(model(design_id=design_id, **values) for values in changes.insert)
        db.flush()

    def replace_graph(
        self,
        db: Session,
        design_id: int,
        data: dict,
        *,
        selections: dict[str, SelectionChanges],
    ) -> None:
        """既存IDを維持し、依存関係順に差分を適用する。"""
        # IDを維持した組み合わせの入れ替えもある。変更前の参照を先に外す。
        for name in ("values", "expected_selections"):
            model = ENTITY_MODELS[name]
            changes = selections[name]
            if not changes.remove:
                continue
            statement = delete(model).where(model.design_id == design_id)
            if changes.replace_all:
                db.execute(statement)
                continue
            # 大きな表の再生成で一つのIN句に10万IDを展開しない。
            for start in range(0, len(changes.remove), 1000):
                ids = changes.remove[start : start + 1000]
                db.execute(statement.where(model.id.in_(ids)))
        for name in (
            "links",
            "levels",
            "items",
            "patterns",
            "factors",
            "columns",
            "expected_values",
        ):
            model = ENTITY_MODELS[name]
            ids = [row["id"] for row in data[name]]
            if hasattr(model, "deleted_at"):
                db.execute(
                    update(model)
                    .where(
                        model.design_id == design_id,
                        model.id.not_in(ids),
                        model.deleted_at.is_(None),
                    )
                    .values(deleted_at=func.now())
                )
            else:
                db.execute(
                    delete(model).where(
                        model.design_id == design_id, model.id.not_in(ids)
                    )
                )
        for name in (
            "pattern_tables",
            "factors",
            "levels",
            "items",
            "patterns",
            "columns",
            "links",
            "values",
            "expected_values",
            "expected_selections",
        ):
            model = ENTITY_MODELS[name]
            if name in selections:
                # 新しい参照も通常のflushでテナント検証を通す。
                for values in selections[name].insert:
                    db.add(model(design_id=design_id, **values))
                db.flush()
                continue
            existing = {
                row.id: row
                for row in db.scalars(select(model).where(model.design_id == design_id))
            }
            for values in data[name]:
                row = existing.get(values["id"])
                if row is None:
                    db.add(model(design_id=design_id, **values))
                else:
                    for key, value in values.items():
                        if getattr(row, key) != value:
                            setattr(row, key, value)
                    if getattr(row, "deleted_at", None) is not None:
                        row.deleted_at = None
            db.flush()
        db.execute(
            update(PatternTable)
            .where(
                PatternTable.design_id == design_id,
                PatternTable.id.not_in([row["id"] for row in data["pattern_tables"]]),
                PatternTable.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )
        layout = db.get(TestDesignLayout, design_id)
        if layout is None:
            db.add(TestDesignLayout(design_id=design_id, data=data["layout"]))
        else:
            layout.data = data["layout"]

    def case_ids(self, db: Session, design_id: int) -> dict[str, UUID]:
        """生成済みのキーとIDだけを読み、他のケースの実行情報を展開しない。"""
        return {
            key or str(legacy_id): case_id
            for case_id, key, legacy_id in db.execute(
                select(
                    TestCase.id, TestCase.source_key, TestCase.item_pattern_id
                ).where(TestCase.design_id == design_id)
            )
        }

    def cases(
        self, db: Session, design_id: int, *, ids: set[UUID] | None = None
    ) -> list[TestCase]:
        """生成済みケースを取得する。"""
        query = select(TestCase).where(TestCase.design_id == design_id)
        if ids is not None:
            query = query.where(TestCase.id.in_(ids))
        return list(db.scalars(query.order_by(TestCase.position, TestCase.id)))

    def executor_names(self, db: Session, user_ids: set[int]) -> dict[int, str]:
        """ケース一覧に表示する実行者名を一括取得する。"""
        if not user_ids:
            return {}
        return {
            user_id: name
            for user_id, name in db.execute(
                select(User.id, User.name).where(User.id.in_(user_ids))
            ).all()
        }

    def case(self, db: Session, design_id: int, case_id: UUID) -> TestCase | None:
        """設計内のケースを取得する。"""
        return db.scalar(
            select(TestCase)
            .where(TestCase.design_id == design_id, TestCase.id == case_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
