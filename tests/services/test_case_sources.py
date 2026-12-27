"""単一ケースの実行・再確認時も一覧と同じ設計内容を使用する。"""

from datetime import UTC, datetime
from uuid import uuid4

from app.schemas.test_design import TestDesignRead as DesignRead
from app.services.test_design_cases import case_sources, case_targets, target_sources


def test_single_case_uses_the_same_source_as_the_full_list():
    """単独・表展開・無効化と区切り行を同じ条件で判定する。"""
    table, item, standalone, spacer, active, disabled = [uuid4() for _ in range(6)]
    design = DesignRead.model_validate(
        {
            "id": 1,
            "project_id": 1,
            "name": "設計",
            "version": 1,
            "updated_at": datetime.now(UTC),
            "pattern_tables": [{"id": table, "name": "組合せ"}],
            "items": [
                {"id": item, "code": "T1", "pattern_table_id": table},
                {"id": standalone, "code": "T2"},
                {"id": spacer, "code": "T3", "is_spacer": True},
            ],
            "patterns": [
                {"id": active, "code": "P1", "table_id": table},
                {"id": disabled, "code": "P2", "table_id": table, "enabled": False},
            ],
            "factors": [],
            "levels": [],
            "values": [],
            "links": [],
            "columns": [],
            "layout": {},
        }
    )
    all_sources = case_sources(design)
    assert set(all_sources) == {str(standalone), f"{item}:{active}"}
    targets = case_targets(design)
    assert [key for key, _, _ in targets] == [f"{item}:{active}", str(standalone)]
    assert target_sources(design, targets[:1]) == {
        f"{item}:{active}": all_sources[f"{item}:{active}"]
    }
    for key, source in all_sources.items():
        assert case_sources(design, only_key=key) == {key: source}
    for missing in (str(spacer), f"{item}:{disabled}", str(uuid4())):
        assert case_sources(design, only_key=missing) == {}
