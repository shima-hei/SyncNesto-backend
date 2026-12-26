"""Q&AのExcel・CSV出力とCSV取り込み（QA-009、AC-35・AC-36）を実PostgreSQLで検証する。"""

import csv
import io
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from sqlalchemy import func, select

from app.models.audit_log import AuditLog
from app.models.qa import QaItem
from app.models.user import UserType
from app.services.qa_transfer import _guard, _unguard
from tests.helpers.auth import authorize_as

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
LONG_TEXT = "長文の質問です。\n2行目：記号 <&>\"' と絵文字 🙂\n" + "あ" * 3000


@pytest.fixture
def qa(client, db, create_test_user, create_test_project, assign_project_role):
    """管理者・メンバー2人（同名を含む）・閲覧者・ゲスト種別を同じ案件に所属させる。"""
    project = create_test_project()
    users = {}
    for key, name, role in (
        ("admin", "管理 花子", "project_admin"),
        ("member", "回答 太郎", "member"),
        ("twin", "回答 太郎", "member"),
        ("viewer", "閲覧 次郎", "viewer"),
        ("guest", "顧客 一郎", "member"),
    ):
        user = create_test_user(email=f"{key}@example.com", name=name)
        assign_project_role(user=user, project=project, role_key=role)
        users[key] = user
    users["guest"].user_type = UserType.GUEST
    db.commit()

    def as_(key: str):
        authorize_as(client, users[key])
        return client

    return f"/projects/{project.id}", users, as_


