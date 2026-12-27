"""壊れた値や極端な値が、処理全体を失敗・停止させないことを確認する。"""

import base64
import struct
import time
import zlib
from io import BytesIO
from types import SimpleNamespace
from typing import Any, cast

import pytest
from PIL import Image

from app.core.exceptions import BadRequestError, RequirementPdfExportError
from app.services.body_image import BodyImageService
from app.services.design_ddl import expression, generation_expression
from app.services.design_mockup import safe_raster_url
from app.services.design_openapi import operations
from app.services.gantt_workbook import _wbs
from app.services.mcp_document_content import headings
from app.services.requirement_export_rich_pdf import PdfBuilder
from app.services.storage import StorageService
from app.services.test_design_cases import check_sources_size
from tests.fakes.storage import MemoryS3Client


def png_without_pixels() -> bytes:
    """画像データ部分だけを欠いたPNG。"""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def test_broken_image_is_rejected_without_error() -> None:
    content = png_without_pixels()
    url = "data:image/png;base64," + base64.b64encode(content).decode()
    assert safe_raster_url(url) is False
    with pytest.raises(BadRequestError):
        BodyImageService().validate_content(
            StorageService(MemoryS3Client()), "a.png", "image/png", content
        )


def test_deep_task_tree_is_numbered_in_order() -> None:
    tasks = [
        SimpleNamespace(id=i, parent_task_id=i - 1 or None) for i in range(1, 3001)
    ]
    tasks += [
        SimpleNamespace(id=5001, parent_task_id=None),
        SimpleNamespace(id=5002, parent_task_id=1),
    ]
    rows = _wbs(cast(Any, tasks))
    assert len(rows) == 3002
    assert [number for number, _ in rows[:3]] == ["1", "1.1", "1.1.1"]
    assert [(number, task.id) for number, task in rows[-2:]] == [
        ("1.2", 5002),
        ("2", 5001),
    ]


def test_heading_with_long_spaces_is_read_quickly() -> None:
    started = time.monotonic()
    [heading] = headings("# a" + " " * 99_990 + "b")
    assert time.monotonic() - started < 5
    assert heading["title_truncated"]
    titles = [row["title"] for row in headings("# 件名 ##\n## C#\n### ##\n# a # #")]
    assert titles == ["件名", "C#", "##", "a #"]


@pytest.mark.parametrize(
    "value",
    [
        "'it''s'",
        r"E'a\'b'",
        r"code ~ '^\d+$'",
        "amount > 0 AND (kind IN ('a', 'b'))",
        "ARRAY['a']::text[]",
    ],
)
def test_ddl_accepts_closed_expressions(value: str) -> None:
    assert expression(value) == value


@pytest.mark.parametrize(
    "value", ["'", '"', "(1", "1)", r"E'\'", r"'a\'", "$$a$$", "'a' || '"]
)
def test_ddl_rejects_expressions_that_swallow_following_sql(value: str) -> None:
    for check in (expression, generation_expression):
        with pytest.raises(ValueError):
            check(value)


def test_jpeg_with_excessive_scans_is_rejected_before_decoding() -> None:
    buffer = BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, "JPEG", progressive=True)
    content = buffer.getvalue()
    service, storage = BodyImageService(), StorageService(MemoryS3Client())
    assert service.validate_content(storage, "a.jpg", "image/jpeg", content) == "a.jpg"
    with pytest.raises(BadRequestError):
        service.validate_content(
            storage, "a.jpg", "image/jpeg", content + b"\xff\xda" * 100
        )


def test_openapi_import_limits_references_and_operations_before_checking() -> None:
    parameters: dict[str, Any] = {
        f"p{i}": {"$ref": f"#/components/parameters/p{i + 1}"} for i in range(11)
    }
    parameters["p11"] = {"name": "q", "in": "query"}

    def document(start: int, paths: int = 1) -> dict[str, Any]:
        operation = {
            "parameters": [{"$ref": f"#/components/parameters/p{start}"}],
            "responses": {"200": {"description": "ok"}},
        }
        return {
            "openapi": "3.1.0",
            "info": {"title": "t", "version": "1"},
            "paths": {f"/a{i}": {"get": operation} for i in range(paths)},
            "components": {"parameters": parameters},
        }

    assert len(operations(document(2, 100))) == 100
    with pytest.raises(BadRequestError, match="深すぎます"):
        operations(document(0))
    # 件数の超過は、参照を1件ずつ確かめる前に判定する。
    with pytest.raises(BadRequestError, match="100件まで"):
        operations(document(0, 101))


def test_repeated_long_text_is_rejected_before_saving_cases() -> None:
    source = {"item": {"name": "x" * 1_000_000}}
    check_sources_size({str(index): source for index in range(49)})
    with pytest.raises(BadRequestError):
        check_sources_size({str(index): source for index in range(51)})


def test_pdf_rejects_text_that_takes_too_long_to_wrap() -> None:
    assert PdfBuilder().markdown("あ" * 1000, "本文")
    with pytest.raises(RequirementPdfExportError, match="段落"):
        PdfBuilder().markdown("あ" * 50_001, "本文")
    with pytest.raises(RequirementPdfExportError, match="本文が長すぎます"):
        PdfBuilder().markdown(("あ" * 1000 + "\n\n") * 1000, "本文")
