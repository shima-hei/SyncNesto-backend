"""DBに依存せず、壊れた構成・未知schema・分割上限を検証する。"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.core.exceptions import ArtifactReleaseTooLargeError, BadRequestError
from app.schemas.test_design import DesignLayout
from app.schemas.test_design import TestDesignRead as DesignSnapshot
from app.services.artifact_publication_projection import build_projection
from app.services.artifact_release_snapshot import canonical_bytes
from app.services.artifact_test_design import graph_nodes

pytestmark = pytest.mark.no_db


def fixture():
    """空の参照整合graphを既存codecで固定する。"""
    graph = DesignSnapshot(
        id=5,
        project_id=3,
        updated_at=datetime(2026, 10, 18, tzinfo=UTC),
        version=2,
        name="日本語🧪",
        description="ダミー",
        items=[],
        factors=[],
        levels=[],
        patterns=[],
        values=[],
        links=[],
        columns=[],
        layout=DesignLayout(),
    )
    source = graph_nodes(graph, canonical_bytes)
    ids = {n["key"]: uuid4() for n in source}
    nodes = [
        SimpleNamespace(
            **{k: v for k, v in n.items() if k not in {"key", "parent"}},
            id=ids[n["key"]],
            parent_id=ids[n["parent"]] if n["parent"] else None,
            ordinal=i,
        )
        for i, n in enumerate(source)
    ]
    release = SimpleNamespace(
        id=uuid4(),
        project_id=3,
        schema_version=1,
        projection_version="internal-preview-v1",
        node_count=len(nodes),
        title=graph.name,
        content_digest="a" * 64,
        source_refs=[dict(kind="test_design", id=5, version=2)],
    )
    return release, nodes


@pytest.mark.parametrize(
    "change", ["schema", "missing_part", "hash", "project", "unknown_node"]
)
def test_broken_sources_are_not_partially_accepted(change):
    """壊れたgraphや未知kindを部分的に成功させない。"""
    release, nodes = fixture()
    if change == "schema":
        release.schema_version = 999
    elif change == "missing_part":
        nodes.pop()
    elif change == "hash":
        nodes[-1].payload["text"] += "x"
    elif change == "unknown_node":
        nodes[0].node_kind = "new_unrecognized_content"
    else:
        release.project_id = 4
    with pytest.raises(BadRequestError):
        build_projection(release, nodes, identity=uuid4())


def test_exact_capacity_and_node_boundaries(monkeypatch):
    """実測byte数とnode数の境界で、1だけ超えた場合も拒否する。"""
    release, nodes = fixture()
    identity = uuid4()
    value = build_projection(release, nodes, identity=identity)
    monkeypatch.setattr(
        "app.services.artifact_publication_projection.MAX_SNAPSHOT_BYTES",
        value.byte_size,
    )
    monkeypatch.setattr(
        "app.services.artifact_publication_projection.MAX_SNAPSHOT_NODES",
        len(value.nodes),
    )
    assert (
        build_projection(release, nodes, identity=identity).public_digest
        == value.public_digest
    )
    monkeypatch.setattr(
        "app.services.artifact_publication_projection.MAX_SNAPSHOT_NODES",
        len(value.nodes) - 1,
    )
    with pytest.raises(ArtifactReleaseTooLargeError):
        build_projection(release, nodes, identity=identity)
    monkeypatch.setattr(
        "app.services.artifact_publication_projection.MAX_SNAPSHOT_NODES",
        len(value.nodes),
    )
    monkeypatch.setattr(
        "app.services.artifact_publication_projection.MAX_SNAPSHOT_BYTES",
        value.byte_size - 1,
    )
    with pytest.raises(ArtifactReleaseTooLargeError):
        build_projection(release, nodes, identity=identity)
    raw = "".join(
        n["payload"]["text"]
        for n in value.nodes
        if n["node_kind"] == "test_design_part"
    )
    assert set(json.loads(raw)).isdisjoint({"id", "project_id", "updated_at"})
    assert all(len(canonical_bytes(n)) <= 256 * 1024 for n in value.nodes)


def test_public_screen_materializes_wireframe_without_internal_catalog_references():
    """画面の固定レイアウトを維持し、共通部品の内部IDと版は公開しない。"""
    release, nodes = fixture()
    part_id, root_id, source_layer, target_layer = (str(uuid4()) for _ in range(4))
    release.node_count += 1
    release.source_refs.append(dict(kind="specification", id=10, version=3))
    components = [
        {
            "id": root_id,
            "kind": "container",
            "name": "ヘッダー",
            "part_pin": {
                "part_id": part_id,
                "version": 1,
                "layer_ids": {source_layer: target_layer},
            },
        },
        {"id": target_layer, "parent_id": root_id, "name": "受付"},
    ]
    nodes.append(
        SimpleNamespace(
            id=uuid4(),
            parent_id=None,
            node_kind="specification",
            position=1,
            source_id=10,
            source_version=3,
            payload={
                "title": "受付画面",
                "kind": "screen",
                "summary": "受付用の画面",
                "status": "approved",
                "content": {
                    "type": "screen",
                    "artboards": [{"id": str(uuid4()), "components": components}],
                },
            },
        )
    )
    value = build_projection(release, nodes, identity=uuid4())
    projected = value.nodes[-1]["payload"]["content"]["artboards"][0]["components"]
    assert "part_pin" not in projected[0]
    assert projected[1] == components[1]
    assert components[0]["part_pin"]["part_id"] == part_id


def test_public_design_diagrams_only_link_approved_nodes_in_same_fixed_bundle():
    """元の設計IDを使わず、公開する固定版のノードを接続する。"""
    release, nodes = fixture()
    count = len(nodes)

    def add(source_id, title, kind="screen", status="approved", **content):
        release.source_refs.append(dict(kind="specification", id=source_id, version=3))
        nodes.append(
            SimpleNamespace(
                id=uuid4(),
                parent_id=None,
                node_kind="specification",
                position=len(nodes),
                source_id=source_id,
                source_version=3,
                payload={
                    "title": title,
                    "kind": kind,
                    "summary": "",
                    "status": status,
                    "content": {"type": kind, **content},
                },
            )
        )

    add(
        10,
        "受付",
        transitions=[
            {"target_id": 11, "name": "表示する接続", "condition": "入力済み"},
            {"target_id": 12, "name": "下書きへの接続"},
            {"target_id": 99, "name": "公開していない画面への接続"},
        ],
    )
    add(11, "完了")
    add(12, "作業中", status="draft")
    add(
        20,
        "台帳",
        kind="database",
        constraints=[{"kind": "foreign_key", "target_id": 21, "name": "担当ID"}],
        relationships=[
            {"target_id": 21, "name": "担当", "cardinality": "one_to_many"},
            {"target_id": 10, "name": "画面はER図のノードにしない"},
        ],
    )
    add(21, "担当テーブル", kind="database")
    release.node_count = len(nodes)

    value = build_projection(release, nodes, identity=uuid4())
    source, _, draft, table, _ = value.nodes[count:]
    assert source["payload"]["diagram_links"] == [
        {
            "target_ordinal": count + 1,
            "kind": "transition",
            "name": "表示する接続",
            "detail": "入力済み",
        }
    ]
    assert "diagram_links" not in draft["payload"]
    assert table["payload"]["diagram_links"] == [
        {
            "target_ordinal": count + 4,
            "kind": "foreign_key",
            "name": "担当ID",
            "detail": "",
        },
        {
            "target_ordinal": count + 4,
            "kind": "logical",
            "name": "担当",
            "detail": "one_to_many",
        },
    ]
    assert (
        build_projection(release, nodes, identity=uuid4()).public_digest
        == value.public_digest
    )


def test_public_api_does_not_contain_merged_design_id():
    """仮APIの統合先を示す内部IDを、公開用の内容へ残さない。"""
    release, nodes = fixture()
    release.node_count += 1
    content = {"type": "api", "method": "GET", "path": "/a", "superseded_by_id": 99}
    nodes.append(
        SimpleNamespace(
            id=uuid4(),
            parent_id=None,
            node_kind="specification",
            position=1,
            source_id=10,
            source_version=3,
            payload={
                "title": "統合済みAPI",
                "kind": "api",
                "summary": "",
                "status": "approved",
                "content": content,
            },
        )
    )
    projected = build_projection(release, nodes, identity=uuid4()).nodes[-1]
    assert projected["payload"]["content"] == {
        key: value for key, value in content.items() if key != "superseded_by_id"
    }


def test_public_test_graph_digest():
    """固定した識別子では公開用グラフのダイジェストが変わらない。"""
    release, nodes = fixture()
    release.id = UUID(int=1)
    ids = {node.id: UUID(int=i + 2) for i, node in enumerate(nodes)}
    for node in nodes:
        node.id, node.parent_id = ids[node.id], ids.get(node.parent_id)
    projection = build_projection(release, nodes, identity=UUID(int=99))
    assert (
        projection.public_digest
        == "72e09271b99f0b80211cedbf3ed549ccc4b790b8d3eea934d3a5ed0e582eaf18"
    )


def test_public_steps_hide_unpublished_design_names_and_numbers():
    """公開しない設計の名前を手順に残さず、内部の設計番号も公開しない。"""
    release, nodes = fixture()
    release.node_count += 2

    def step(name, **values):
        return {"id": str(uuid4()), "name": name, "kind": "api", **values}

    contents = {
        10: {
            "type": "api",
            "method": "GET",
            "path": "/a",
            "processing_steps": [
                step("公開するAPIを呼ぶ", specification_id=11),
                step("社外秘の与信APIを呼ぶ", specification_id=99),
                step("入力を確かめる"),
            ],
        },
        11: {"type": "api", "method": "GET", "path": "/b"},
    }
    for source_id, content in contents.items():
        nodes.append(
            SimpleNamespace(
                id=uuid4(),
                parent_id=None,
                node_kind="specification",
                position=len(nodes),
                source_id=source_id,
                source_version=3,
                payload={
                    "title": f"API{source_id}",
                    "kind": "api",
                    "summary": "",
                    "status": "approved",
                    "content": content,
                },
            )
        )
    projected = build_projection(release, nodes, identity=uuid4()).nodes[-2]
    steps = projected["payload"]["content"]["processing_steps"]
    assert [item["name"] for item in steps] == [
        "公開するAPIを呼ぶ",
        "公開対象外の設計",
        "入力を確かめる",
    ]
    assert not any("specification_id" in item for item in steps)
    # 固定版そのものは書き換えない。
    assert contents[10]["processing_steps"][1]["name"] == "社外秘の与信APIを呼ぶ"
