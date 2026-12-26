"""保存時に設計対象・処理分岐の参照範囲を照合する。"""

from collections import defaultdict
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError
from app.models.design_workspace import DesignCollection
from app.models.specification import Specification, SpecificationRevision
from app.repositories.specification import check_content_load
from app.schemas.design_content import DatabaseSpecification, ProcessingStep
from app.schemas.specification import (
    ApiSpecification,
    ScreenSpecification,
    SpecificationContent,
)
from app.services.design_openapi import path_metadata, validate_operation
from app.services.design_paths import MISSING, design_field, design_value
from app.services.wireframe_part import check_part_pins


def check_design_references(
    db: Session, project_id: int, content: SpecificationContent, source_id: int | None
) -> None:
    """変更した定義の参照先を同じ案件と設計種別に限定する。"""
    targets: dict[str, set[int]] = defaultdict(set)
    namespaces: dict[str, UUID] = {}
    configurations: dict[str, dict] = {}
    flows: list[list[ProcessingStep]] = []
    if isinstance(content, ScreenSpecification):
        check_part_pins(db, project_id, content.artboards)
        audiences = {state.audience_id for state in content.states if state.audience_id}
        if audiences:
            registered = set(
                db.scalars(
                    select(DesignCollection.id).where(
                        DesignCollection.project_id == project_id,
                        DesignCollection.kind == "screen_audience",
                        DesignCollection.id.in_(audiences),
                    )
                )
            )
            if registered != audiences:
                raise BadRequestError("利用者区分は同じ案件から選択してください")
        targets["screen"].update(item.target_id for item in content.transitions)
        targets["api"].update(
            item.options_api_id
            for item in content.fields
            if item.options_api_id is not None
        )
        flows = [event.steps for event in content.actions]
        if content.shared_layouts:
            references = {
                item.target_id: item.version for item in content.shared_layouts
            }
            if content.screen_kind == "layout" or source_id in references:
                raise BadRequestError(
                    "共通レイアウトから別の共通レイアウトは参照できません"
                )
            revision = SpecificationRevision
            revisions = {
                (identifier, version): boards
                for identifier, version, boards in db.execute(
                    select(
                        Specification.id,
                        revision.number,
                        revision.snapshot["content"]["artboards"],
                    )
                    .join(revision, revision.specification_id == Specification.id)
                    .where(
                        Specification.project_id == project_id,
                        Specification.kind == "screen",
                        Specification.deleted_at.is_(None),
                        tuple_(Specification.id, revision.number).in_(
                            references.items()
                        ),
                        revision.snapshot["content"]["screen_kind"].as_string()
                        == "layout",
                    )
                )
            }
            if not references.items() <= revisions.keys():
                raise BadRequestError(
                    "共通レイアウトは同じ案件の存在する版から選択してください"
                )
            for layout in content.shared_layouts:
                if not layout.hidden_component_ids:
                    continue
                boards = revisions[(layout.target_id, layout.version)] or []
                components = {
                    layer["id"]
                    for board in boards
                    for layer in board.get("components", [])
                    if "id" in layer and not layer.get("hidden")
                }
                if {
                    str(identifier) for identifier in layout.hidden_component_ids
                } - components:
                    raise BadRequestError(
                        "非表示にする部品は共通レイアウトの参照版から選択してください"
                    )
    if isinstance(content, ApiSpecification):
        if content.superseded_by_id is not None:
            raise BadRequestError("統合先は仮APIの統合操作で指定してください")
        flows = [content.processing_steps]
        if content.collection_id is not None:
            namespaces["api_set"] = content.collection_id
    if isinstance(content, DatabaseSpecification):
        targets["database"].update(item.target_id for item in content.relationships)
        targets["database"].update(
            item.target_id for item in content.constraints if item.target_id is not None
        )
        if content.collection_id is not None:
            namespaces["db_model"] = content.collection_id

    for flow in flows:
        step_ids = {step.id for step in flow}
        for step in flow:
            if not isinstance(content, ScreenSpecification) and (
                step.transition_id or step.api_use
            ):
                raise BadRequestError(
                    "この利用要求または遷移は画面イベントに設定してください"
                )
            if {step.on_success, step.on_failure} - {None} - step_ids:
                raise BadRequestError("処理ステップの分岐先が見つかりません")
            if step.specification_id is None:
                continue
            match step.kind:
                case "api":
                    targets["api"].add(step.specification_id)
                case "db_read" | "db_write":
                    targets["database"].add(step.specification_id)
                case "transition":
                    targets["screen"].add(step.specification_id)
                case _:
                    raise BadRequestError("この処理では設計先を指定できません")

    ids = {
        mapping.target_id
        for mapping in content.mappings
        if mapping.target_id != source_id
    } | {
        identifier
        for values in targets.values()
        for identifier in values
        if identifier != source_id
    }
    if len(ids) > 50:
        # 通常の保存で照会を増やさず、参照先が多いときだけ合計を確認する。
        check_content_load(
            db,
            select(Specification.id).where(
                Specification.project_id == project_id, Specification.id.in_(ids)
            ),
        )
    rows = (
        {
            row.id: (row.kind, row.content)
            for row in db.execute(
                select(
                    Specification.id, Specification.kind, Specification.content
                ).where(
                    Specification.project_id == project_id,
                    Specification.id.in_(ids),
                    Specification.deleted_at.is_(None),
                )
            )
        }
        if ids
        else {}
    )
    if source_id is not None:
        rows[source_id] = (content.type, content.model_dump(mode="json"))
    used_api_ids = targets["api"] | {
        mapping.target_id
        for mapping in content.mappings
        if rows.get(mapping.target_id, (None, None))[0] == "api"
    }
    if used_api_ids - {source_id}:
        # 統合操作のFOR UPDATEと競合させ、統合後に新しい利用元が残らないようにする。
        used = db.execute(
            select(
                Specification.id, Specification.content["superseded_by_id"].as_integer()
            )
            .where(
                Specification.project_id == project_id,
                Specification.id.in_(used_api_ids - {source_id}),
                Specification.kind == "api",
                Specification.deleted_at.is_(None),
            )
            .order_by(Specification.id)
            .with_for_update(read=True, key_share=True)
        ).all()
        if len(used) != len(used_api_ids - {source_id}) or any(
            successor_id is not None for _, successor_id in used
        ):
            raise BadRequestError(
                "利用先は統合されていない有効なAPIから選択してください"
            )
    if any(
        rows.get(identifier, (None, None))[0] != kind
        for kind, values in targets.items()
        for identifier in values
    ):
        raise BadRequestError("参照先は同じ案件にある有効な設計から選択してください")
    if isinstance(content, ScreenSpecification):
        _check_usage_mappings(db, content)
    for kind, identifier in namespaces.items():
        configuration = db.scalar(
            select(DesignCollection.configuration).where(
                DesignCollection.project_id == project_id,
                DesignCollection.id == identifier,
                DesignCollection.kind == kind,
            )
        )
        if configuration is None:
            raise BadRequestError("仕様セット・DBモデルは同じ案件から選択してください")
        configurations[kind] = configuration
    if (
        isinstance(content, ApiSpecification)
        and content.operation is not None
        and content.path
    ):
        inherited = path_metadata(configurations.get("api_set", {})).get(content.path)
        validate_operation(content.path, content.operation, path_item=inherited)
    if isinstance(content, DatabaseSpecification):
        for constraint in content.constraints:
            if constraint.kind != "foreign_key" or constraint.target_id is None:
                continue
            reference = rows[constraint.target_id][1]
            if reference.get("collection_id") != (
                str(content.collection_id) if content.collection_id else None
            ):
                raise BadRequestError("外部キーの参照先は同じDBモデルにしてください")
            target_columns = {item.get("id") for item in reference.get("columns", [])}
            if (
                not {str(identifier) for identifier in constraint.target_column_ids}
                <= target_columns
            ):
                raise BadRequestError("外部キーの参照カラムが見つかりません")
    own = SimpleNamespace(title="", summary="", content=content.model_dump(mode="json"))
    entries = set()
    for mapping in content.mappings:
        key = (
            mapping.source_path,
            mapping.target_id,
            mapping.target_path,
            mapping.meaning,
        )
        if key in entries:
            raise BadRequestError("同じ項目の対応を重複して登録できません")
        entries.add(key)
        if not mapping.source_path.startswith(
            "content/"
        ) or not mapping.target_path.startswith("content/"):
            raise BadRequestError("設計項目のパスを指定してください")
        if mapping.target_id == source_id or mapping.target_id not in rows:
            raise BadRequestError("関連先は同じ案件にある別の設計を指定してください")
        other = SimpleNamespace(
            title="", summary="", content=rows[mapping.target_id][1]
        )
        if (
            design_field(own, mapping.source_path) is None
            or design_field(other, mapping.target_path) is None
        ):
            raise BadRequestError("指定された対応元または対応先が見つかりません")


def _check_usage_mappings(db: Session, content: ScreenSpecification) -> None:
    """指定された契約版に対応する項目が存在することを確かめる。"""
    mappings = [
        ((step.specification_id, item.contract_version), item)
        for event in content.actions
        for step in event.steps
        if step.api_use and step.specification_id is not None
        for item in step.api_use.items
        if item.contract_path
    ]
    if not mappings:
        return
    revision = SpecificationRevision
    contracts = {
        (row.specification_id, row.number): SimpleNamespace(content=row.content)
        for row in db.execute(
            select(
                revision.specification_id,
                revision.number,
                revision.snapshot["content"].label("content"),
            ).where(
                tuple_(revision.specification_id, revision.number).in_(
                    {key for key, _ in mappings}
                )
            )
        )
    }
    for key, item in mappings:
        parts = item.contract_path.split("/")
        sections = (
            {"requestBody", "parameters"}
            if item.direction == "input"
            else {"responses"}
        )
        contract = contracts.get(key)
        if (
            contract is None
            or len(parts) < 4
            or parts[:2] != ["content", "operation"]
            or parts[2] not in sections
            or design_value(contract, item.contract_path) is MISSING
        ):
            raise BadRequestError("指定した方向・版の正式API契約に対応先がありません")
