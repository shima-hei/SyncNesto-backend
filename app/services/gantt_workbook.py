"""Build a project-internal SpreadsheetML workbook from committed schedule data."""

import re
from datetime import UTC, datetime, timedelta
from functools import cache
from io import BytesIO
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError, ForbiddenError
from app.models.user import User
from app.repositories.task_item import GanttWorkbookTask
from app.schemas.project_schedule import GanttWorkbookRequest
from app.services import project_schedule
from app.services.task import TaskService

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
BASE_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
SHEET_XML_START = (
    f"<?xml version='1.0' encoding='utf-8'?>\n<worksheet xmlns=\"{MAIN}\"><sheetData>"
).encode("utf-8")


@cache
def _column(number: int) -> str:
    result = ""
    while number:
        number, index = divmod(number - 1, 26)
        result = chr(65 + index) + result
    return result


class Sheet:
    def __init__(
        self,
        *,
        widths: tuple[float, ...] = (),
        freeze_header: bool = False,
        auto_filter: bool = False,
    ) -> None:
        """widths は1列目からの列幅（文字数）。

        見出し固定とフィルタは1行目を見出しとする。
        """
        self._rows = BytesIO()
        self.next_row = 1
        self.widths = widths
        self.freeze_header = freeze_header
        self.auto_filter = auto_filter
        self.last_column = 0

    def row(self, values: list[object], fills: range = range(0)) -> None:
        number = self.next_row
        self.last_column = max(self.last_column, len(values))
        cells: list[str] = []
        for column, value in enumerate(values, 1):
            if value is None or value == "":
                continue
            coordinate = f"{_column(column)}{number}"
            if isinstance(value, int):
                cells.append(f'<c r="{coordinate}"><v>{escape(str(value))}</v></c>')
            else:
                text = escape(ILLEGAL_XML.sub("", str(value))[:32767])
                element = (
                    f'<t xml:space="preserve">{text}</t>'
                    if text
                    else '<t xml:space="preserve" />'
                )
                cells.append(
                    f'<c r="{coordinate}" t="inlineStr"><is>{element}</is></c>'
                )
        cells.extend(f'<c r="{_column(column)}{number}" s="1" />' for column in fills)
        row = (
            f'<row r="{number}">{"".join(cells)}</row>'
            if cells
            else f'<row r="{number}" />'
        )
        self._rows.write(row.encode("utf-8", errors="xmlcharrefreplace"))
        self.next_row += 1

    def _head(self) -> bytes:
        if not (self.widths or self.freeze_header):
            return SHEET_XML_START
        parts = [SHEET_XML_START.decode("utf-8").removesuffix("<sheetData>")]
        if self.freeze_header:
            parts.append(
                '<sheetViews><sheetView workbookViewId="0">'
                '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft"'
                ' state="frozen"/>'
                '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
                "</sheetView></sheetViews>"
            )
        if self.widths:
            columns = "".join(
                f'<col min="{index}" max="{index}" width="{width:g}" customWidth="1"/>'
                for index, width in enumerate(self.widths, 1)
            )
            parts.append(f"<cols>{columns}</cols>")
        parts.append("<sheetData>")
        return "".join(parts).encode("utf-8")

    def _tail(self) -> bytes:
        tail = "</sheetData>"
        if self.auto_filter and self.last_column:
            last = f"{_column(self.last_column)}{max(self.next_row - 1, 1)}"
            tail += f'<autoFilter ref="A1:{last}"/>'
        return f"{tail}</worksheet>".encode("utf-8")

    def write_to(self, archive: ZipFile, path: str) -> None:
        with archive.open(path, "w") as part, self._rows.getbuffer() as rows:
            part.write(self._head())
            part.write(rows)
            part.write(self._tail())


def _write_xml(archive: ZipFile, path: str, element: ET.Element) -> None:
    archive.writestr(path, ET.tostring(element, encoding="utf-8", xml_declaration=True))


