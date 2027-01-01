"""2つの版の設計を、利用者が読む項目の単位で比べる。"""

from collections.abc import Iterator
from typing import Any

from pydantic import JsonValue, TypeAdapter, ValidationError

from app.schemas.specification import (
    DesignChange,
    DesignChangeDetail,
    DesignChangeKind,
    SpecificationContent,
)

CONTENT = TypeAdapter(SpecificationContent)
# 実装する内容ではない、図・確認・参照版の管理情報。
IGNORED = {
    "type",
    "collection_id",
    "annotations",
    "representative_preview",
    "superseded_by_id",
    "detail_confirmed",
}
NESTED_IGNORED = {
    "id",
    "x-syncnesto-id",
    "x-syncnesto-property-order",
    "contract_version",
}
LAYOUTS = ("mockups", "artboards", "layout_images")
LISTS = {
    "screen": (
        "fields",
        "actions",
        "states",
        "transitions",
        "mappings",
        "shared_layouts",
    ),
    "api": (
        "request_fields",
        "response_fields",
        "responses",
        "processing_steps",
        "mappings",
    ),
    "database": ("columns", "constraints", "indexes", "relationships", "mappings"),
}


def design_document(title: str, summary: str, content: dict) -> dict:
    """保存した時期による既定値の違いを、今のschemaでそろえる。"""
    try:
        content = CONTENT.validate_python(content).model_dump(mode="json")
    except ValidationError:
        # 今の検証を通らない古い版も、保存したままの値で比べる。
        pass
    return {"title": title, "summary": summary, **content}


def _blank(value: Any) -> bool:
    """未入力と既定の空は同じとみなす。0は値として扱う。"""
    return value is None or value is False or value in ("", [], {})


def _equal(before: Any, after: Any) -> bool:
    if isinstance(before, dict) and isinstance(after, dict):
        return all(
            _equal(before.get(key), after.get(key))
            for key in before.keys() | after.keys()
        )
    if isinstance(before, list) and isinstance(after, list):
        return len(before) == len(after) and all(
            _equal(old, new) for old, new in zip(before, after, strict=True)
        )
    return (_blank(before) and _blank(after)) or (
        before == after and isinstance(before, bool) == isinstance(after, bool)
    )


def _identified(value: Any) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, dict) and item.get("id") for item in value)
    )


def _kind(before: Any, after: Any) -> DesignChangeKind:
    return "added" if before is None else "removed" if after is None else "changed"


def _name(item: dict) -> str:
    return item.get("name") or item.get("physical_name") or ""


def _names(items: list[dict]) -> list[JsonValue]:
    return [_name(item) for item in items]


def _by_id(items: list[dict]) -> dict[str, dict]:
    """IDのない古い項目は、並び順で対応付ける。"""
    return {item.get("id") or f"#{index}": item for index, item in enumerate(items)}


def _reordered(before: list[dict], after: list[dict]) -> bool:
    """追加・削除を除き、残った項目の順番だけを比べる。"""
    old, new = list(_by_id(before)), list(_by_id(after))
    return [key for key in old if key in new] != [key for key in new if key in old]


def _details(before: Any, after: Any, path: str) -> Iterator[DesignChangeDetail]:
    """項目の中を、値の違う場所まで掘り下げる。"""
    if _equal(before, after):
        return
    if isinstance(before, dict) and isinstance(after, dict):
        for key in dict.fromkeys([*after, *before]):
            # API利用要求の確認状況（status）は、実装する内容に含めない。
            if key in NESTED_IGNORED or (key == "status" and "expected" in after):
                continue
            child = f"{path}/{key}" if path else key
            yield from _details(before.get(key), after.get(key), child)
        return
    lists: list[Any] = [value or [] for value in (before, after)]
    if any(map(_identified, lists)) and all(
        not value or _identified(value) for value in lists
    ):
        old, new = map(_by_id, lists)
        for key in dict.fromkeys([*new, *old]):
            if key in old and key in new:
                yield from _details(old[key], new[key], f"{path}/{key}")
            else:
                yield DesignChangeDetail(
                    path=f"{path}/{key}",
                    kind=_kind(old.get(key), new.get(key)),
                    before=old.get(key),
                    after=new.get(key),
                )
        if _reordered(*lists):
            yield DesignChangeDetail(
                path=f"{path}/@order", before=_names(lists[0]), after=_names(lists[1])
            )
        return
    yield DesignChangeDetail(path=path, before=before, after=after)


