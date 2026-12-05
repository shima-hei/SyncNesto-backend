"""設計の版・指摘・項目関連が共有する参照パス。"""

import json
import re
from hashlib import sha256

MISSING = object()
WIREFRAME_AREA = re.compile(
    r"^(content/artboards/[^/]+)/area/([0-9]{1,4})/([0-9]{1,4})/([0-9]{1,4})/([0-9]{1,4})$"
)
LAYOUT_ANNOTATION = re.compile(r"^content/annotations/[^/]+$")
REVIEW_ITEM = re.compile(
    r"^content/(?:(states|mappings|transitions)/[^/]+"
    r"|actions/[^/]+/steps/[^/]+/api_use/items/[^/]+)$"
)


def design_value(row, path: str):
    """項目UUIDとエスケープ済みキーを、生の設計値へ解決する。"""
    if path in {"title", "summary"}:
        return getattr(row, path, MISSING)
    parts = path.split("/")
    if parts[0] != "content":
        return MISSING
    value = row.content
    for index, token in enumerate(parts[1:], start=1):
        part = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            if part in value or token in value:
                value = value[part] if part in value else value[token]
            elif parts[index - 1] == "properties":
                value = next(
                    (
                        item
                        for item in value.values()
                        if isinstance(item, dict) and item.get("x-syncnesto-id") == part
                    ),
                    MISSING,
                )
            else:
                return MISSING
        elif isinstance(value, list):
            if parts[:index] == [
                "content",
                "operation",
                "parameters",
            ] and part.startswith("@"):
                location, separator, name = part[1:].partition(":")
                matches = [
                    item
                    for item in value
                    if separator
                    and name
                    and isinstance(item, dict)
                    and item.get("in") == location
                    and item.get("name") == name
                ]
                value = matches[0] if len(matches) == 1 else MISSING
            else:
                value = next(
                    (
                        item
                        for item in value
                        if isinstance(item, dict)
                        and str(item.get("id", item.get("x-syncnesto-id"))) == part
                    ),
                    MISSING,
                )
        else:
            return MISSING
        if value is MISSING:
            return MISSING
    return value


def design_field(row, path: str) -> str | None:
    """指摘・項目対応が参照するスカラー値を返す。"""
    value = design_value(row, path)
    if value is MISSING:
        return None
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return None
    return (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, sort_keys=True)
    )


def review_snapshot(row, path: str) -> str | None:
    """レイアウト上の領域を検証し、対象版と照合できる指摘値を返す。"""
    if path == "content" and row.kind == "database":
        return json.dumps(
            {"title": row.title, "summary": row.summary, "content": row.content},
            ensure_ascii=False,
            sort_keys=True,
        )
    if path == "screen" and row.kind == "screen":
        return json.dumps(
            {
                "title": row.title,
                "summary": row.summary,
                "route": row.content.get("route", ""),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    if LAYOUT_ANNOTATION.fullmatch(path):
        annotation = design_value(row, path)
        if not isinstance(annotation, dict):
            return None
        body = json.dumps(annotation, ensure_ascii=False, sort_keys=True).encode()
        return f"{annotation['target_kind']}の注釈\n{sha256(body).hexdigest()}"
    if item := REVIEW_ITEM.fullmatch(path):
        value = design_value(row, path)
        if not isinstance(value, dict):
            return None
        label = {
            "states": "状態・権限",
            "mappings": "対応・変換",
            "transitions": "画面遷移",
            None: "API利用要求",
        }[item[1]]
        name = value.get("name") or value.get("audience") or ""
        body = json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
        return f"{label} {name}\n{sha256(body).hexdigest()}"
    area = WIREFRAME_AREA.fullmatch(path)
    if area is None:
        return design_field(row, path)
    board = design_value(row, area[1])
    if not isinstance(board, dict):
        return None
    x, y, width, height = map(int, area.groups()[1:])
    if (
        width < 1
        or height < 1
        or x + width > board.get("width", 1024)
        or y + height > board.get("height", 650)
    ):
        return None
    body = json.dumps(board, ensure_ascii=False, sort_keys=True).encode()
    digest = sha256(body).hexdigest()
    return f"{board.get('name', '')}（X {x}・Y {y}、{width} × {height}）\n{digest}"