def ok(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def csv_rows(response) -> list[list[str]]:
    assert response.content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


def xlsx_rows(response) -> list[list[str]]:
    """インライン文字列だけで書かれたシートを、列の位置を保って読む。"""
    with ZipFile(io.BytesIO(response.content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.iter(f"{MAIN}row"):
        values: dict[int, str] = {}
        for cell in row.iter(f"{MAIN}c"):
            column = 0
            for letter in "".join(ch for ch in cell.attrib["r"] if ch.isalpha()):
                column = column * 26 + ord(letter) - 64
            values[column] = "".join(text.text or "" for text in cell.iter(f"{MAIN}t"))
        rows.append([values.get(index, "") for index in range(1, 14)])
    return rows


def xlsx_layout(response) -> tuple[str | None, int, str | None]:
    """見出し固定の分割位置、列幅の指定数、フィルタ範囲を返す。"""
    with ZipFile(io.BytesIO(response.content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    pane = sheet.find(f"{MAIN}sheetViews/{MAIN}sheetView/{MAIN}pane")
    widths = sheet.findall(f"{MAIN}cols/{MAIN}col")
    assert all(float(col.attrib["width"]) > 8 for col in widths)
    found = sheet.find(f"{MAIN}autoFilter")
    return (
        pane.attrib.get("state") if pane is not None else None,
        len(widths),
        found.attrib["ref"] if found is not None else None,
    )


def test_export_matches_filters_columns_and_audience(qa):
    """絞り込み結果と列が一致し、文字化けせず、ゲスト種別には顧客公開だけを出す。"""
    base, users, as_ = qa
    client = as_("admin")
    category = ok(client.post(base + "/qa-categories", json={"name": "帳票"}), 201)
    first = ok(
        client.post(
            base + "/qa-items",
            json={
                "title": "=SUM(A1)",
                "question": LONG_TEXT,
                "answerer_id": users["member"].id,
                "category_id": category["id"],
                "due_date": "2026-01-05",
            },
        ),
        201,
    )
    ok(
        client.post(
            base + "/qa-items",
            json={"title": "顧客への確認", "visibility": "customer"},
        ),
        201,
    )
    task = ok(
        client.post(
            f"{base}/qa-items/{first['id']}/tasks", json={"version": first["version"]}
        ),
        201,
    )
    ok(client.post(base + "/qa-items", json={"title": "3件目"}), 201)
    current = ok(client.get(f"{base}/qa-items/{first['id']}"))
    answered = ok(
        as_("member").post(
            f"{base}/qa-items/{first['id']}/answer",
            json={"version": current["version"], "answer": "-1日で良いです"},
        )
    )
    assert answered["status"] == "awaiting_confirmation"

    client = as_("viewer")
    params = {"status": ["awaiting_answer", "awaiting_confirmation"], "sort": "code"}
    listing = ok(client.get(base + "/qa-items", params=params))
    expected = [item["qa_code"] for item in listing["items"]]
    assert expected == ["QA-1", "QA-2", "QA-3"]
    narrowed = {**params, "q": "SUM"}

    workbook = client.get(base + "/qa-items/export", params=narrowed)
    assert workbook.status_code == 200, workbook.text
    assert "attachment" in workbook.headers["content-disposition"]
    assert workbook.headers["cache-control"] == "private, no-store"
    rows = xlsx_rows(workbook)
    assert rows[0] == [
        "ID",
        "件名",
        "質問内容",
        "分類",
        "質問者",
        "回答者",
        "回答希望日",
        "ステータス",
        "回答内容",
        "回答日",
        "解決日",
        "公開範囲",
        "関連項目",
    ]
    row = rows[1]
    assert len(rows) == 2
    assert row[:9] == [
        "QA-1",
        "=SUM(A1)",
        LONG_TEXT,
        "帳票",
        "管理 花子",
        "回答 太郎",
        "2026-01-05",
        "確認待ち",
        "-1日で良いです",
    ]
    assert row[9] and not row[10]
    assert row[11:] == ["社内限定", f"タスク {task['task_code']}"]
    # 見出し行を固定し、列幅とフィルタを全列に付ける。
    assert xlsx_layout(workbook) == ("frozen", 13, "A1:M2")

    text = client.get(base + "/qa-items/export", params={**params, "format": "csv"})
    assert text.headers["content-type"].startswith("text/csv")
    rows = csv_rows(text)
    assert [row[0] for row in rows[1:]] == expected
    # 数式として解釈される先頭文字には「'」を付ける。
    assert rows[1][1] == "'=SUM(A1)" and rows[1][8] == "'-1日で良いです"
    assert rows[1][2] == LONG_TEXT

    # ゲスト種別：顧客公開の質問だけで、関連項目の列を含めない。
    rows = csv_rows(
        as_("guest").get(base + "/qa-items/export", params={"format": "csv"})
    )
    assert "関連項目" not in rows[0] and len(rows[0]) == 12
    assert [row[0] for row in rows[1:]] == ["QA-2"]
    guest_workbook = as_("guest").get(base + "/qa-items/export")
    assert xlsx_layout(guest_workbook) == ("frozen", 12, "A1:L2")
    assert (
        client.get(base + "/qa-items/export", params={"format": "pdf"}).status_code
        == 422
    )


def test_import_preview_then_commit_by_selected_method(qa, db):
    """確定前は登録せず、誤りの行を理由付きで示し、選んだ方法どおりに登録する。"""
    base, users, as_ = qa
    client = as_("admin")
    ok(client.post(base + "/qa-categories", json={"name": "帳票"}), 201)
    content = "\ufeff" + "\r\n".join(
        [
            "件名,質問内容,分類,回答者,回答希望日,公開範囲,ステータス",
            '締め日の扱い,"月末で良いか\n2行目",帳票,member@example.com,2026/1/5,,回答待ち',
            "'=1+1,,,,2026-02-30,顧客公開,",
            ",本文だけ,,,,,",
            "",
            "請求先,,存在しない分類,回答 太郎,,社内限定,",
            "顧客向けの質問,,,guest@example.com,,顧客公開,",
            "社内の質問,,,GUEST@example.com,,,",
            "公開範囲の誤り,,,,,全員,",
        ]
    )
    count = select(func.count()).select_from(QaItem)
    before = db.scalar(count)

    preview = ok(
        client.post(base + "/qa-items/import/preview", json={"content": content})
    )
    assert db.scalar(count) == before
    assert (preview["total"], preview["valid"], preview["invalid"]) == (7, 2, 5)
    errors = {row["line"]: row["errors"] for row in preview["rows"]}
    assert errors[2] == [] and errors[7] == []
    assert errors[3] == ["回答希望日はYYYY-MM-DDの形式で入力してください"]
    assert errors[4] == ["件名を入力してください"]
    assert errors[6] == [
        "分類「存在しない分類」が見つかりません",
        "回答者「回答 太郎」に同じ名前の人が複数います。"
        "メールアドレスで指定してください",
    ]
    assert errors[8] == ["社内限定の質問の回答者に、ゲストは指定できません"]
    assert errors[9] == ["公開範囲は「社内限定」か「顧客公開」で入力してください"]
    first = preview["rows"][0]
    assert first["question"] == "月末で良いか\n2行目"
    assert first["answerer"]["id"] == users["member"].id
    assert first["due_date"] == "2026-01-05" and first["category"] == "帳票"
    # 「'」で守られた数式は、取り込み時に外して件名として扱う。
    assert preview["rows"][1]["title"] == "=1+1"

    # 全件中止：誤りが1行でもあれば何も登録しない。
    aborted = client.post(
        base + "/qa-items/import/commit", json={"content": content, "on_error": "abort"}
    )
    assert aborted.status_code == 400
    assert db.scalar(count) == before

    # 誤りのない行だけ登録する。
    result = ok(
        client.post(
            base + "/qa-items/import/commit",
            json={"content": content, "on_error": "skip"},
        )
    )
    assert [(row["line"], row["qa_code"]) for row in result["created"]] == [
        (2, "QA-1"),
        (7, "QA-2"),
    ]
    assert [row["line"] for row in result["skipped"]] == [3, 4, 6, 8, 9]
    created = ok(client.get(f"{base}/qa-items/{result['created'][1]['id']}"))
    assert created["visibility"] == "customer"
    assert created["answerer"]["id"] == users["guest"].id
    assert created["asker"]["id"] == users["admin"].id
    assert db.scalar(
        select(AuditLog).where(AuditLog.event_type == "qa_item.imported")
    ).extra_metadata == {"created": 2, "skipped": 5}


def test_import_boundaries(qa):
    """出力した行（IDあり）の再取り込み、列の不足、権限、公開範囲の権限を拒否する。"""
    base, users, as_ = qa
    client = as_("admin")
    ok(client.post(base + "/qa-items", json={"title": "既存"}), 201)
    exported = client.get(base + "/qa-items/export", params={"format": "csv"})
    preview = ok(
        client.post(
            base + "/qa-items/import/preview",
            json={"content": exported.content.decode("utf-8-sig")},
        )
    )
    assert preview["rows"][0]["errors"] == [
        "IDのある行は登録済みの質問です。新規の質問だけ取り込めます"
    ]
    nothing = client.post(
        base + "/qa-items/import/commit",
        json={"content": exported.content.decode("utf-8-sig"), "on_error": "skip"},
    )
    assert nothing.status_code == 400

    for content, message in (
        ("質問内容\n本文", "1行目に「件名」の列が必要です"),
        ("件名\n\n", "取り込む行がありません"),
        ("件\0名\0\n質\0問\0", "CSVを読み取れませんでした"),
        ("件名\n" + "質問\n" * 1001, "一度に取り込めるのは1,000行までです"),
    ):
        response = client.post(
            base + "/qa-items/import/preview", json={"content": content}
        )
        assert response.status_code == 400 and message in response.text

    # 公開範囲の設定は管理者だけ。メンバーの顧客公開の行は誤りになる。
    member = ok(
        as_("member").post(
            base + "/qa-items/import/preview",
            json={"content": "件名,公開範囲\n質問,顧客公開\n質問2,"},
        )
    )
    assert member["rows"][0]["errors"] == ["公開範囲は管理者だけが設定できます"]
    assert member["rows"][1]["errors"] == []
    body = {"content": "件名\n質問"}
    assert (
        as_("viewer").post(base + "/qa-items/import/preview", json=body).status_code
        == 403
    )
    assert (
        as_("guest").post(base + "/qa-items/import/preview", json=body).status_code
        == 403
    )


@pytest.mark.parametrize(
    "value",
    ["=1", "\n=1", " \t=1", "\x0b=1", "＝1", "＋1", "－1", "＠SUM(1)", "\u3000=1"],
)
def test_formula_guard_is_reversible(value):
    """前の空白・改行や全角の記号で始まる数式にも「'」を付け、取り込み時に元へ戻す。"""
    assert _guard(value) == f"'{value}"
    assert _unguard(_guard(value)) == value


@pytest.mark.parametrize("value", ["通常の件名", "A=1", "'引用'", "", "  字下げ"])
def test_formula_guard_leaves_plain_text(value):
    """数式にならない文字列は変えない。"""
    assert _guard(value) == value and _unguard(value) == value
