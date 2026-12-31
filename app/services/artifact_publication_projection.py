"""固定本文から公開する値だけを組み立てる純粋な投影。"""

import copy
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid5

from pydantic import ValidationError

from app.core import error_messages
from app.core.exceptions import ArtifactReleaseTooLargeError, BadRequestError
from app.schemas.artifact_publication import (
    PUBLIC_PROJECTION,
    PublicFile,
    PublicTestDesignGraph,
)
from app.schemas.design_content import DatabaseSpecification
from app.schemas.design_workspace import ScreenEdgeRoute
from app.schemas.specification import ApiSpecification, ScreenSpecification
from app.services.artifact_release_snapshot import (
    MAX_SNAPSHOT_BYTES,
    MAX_SNAPSHOT_NODES,
    OBJECTIVE_FIELDS,
    canonical_bytes,
    digest,
)
from app.services.artifact_test_design import (
    GRAPH_COLLECTIONS,
    GRAPH_SCHEMA,
    MAX_GRAPH_NODE_BYTES,
)

UNPUBLISHED_DESIGN_NAME = "公開対象外の設計"
PUBLIC_GRAPH_SCHEMA = "public-test-design-v1"
NAMESPACE = UUID("86ca4166-04b2-4d70-8bc2-0168ef5e6c73")
PAYLOAD_FIELDS = {
    "requirement_document": (
        "title",
        "document_code",
        "purpose",
        "target_system_name",
        "client_name",
        "status",
    ),
    "section": ("title", "section_type", "content", "status", "sort_order"),
    "requirement": (
        "requirement_code",
        "requirement_type",
        "category",
        "title",
        "description",
        "rationale",
        "acceptance_criteria",
        "priority",
        "status",
        "source",
    ),
    "requirement_detail": ("detail_type", "detail_json"),
    "specification": ("title", "kind", "summary", "content", "status"),
}
EXCLUDED_METADATA = [
    "管理項目としての担当者・作成者ID",
    "管理項目としての組織・Project・元資料ID",
    "関連先の自動取得・内部画面への操作リンク",
    "内部コメント・監査ログ・判断履歴",
    "テスト実行結果・Issue・Evidence",
    "Storageの保存先・署名URL",
]


def invalid_projection() -> BadRequestError:
    """内容をエラーに載せず、非対応や破損を明示する。"""
    return BadRequestError(error_messages.PUBLICATION_SOURCE_INVALID)


@dataclass
class PublicationProjection:
    """未保存の公開表現と社内対応。"""

    title: str
    nodes: list[dict]
    files: list[dict]
    source_manifest: dict
    source_manifest_digest: str
    public_digest: str
    byte_size: int
    projection_version: str = PUBLIC_PROJECTION

    def preview(self) -> dict:
        """本文を含まない確認用の要約。"""
        return dict(
            title=self.title,
            projection_version=self.projection_version,
            public_digest=self.public_digest,
            source_manifest_digest=self.source_manifest_digest,
            node_count=len(self.nodes),
            node_counts=dict(Counter(n["node_kind"] for n in self.nodes)),
            byte_size=self.byte_size,
            files=self.files,
            excluded_metadata=EXCLUDED_METADATA,
        )


def public_id(
    kind: str, identity: Any, projection_version: str = PUBLIC_PROJECTION
) -> str:
    """表示参照を用途別の不透明なUUIDへ写す。認可の代わりにはしない。"""
    return str(uuid5(NAMESPACE, f"{projection_version}:{kind}:{identity}"))