def _basic(before: dict, after: dict, skipped: set[str]) -> Iterator[DesignChange]:
    """一覧ではない値は、1項目ずつ数える。"""
    for key in dict.fromkeys([*after, *before]):
        if key not in skipped and not _equal(before.get(key), after.get(key)):
            detail = DesignChangeDetail(
                path=key, before=before.get(key), after=after.get(key)
            )
            yield DesignChange(
                section="basic", item_id=key, kind="changed", details=[detail]
            )


def _items(before: list, after: list, section: str) -> Iterator[DesignChange]:
    old, new = _by_id(before), _by_id(after)
    for key in dict.fromkeys([*new, *old]):
        past, present = old.get(key), new.get(key)
        details = (
            list(_details(past, present, ""))
            if past is not None and present is not None
            else []
        )
        if past is None or present is None or details:
            yield DesignChange(
                section=section,
                item_id=key,
                name=_name(present or past or {}),
                kind=_kind(past, present),
                before=past if present is None else None,
                after=present if past is None else None,
                details=details,
            )
    if _reordered(before, after):
        yield DesignChange(
            section=section,
            kind="changed",
            details=[
                DesignChangeDetail(
                    path="@order", before=_names(before), after=_names(after)
                )
            ],
        )


def _layouts(before: dict, after: dict) -> Iterator[DesignChange]:
    """同じ状態を表すHTML・ワイヤーフレーム・画像は、1つの見本として数える。"""
    groups: dict[tuple, list[tuple[str, str, DesignChangeKind | None]]] = {}
    for section in LAYOUTS:
        old, new = (_by_id(value.get(section) or []) for value in (before, after))
        for key in dict.fromkeys([*new, *old]):
            past, present = old.get(key), new.get(key)
            item = present or past or {}
            kind: DesignChangeKind | None = (
                None if _equal(past, present) else _kind(past, present)
            )
            group = (item.get("state_id"), item.get("name") or "")
            groups.setdefault(group, []).append((section, key, kind))
    for (_, name), entries in groups.items():
        kinds: set[DesignChangeKind | None] = {kind for _, _, kind in entries}
        if kinds == {None}:
            continue
        only = next(iter(kinds)) if len(kinds) == 1 else None
        yield DesignChange(
            section="layouts",
            item_id=entries[0][1],
            name=name,
            kind=only or "changed",
            details=[
                DesignChangeDetail(path=f"{section}/{key}", kind=kind)
                for section, key, kind in entries
                if kind is not None
            ],
        )


def _operation(before: dict, after: dict) -> Iterator[DesignChange]:
    """OpenAPI定義は、パラメータ・本文・応答ごとに数える。"""

    def parts(operation: dict) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {}
        for key, value in operation.items():
            if key == "parameters" and isinstance(value, list):
                for index, item in enumerate(value):
                    entry = item if isinstance(item, dict) else {}
                    name = entry.get("name") or entry.get("$ref") or index
                    result[f"parameters/{entry.get('in', '')}:{name}"] = item
            elif key == "responses" and isinstance(value, dict):
                for status, item in value.items():
                    result[f"responses/{status}"] = item
            elif key not in NESTED_IGNORED:
                result[key] = value
        return result

    old, new = parts(before), parts(after)
    for key in dict.fromkeys([*new, *old]):
        past, present = old.get(key), new.get(key)
        details = list(_details(past, present, ""))
        if details:
            yield DesignChange(
                section="operation",
                item_id=key[:300],
                name=key.rpartition("/")[2].rpartition(":")[2][:200],
                kind=_kind(past, present),
                before=past if present is None else None,
                after=present if past is None else None,
                details=details if past is not None and present is not None else [],
            )


def design_changes(kind: str, before: dict, after: dict) -> list[DesignChange]:
    """`design_document` でそろえた2つの内容の違いを、画面の見出し順に返す。"""
    lists = LISTS[kind]
    result = list(
        _basic(before, after, {*IGNORED, *lists, *LAYOUTS, "operation", "id"})
    )
    if kind == "screen":
        result.extend(_layouts(before, after))
    if kind == "api":
        result.extend(
            _operation(before.get("operation") or {}, after.get("operation") or {})
        )
    for section in lists:
        result.extend(
            _items(before.get(section) or [], after.get(section) or [], section)
        )
    return result