def _pack(sheets: dict[str, Sheet]) -> bytes:
    workbook = ET.Element("workbook", xmlns=MAIN, attrib={"xmlns:r": REL})
    sheet_list = ET.SubElement(workbook, "sheets")
    file_relations = ET.Element("Relationships", xmlns=PACKAGE)
    ET.SubElement(
        file_relations,
        "Relationship",
        Id="rId1",
        Type=f"{REL}/officeDocument",
        Target="xl/workbook.xml",
    )
    workbook_relations = ET.Element("Relationships", xmlns=PACKAGE)
    ET.SubElement(
        workbook_relations,
        "Relationship",
        Id="styles",
        Type=f"{REL}/styles",
        Target="styles.xml",
    )
    content = ET.Element("Types", xmlns=TYPES)
    ET.SubElement(
        content,
        "Default",
        Extension="rels",
        ContentType="application/vnd.openxmlformats-package.relationships+xml",
    )
    ET.SubElement(content, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(
        content,
        "Override",
        PartName="/xl/workbook.xml",
        ContentType=f"{BASE_TYPE}.sheet.main+xml",
    )
    ET.SubElement(
        content,
        "Override",
        PartName="/xl/styles.xml",
        ContentType=f"{BASE_TYPE}.styles+xml",
    )
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for index, (name, sheet) in enumerate(sheets.items(), 1):
            relation, target = f"rId{index}", f"worksheets/sheet{index}.xml"
            ET.SubElement(
                sheet_list,
                "sheet",
                name=name,
                sheetId=str(index),
                attrib={"r:id": relation},
            )
            ET.SubElement(
                workbook_relations,
                "Relationship",
                Id=relation,
                Type=f"{REL}/worksheet",
                Target=target,
            )
            ET.SubElement(
                content,
                "Override",
                PartName=f"/xl/{target}",
                ContentType=f"{BASE_TYPE}.worksheet+xml",
            )
            sheet.write_to(archive, f"xl/{target}")
        _write_xml(archive, "_rels/.rels", file_relations)
        _write_xml(archive, "xl/_rels/workbook.xml.rels", workbook_relations)
        _write_xml(archive, "[Content_Types].xml", content)
        _write_xml(archive, "xl/workbook.xml", workbook)
        archive.writestr("xl/styles.xml", STYLES)
    return stream.getvalue()


STYLES = f"""<?xml version="1.0" encoding="UTF-8"?>
<styleSheet xmlns="{MAIN}">
  <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid">
      <fgColor rgb="FF7298BD"/><bgColor indexed="64"/>
    </patternFill></fill>
  </fills>
  <borders count="1">
    <border><left/><right/><top/><bottom/><diagonal/></border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="2">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="0" fillId="2" borderId="0" xfId="0" applyFill="1"/>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>
"""


def _wbs(tasks: list[GanttWorkbookTask]) -> list[tuple[str, GanttWorkbookTask]]:
    by_parent: dict[int | None, list[GanttWorkbookTask]] = {}
    ids = {task.id for task in tasks}
    for task in tasks:
        parent = task.parent_task_id if task.parent_task_id in ids else None
        by_parent.setdefault(parent, []).append(task)

    def numbered(parent: int | None, prefix: str):
        # 後ろから積み、取り出すときに並び順へ戻す。
        rows = enumerate(by_parent.get(parent, []), 1)
        return [(f"{prefix}{index}", task) for index, task in rows][::-1]

    # 親子の深さに上限がないため、再帰を使わない。
    result: list[tuple[str, GanttWorkbookTask]] = []
    stack = numbered(None, "")
    while stack:
        number, task = stack.pop()
        result.append((number, task))
        stack.extend(numbered(task.id, number + "."))
    return result


MAX_WORKBOOK_TASKS = 10_000
MAX_WORKBOOK_CELLS = 500_000


def generate_gantt_workbook(
    db: Session, project_id: int, request: GanttWorkbookRequest, actor: User
) -> bytes:
    project_schedule.require_internal(actor)
    if request.audience == "external":
        raise ForbiddenError("社外向けExcelの公開項目が設定されていません。")
    span = (request.end - request.start).days + 1
    if not 1 <= span <= 366:
        raise BadRequestError("Excelには1日〜366日の表示範囲を指定してください。")
    task_ids = set(request.task_ids) if request.scope == "visible" else None
    tasks, edges, milestones = TaskService().get_gantt_workbook(
        db, project_id, task_ids
    )
    if len(tasks) > MAX_WORKBOOK_TASKS:
        raise BadRequestError(
            "Excelへ出力できるタスクは10,000件までです。対象を絞ってください。"
        )
    selected = {task.id: task for task in tasks}
    filled = 0
    gantt, wbs, relations, holidays = (Sheet() for _ in range(4))
    date_columns = [request.start + timedelta(days=i) for i in range(span)]
    gantt.row(
        [
            "社内向け",
            "表示行" if request.scope == "visible" else "案件全件",
            request.start,
            request.end,
        ]
    )
    gantt.row(
        [
            "出力日時 UTC",
            datetime.now(UTC).isoformat(),
            "各行に確定済みのタスク版を記録",
        ]
    )
    gantt.row(["WBS", "コード", "タスク", "開始", "終了", "版", *date_columns])
    for milestone in milestones:
        if request.start <= milestone.target_date <= request.end:
            gantt.row(
                ["マイルストーン", milestone.id, milestone.title, milestone.target_date]
            )
    events = project_schedule.read_calendar(db, project_id, request.start, request.end)
    holidays.row(["日付", "登録された非稼働日"])
    for event in events:
        gantt.row([event.kind, event.id, event.title, event.event_date])
        if event.kind == "holiday":
            holidays.row([event.event_date, event.title])
    wbs.row(
        [
            "WBS",
            "ID",
            "タスクコード",
            "タスク",
            "親ID",
            "工程",
            "担当ID",
            "状態",
            "開始",
            "終了",
            "見積（分）",
            "計画（分）",
            "実績（分）",
            "残（分）",
            "版",
        ]
    )
    for number, task in _wbs(tasks):
        start, end = task.start_date or task.due_date, task.due_date or task.start_date
        fills = range(0)
        if start is not None and end is not None:
            first, last = max(start, request.start), min(end, request.end)
            fills = range(
                7 + (first - request.start).days, 8 + (last - request.start).days
            )
            filled += len(fills)
            if filled > MAX_WORKBOOK_CELLS:
                raise BadRequestError(
                    "Excelの出力量が上限を超えます。表示期間を短くしてください。"
                )
        gantt.row(
            [
                number,
                task.task_code,
                task.title,
                task.start_date,
                task.due_date,
                task.version,
            ],
            fills,
        )
        wbs.row(
            [
                number,
                task.id,
                task.task_code,
                task.title,
                task.parent_task_id,
                task.phase_name,
                task.assignee_id,
                task.status,
                task.start_date,
                task.due_date,
                task.estimated_minutes,
                task.planned_minutes,
                task.actual_minutes,
                task.remaining_minutes,
                task.version,
            ]
        )
    relations.row(
        ["種類", "前提・依存元", "影響タスク", "必要日", "相手", "状態", "出典"]
    )
    for edge in edges:
        predecessor, successor = (
            selected.get(edge.predecessor_task_id),
            selected.get(edge.successor_task_id),
        )
        if predecessor and successor:
            relations.row(
                [
                    "依存",
                    predecessor.task_code,
                    successor.task_code,
                    None,
                    None,
                    f"終了→開始 / ラグ {edge.lag_days}日",
                ]
            )
    for assumption in project_schedule.read_assumptions(db, project_id, actor):
        affected = [
            selected[task_id].task_code
            for task_id in assumption.task_ids
            if task_id in selected
        ]
        if request.scope == "all" or affected:
            source = assumption.source
            relations.row(
                [
                    "前提",
                    assumption.title,
                    ", ".join(affected),
                    assumption.needed_on,
                    assumption.contact,
                    assumption.state,
                    f"{source.kind} #{source.id}" if source else None,
                ]
            )
    return _pack(
        {"ガント": gantt, "WBS": wbs, "前提・依存": relations, "祝日": holidays}
    )