def _test_graph(root, parts, project_id: int) -> dict:
    """既存chunkを検証してから内部envelopeを除く。"""
    if root.payload.get("graph_schema") != GRAPH_SCHEMA or len(
        parts
    ) != root.payload.get("part_count"):
        raise invalid_projection()
    for i, part in enumerate(parts):
        if (
            part.node_kind != "test_design_part"
            or part.parent_id != root.id
            or part.position != i
            or part.ordinal != root.ordinal + i + 1
            or part.source_id != root.source_id
            or part.source_version != root.source_version
            or part.payload.get("graph_schema") != GRAPH_SCHEMA
            or part.payload.get("index") != i
            or not isinstance(part.payload.get("text"), str)
        ):
            raise invalid_projection()
    text = "".join(part.payload["text"] for part in parts)
    if hashlib.sha256(text.encode()).hexdigest() != root.payload.get("graph_digest"):
        raise invalid_projection()
    try:
        graph = json.loads(text)
        if (
            graph["id"] != root.source_id
            or graph["version"] != root.source_version
            or graph["project_id"] != project_id
            or any(
                len(graph[k]) != root.payload["counts"][k] for k in GRAPH_COLLECTIONS
            )
            or set(graph)
            != set(PublicTestDesignGraph.model_fields)
            | {"id", "project_id", "updated_at"}
        ):
            raise invalid_projection()
        projected = {
            k: copy.deepcopy(graph[k]) for k in PublicTestDesignGraph.model_fields
        }
        PublicTestDesignGraph.model_validate(projected)
        return projected
    except (ValueError, TypeError, KeyError, ValidationError):
        raise invalid_projection() from None


def _graph_nodes(root, graph: dict, identity: UUID) -> list[dict]:
    from app.services.body_image import image_references

    """公開graphを再分割する。内部chunkを転送しない。"""
    text = canonical_bytes(graph).decode()
    parent = str(uuid5(identity, str(root.id)))

    def part(index, fragment):
        return dict(
            id=str(uuid5(identity, f"{root.id}:part:{index}")),
            parent_id=parent,
            position=index,
            node_kind="test_design_part",
            source_version=root.source_version,
            payload=dict(graph_schema=PUBLIC_GRAPH_SCHEMA, index=index, text=fragment),
        )

    parts, offset = [], 0
    while offset < len(text):
        low, high = 1, min(len(text) - offset, MAX_GRAPH_NODE_BYTES)
        while low < high:
            mid = (low + high + 1) // 2
            if (
                len(canonical_bytes(part(len(parts), text[offset : offset + mid])))
                <= MAX_GRAPH_NODE_BYTES - 256
            ):
                low = mid
            else:
                high = mid - 1
        parts.append(part(len(parts), text[offset : offset + low]))
        offset += low
    image_ids = image_references(graph.get("description"))
    return [
        dict(
            id=parent,
            parent_id=None,
            position=root.position,
            node_kind="test_design",
            source_version=root.source_version,
            payload=dict(
                title=graph["name"],
                graph_schema=PUBLIC_GRAPH_SCHEMA,
                graph_digest=hashlib.sha256(text.encode()).hexdigest(),
                part_count=len(parts),
                counts={k: len(graph[k]) for k in GRAPH_COLLECTIONS},
                **(
                    {"body_image_ids": sorted(map(str, image_ids))} if image_ids else {}
                ),
            ),
        ),
        *parts,
    ]


