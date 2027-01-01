"""2つの版の設計を、利用者が読む項目の単位で数える。"""

from uuid import UUID

import pytest

from app.services.design_changes import design_changes, design_document

pytestmark = pytest.mark.no_db


def uid(number: int) -> str:
    return str(UUID(int=number))


def screen(**content) -> dict:
    return design_document("在庫一覧", "", {"type": "screen", **content})


def field(number: int, name: str, **values) -> dict:
    return {"id": uid(number), "name": name, **values}


def summary(kind: str, before: dict, after: dict) -> list[tuple]:
    return [
        (change.section, change.name, change.kind, [d.path for d in change.details])
        for change in design_changes(kind, before, after)
    ]


def test_screen_items_steps_and_order_are_counted_separately():
    """項目は1件ずつ、処理の中の変更は親のイベントに含め、並べ替えも1件にする。"""
    step = {"id": uid(11), "name": "検索", "condition": ""}
    before = screen(
        fields=[field(1, "店舗"), field(2, "状態"), field(3, "旧項目")],
        actions=[field(10, "検索", steps=[step])],
        route="/stocks",
    )
    after = screen(
        fields=[field(2, "状態"), field(1, "店舗", required=True), field(4, "入荷日")],
        actions=[
            field(
                10,
                "検索",
                steps=[{**step, "condition": "欠品だけ"}, field(12, "並べ替え")],
            )
        ],
        route="/stock",
    )
    assert summary("screen", before, after) == [
        ("basic", "", "changed", ["route"]),
        ("fields", "店舗", "changed", ["required"]),
        ("fields", "入荷日", "added", []),
        ("fields", "旧項目", "removed", []),
        ("fields", "", "changed", ["@order"]),
        (
            "actions",
            "検索",
            "changed",
            [f"steps/{uid(11)}/condition", f"steps/{uid(12)}"],
        ),
    ]
    assert summary("screen", after, after) == []


def test_layouts_of_the_same_state_are_one_change():
    """同じ状態のHTMLとワイヤーフレームは1件とし、番号の印の位置は数えない。"""
    html = {"id": uid(1), "name": "基本表示", "html": "<p>A</p>"}
    board = {"id": uid(2), "name": "基本表示"}
    before = screen(mockups=[html], artboards=[board])
    after = screen(
        mockups=[
            {**html, "html": "<p>B</p>"},
            {"id": uid(3), "name": "空の表示", "html": "<p>なし</p>"},
        ],
        artboards=[{**board, "width": 800}],
    )
    changes = design_changes("screen", before, after)
    assert [(c.section, c.name, c.kind) for c in changes] == [
        ("layouts", "基本表示", "changed"),
        ("layouts", "空の表示", "added"),
    ]
    assert [d.path for d in changes[0].details] == [
        f"mockups/{uid(1)}",
        f"artboards/{uid(2)}",
    ]
    # 原本は返さない。
    assert all(d.before is None and d.after is None for d in changes[0].details)


def test_empty_values_and_management_fields_are_not_changes():
    """空の値の違いと、所属・確認の管理情報は改修として数えない。0は値として扱う。"""
    before = screen(fields=[field(1, "数量")]) | {"notes": None}
    assert summary("screen", before, screen(fields=[field(1, "数量")])) == []
    zero = screen(fields=[field(1, "数量", minimum=0)])
    assert summary("screen", before, zero) == [
        ("fields", "数量", "changed", ["minimum"])
    ]
    api = {"type": "api", "path": "/x"}
    assert (
        summary(
            "api",
            design_document("X", "", api),
            design_document("X", "", {**api, "superseded_by_id": 3}),
        )
        == []
    )


def test_openapi_parts_and_database_columns():
    """APIは引数・応答ごと、DBは列ごとに数える。"""

    def operation(**values) -> dict:
        return design_document(
            "在庫", "", {"type": "api", "path": "/stocks", "operation": values}
        )

    query = {"name": "q", "in": "query", "schema": {"type": "string"}}
    ok = {"200": {"description": "成功"}}
    assert summary(
        "api",
        operation(parameters=[query], responses=ok),
        operation(
            parameters=[{**query, "schema": {"type": "integer"}}],
            responses={**ok, "404": {"description": "なし"}},
        ),
    ) == [
        ("operation", "q", "changed", ["schema/type"]),
        ("operation", "404", "added", []),
    ]
    table = {"type": "database", "physical_name": "stocks"}
    column = {"id": uid(1), "physical_name": "quantity", "data_type": "integer"}
    assert summary(
        "database",
        design_document("在庫", "", {**table, "columns": [column]}),
        design_document(
            "在庫", "", {**table, "columns": [{**column, "nullable": False}]}
        ),
    ) == [("columns", "quantity", "changed", ["nullable"])]


def test_legacy_revision_outside_current_rules_is_compared_as_saved():
    """今の検証を通らない古い版も、比較できずに失敗させない。"""
    old = design_document(
        "旧", "", {"type": "screen", "screen_kind": "other", "廃止した項目": "値"}
    )
    assert [c.item_id for c in design_changes("screen", old, screen())] == [
        "title",
        "廃止した項目",
    ]