def build_projection(
    release, source_nodes: list, preservation=None, *, identity: UUID
) -> PublicationProjection:
    """公開schemaと値を明示し、不明な構成は欠落させず拒否する。"""
    if (
        release.schema_version != 1
        or release.projection_version
        not in {"internal-preview-v1", "internal-preview-v2"}
        or not source_nodes
    ):
        raise invalid_projection()
    if len(source_nodes) != release.node_count:
        raise invalid_projection()
    version = release.projection_version.replace("internal-", "public-", 1)
    nodes, consumed, id_map = [], set(), {}
    design_nodes: dict[int, dict] = {}
    selected_designs = {
        node.source_id for node in source_nodes if node.node_kind == "specification"
    }
    approved_versions = {
        node.source_id: node.source_version
        for node in source_nodes
        if node.node_kind == "specification"
        and node.payload.get("status") == "approved"
    }
    for row in source_nodes:
        if row.id in consumed:
            continue
        if row.node_kind == "test_design":
            parts = [n for n in source_nodes if n.parent_id == row.id]
            graph = _test_graph(row, parts, release.project_id)
            projected_nodes = _graph_nodes(row, graph, identity)
            nodes.extend(projected_nodes)
            id_map.update({n["id"]: str(row.id) for n in projected_nodes})
            consumed.update(p.id for p in parts)
            continue
        payload = _public_payload(row, version, selected_designs, approved_versions)
        node_id = str(uuid5(identity, str(row.id)))
        id_map[node_id] = str(row.id)
        node = dict(
            id=node_id,
            parent_id=str(uuid5(identity, str(row.parent_id)))
            if row.parent_id
            else None,
            position=row.position,
            node_kind=row.node_kind,
            source_version=row.source_version,
            payload=payload,
        )
        nodes.append(node)
        if row.node_kind == "specification" and payload["status"] == "approved":
            design_nodes[row.source_id] = node
    for ordinal, node in enumerate(nodes):
        node["ordinal"] = ordinal
    _add_design_diagram_links(design_nodes)
    for node in nodes:
        if node["node_kind"] == "specification":
            _drop_design_ids(node["payload"]["content"])
        node["payload"].pop("_edge_routes", None)
        node["content_digest"] = digest(node)
    ids = {n["id"] for n in nodes}
    if any(n["parent_id"] and n["parent_id"] not in ids for n in nodes):
        raise invalid_projection()
    return _finish_projection(preservation, version, release, id_map, nodes)


def _drop_design_ids(value) -> None:
    """接続を公開用の並び番号へ写した後、共有画面で使わない設計の番号を外す。

    representative_previewのtarget_idはUUIDのため残る。
    """
    if isinstance(value, dict):
        for key in ("target_id", "specification_id", "options_api_id"):
            if isinstance(value.get(key), int):
                del value[key]
        for item in value.values():
            _drop_design_ids(item)
    elif isinstance(value, list):
        for item in value:
            _drop_design_ids(item)


def _add_design_diagram_links(nodes: dict[int, dict]) -> None:
    """同じ公開版に含まれる承認済み同種ノードへの接続のみを投影する。"""
    for node in nodes.values():
        payload = node["payload"]
        kind, content = payload["kind"], payload["content"]
        if kind == "screen":
            groups = (("transition", content.get("transitions", [])),)
        elif kind == "database":
            groups = (
                (
                    "foreign_key",
                    [
                        constraint
                        for constraint in content.get("constraints", [])
                        if constraint.get("kind") == "foreign_key"
                    ],
                ),
                ("logical", content.get("relationships", [])),
            )
        else:
            continue
        links = []
        routes = payload.get("_edge_routes", {})
        for relation, entries in groups:
            for item in entries:
                target = nodes.get(item.get("target_id"))
                if target is None or target["payload"]["kind"] != kind:
                    continue
                links.append(
                    dict(
                        target_ordinal=target["ordinal"],
                        kind=relation,
                        name=item.get("name", ""),
                        detail=item.get("condition", "")
                        if relation == "transition"
                        else (item.get("cardinality") or ""),
                        **(
                            {
                                "mode": item.get("mode"),
                                "route": routes.get(item.get("id")),
                            }
                            if relation == "transition" and "diagram_style" in payload
                            else {}
                        ),
                    )
                )
        payload["diagram_links"] = links


PUBLIC_CONTENT_FIELDS = {
    "api": (
        "type",
        "operation",
        "provisional",
        "detail_confirmed",
        "processing_steps",
        "method",
        "path",
        "authentication",
        "authorization",
        "request_fields",
        "response_fields",
        "responses",
        "notes",
    ),
    "screen": (
        "type",
        "screen_kind",
        "transitions",
        "artboards",
        "mockups",
        "annotations",
        "representative_preview",
        "route",
        "audience",
        "reference_url",
        "fields",
        "actions",
        "states",
        "notes",
    ),
    "database": (
        "type",
        "namespace",
        "physical_name",
        "notes",
        "columns",
        "constraints",
        "indexes",
        "relationships",
    ),
}
PUBLIC_STATE_FIELDS = (
    "id",
    "name",
    "description",
    "destination",
    "audience",
    "event_id",
    "message",
    "field_id",
    "display",
    "access",
    "value",
)
PUBLIC_LAYER_FIELDS = (
    "id",
    "name",
    "description",
    "kind",
    "x",
    "y",
    "width",
    "height",
    "hidden",
    "locked",
    "parent_id",
    "layout",
    "gap",
    "padding",
    "columns",
    "column_span",
    "table_rows",
    "field_id",
    "event_id",
)


def _public_fields(source: dict, allowed: tuple[str, ...]) -> dict:
    """保存済みのキー順を保ち、将来増える社内項目は公開しない。"""
    return {key: value for key, value in source.items() if key in allowed}


def _validate_specification(payload):
    """保存された識別子と設計本文を検証する。"""
    content = payload["content"]
    try:
        schema = {
            "api": ApiSpecification,
            "screen": ScreenSpecification,
            "database": DatabaseSpecification,
        }[payload["kind"]]
        schema.model_validate(content)
        # 既存型のdefault_factoryで新しい参照UUIDを発生させない。
        for key in (
            "request_fields",
            "response_fields",
            "responses",
            "fields",
            "actions",
            "states",
        ):
            if any("id" not in item for item in content.get(key, [])):
                raise invalid_projection()
    except (KeyError, TypeError, ValidationError):
        raise invalid_projection() from None
    # 公開対象に含まれない設計IDを接続や処理ステップから取り除く。
    payload["content"] = _public_fields(content, PUBLIC_CONTENT_FIELDS[payload["kind"]])
    return payload["content"]


def _visible_designs(selected_designs, interior, row, approved_versions):
    """公開する版が一致した設計を選ぶ。"""
    visible_designs = selected_designs
    if "design_dependencies" in interior:
        try:
            visible_designs = {
                dependency["id"]
                for dependency in row.payload["design_dependencies"]
                if approved_versions.get(dependency["id"]) == dependency["version"]
            }
        except (KeyError, TypeError):
            raise invalid_projection() from None
        if row.source_id in approved_versions:
            visible_designs.add(row.source_id)
    return visible_designs


def _diagram_position(row, payload):
    """公開可能な座標だけを転記する。"""
    if placement := row.payload.get("design_placement"):
        if not (
            isinstance(placement, dict)
            and isinstance(placement.get("hidden"), bool)
            and all(
                type(placement.get(axis)) is int and 0 <= placement[axis] <= 100000
                for axis in ("x", "y")
            )
        ):
            raise invalid_projection()
        payload["diagram_position"] = {
            key: placement[key] for key in ("x", "y", "hidden")
        }


def _public_design_content(content, visible_designs, interior, payload, row):
    """公開範囲に合わせて参照を絞る。"""
    if "states" in content:
        content["states"] = [
            _public_fields(state, PUBLIC_STATE_FIELDS) for state in content["states"]
        ]
    preview = content.get("representative_preview") or {}
    if "annotations" in content:
        content["annotations"] = [
            item
            for item in content["annotations"]
            if item.get("target_kind") != "image"
            or (
                preview.get("kind") == "image"
                and item.get("target_id") == preview.get("target_id")
            )
        ]
    for field in content.get("fields", []):
        if field.get("options_api_id") not in visible_designs:
            field.pop("options_api_id", None)
    for board in content.get("artboards", []):
        if "components" in board:
            board["components"] = [
                _public_fields(layer, PUBLIC_LAYER_FIELDS)
                for layer in board["components"]
            ]
    if "transitions" in content:
        content["transitions"] = [
            item
            for item in content["transitions"]
            if item["target_id"] in visible_designs
        ]
    transition_ids = {
        item["id"] for item in content.get("transitions", []) if "id" in item
    }
    if "design_edge_placements" in interior:
        payload["diagram_style"] = "orthogonal"
        try:
            payload["_edge_routes"] = {
                item["id"]: ScreenEdgeRoute.model_validate(item["route"]).model_dump(
                    mode="json"
                )
                for item in row.payload["design_edge_placements"]
                if item["id"] in transition_ids
            }
        except (KeyError, TypeError, ValidationError):
            raise invalid_projection() from None
    for key in ("constraints", "relationships"):
        if key in content:
            content[key] = [
                item
                for item in content[key]
                if item.get("target_id") is None or item["target_id"] in visible_designs
            ]
    for steps in (
        content.get("processing_steps", []),
        *(event.get("steps", []) for event in content.get("actions", [])),
    ):
        for step in steps:
            design_id = step.get("specification_id")
            transition_id = step.get("transition_id")
            if (design_id is not None and design_id not in visible_designs) or (
                transition_id is not None and transition_id not in transition_ids
            ):
                # 参照先を外しても、手順の名前に設計名が残ることがある。
                step["name"] = UNPUBLISHED_DESIGN_NAME
            if design_id not in visible_designs:
                step.pop("specification_id", None)
                step.pop("api_use", None)
            if transition_id not in transition_ids:
                step.pop("transition_id", None)


def _public_payload(row, version, selected_designs, approved_versions):
    """種類ごとの公開項目だけを複製する。"""
    fields = PAYLOAD_FIELDS.get(row.node_kind)
    if row.node_kind == "requirement_document" and version == "public-preview-v2":
        fields = (*PAYLOAD_FIELDS["requirement_document"], *OBJECTIVE_FIELDS)
    interior = (
        set(row.payload)
        & {"design_dependencies", "design_placement", "design_edge_placements"}
        if row.node_kind == "specification"
        else set()
    )
    if fields is None or set(row.payload) != (set(fields) | interior):
        raise invalid_projection()
    payload = {k: copy.deepcopy(row.payload[k]) for k in fields}
    if row.node_kind == "specification":
        content = _validate_specification(payload)
        visible_designs = _visible_designs(
            selected_designs, interior, row, approved_versions
        )
        _diagram_position(row, payload)
        _public_design_content(content, visible_designs, interior, payload, row)
    return payload


def _finish_projection(preservation, version, release, id_map, nodes):
    """添付と公開内容のダイジェストを確定する。"""
    files = []
    if preservation is not None:
        for index, item in enumerate(preservation.manifest["files"]):
            files.append(
                PublicFile(
                    id=UUID(public_id("file", f"{preservation.id}:{index}", version)),
                    **{
                        k: item[k]
                        for k in (
                            "filename",
                            "content_type",
                            "byte_size",
                            "content_digest",
                        )
                    },
                ).model_dump(mode="json")
            )
    manifest = dict(
        projection_version=version,
        release_id=str(release.id),
        body_digest=release.content_digest,
        preservation_id=str(preservation.id) if preservation else None,
        preservation_digest=preservation.manifest_digest if preservation else None,
        sources=release.source_refs,
        id_map=id_map,
    )
    ordinals = {n["id"]: n["ordinal"] for n in nodes}
    subject_nodes = [
        dict(
            **{
                k: v
                for k, v in n.items()
                if k not in {"id", "parent_id", "content_digest"}
            },
            parent_ordinal=ordinals[n["parent_id"]] if n["parent_id"] else None,
        )
        for n in nodes
    ]
    subject = dict(
        schema_version=1,
        projection_version=version,
        title=release.title,
        nodes=subject_nodes,
        files=files,
    )
    size = len(canonical_bytes(dict(subject, nodes=nodes)))
    if size > MAX_SNAPSHOT_BYTES or len(nodes) > MAX_SNAPSHOT_NODES:
        raise ArtifactReleaseTooLargeError()
    return PublicationProjection(
        release.title,
        nodes,
        files,
        manifest,
        digest(manifest),
        digest(subject),
        size,
        version,
    )
