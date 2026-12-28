"""作業管理のMCP操作と要件設計リンクの権限。"""

from app.schemas import mcp_work as w
from app.schemas.mcp_tools import TaskGetInput
from app.services.mcp_catalog import McpTool

WORK_TOOLS = {
    "list_todos": McpTool(
        w.TodoListInput,
        ("todo:read",),
        "社内ToDoを件名・完了状態・担当で絞り、件数と版をページ取得する。",
    ),
    "get_todo": McpTool(
        w.TodoGet, ("todo:read",), "同じ案件の未削除ToDoの詳細と版を取得する。"
    ),
    "create_todo": McpTool(
        w.TodoCreate,
        (
            "todo:read",
            "todo:create",
        ),
        "利用者が確認した社内ToDoを1件登録する。担当省略時は自分。",
        write=True,
        additive_only=True,
    ),
    "update_todo": McpTool(
        w.TodoUpdate,
        (
            "todo:read",
            "todo:update",
        ),
        "利用者が確認したToDoの変更項目だけを現在版で更新する。",
        write=True,
    ),
    "set_todo_completion": McpTool(
        w.TodoComplete,
        (
            "todo:read",
            "todo:update",
        ),
        "指定版のToDoを完了または未完了に変更する。",
        write=True,
    ),
    "delete_todo": McpTool(
        w.TodoDelete,
        (
            "todo:read",
            "todo:update",
        ),
        "ID・件名と削除の明示確認後、指定版のToDoを1件ごみ箱へ移す。完全削除はしない。",
        write=True,
    ),
    "promote_todo_to_task": McpTool(
        w.TodoPromote,
        (
            "todo:read",
            "todo:update",
            "task:create",
            "task:read",
        ),
        "利用者の確認後にタスクを作成し、指定版のToDoに関連付けて完了する。",
        write=True,
    ),
    "list_qa_items": McpTool(
        w.QaListInput,
        ("qa:read",),
        "閲覧できるQ&Aを検索し、コード・状態・公開範囲・版をページ取得する。",
    ),
    "get_qa_item": McpTool(
        w.QaGet, ("qa:read",), "閲覧できるQ&Aの質問・回答・公開範囲と現在版を取得する。"
    ),
    "create_qa_item": McpTool(
        w.QaCreate,
        (
            "qa:read",
            "qa:create",
        ),
        "確認した質問を1件登録する。既定は社内限定。顧客公開は明示確認が必要。",
        write=True,
    ),
    "update_qa_item": McpTool(
        w.QaUpdate,
        (
            "qa:read",
            "qa:update",
        ),
        "質問・回答・公開範囲の変更項目だけを指定版で更新する。初回回答はanswer_qa_itemを使う。",
        write=True,
    ),
    "delete_qa_item": McpTool(
        w.QaDelete,
        (
            "qa:read",
            "qa:manage",
        ),
        "管理権限と削除の明示確認後、指定版のQ&Aを1件ごみ箱へ移す。完全削除はしない。",
        write=True,
    ),
    "answer_qa_item": McpTool(
        w.QaAnswer,
        (
            "qa:read",
            "qa:update",
        ),
        "指定版の質問に確認した回答を登録し、確認待ちにする。",
        write=True,
    ),
    "accept_qa_answer": McpTool(
        w.QaAccept,
        (
            "qa:read",
            "qa:update",
        ),
        "利用者が了承した指定版の回答を解決済みにする。代理解決時は理由が必要。",
        write=True,
    ),
    "return_qa_answer": McpTool(
        w.QaReturn,
        (
            "qa:read",
            "qa:update",
        ),
        "確認したコメントを質問の公開範囲に投稿し、指定版の回答を差し戻す。",
        write=True,
    ),
    "withdraw_qa_item": McpTool(
        w.QaWithdraw,
        (
            "qa:read",
            "qa:update",
        ),
        "確認した理由で指定版の質問を取り下げる。",
        write=True,
    ),
    "reopen_qa_item": McpTool(
        w.QaReopen,
        (
            "qa:read",
            "qa:update",
        ),
        "確認した指定版の質問を回答待ちに戻す。",
        write=True,
    ),
    "list_qa_comments": McpTool(
        w.QaPage,
        ("qa:read",),
        "対象Q&Aの閲覧可能なコメントを公開範囲とともにページ取得する。",
    ),
    "create_qa_comment": McpTool(
        w.QaComment,
        (
            "qa:read",
            "qa:comment",
        ),
        "確認した本文と公開先で指定版のQ&Aにコメントまたは返信を投稿する。",
        write=True,
    ),
    "list_qa_links": McpTool(
        w.QaPage, ("qa:read",), "対象Q&Aから閲覧できる関連先と関連IDをページ取得する。"
    ),
    "add_qa_link": McpTool(
        w.QaAddLink,
        (
            "qa:read",
            "qa:update",
        ),
        "指定版のQ&Aと同じ案件の閲覧可能な対象に関連を1件追加する。",
        write=True,
        additive_only=True,
    ),
    "remove_qa_link": McpTool(
        w.QaRemoveLink,
        (
            "qa:read",
            "qa:update",
        ),
        "確認した関連IDを指定してQ&Aとの関連だけを解除する。",
        write=True,
    ),
    "get_task_phase": McpTool(
        TaskGetInput,
        ("task:read",),
        "タスクの工程区分（phase・shared・unclassified）、工程ID・名前・アーカイブ状態を読む。",
    ),
}

REQUIREMENT_DESIGN_TOOLS = {
    "link_requirement_to_design": McpTool(
        w.DesignRequirement,
        (
            "document:read",
            "document:update",
            "requirement:read",
        ),
        "確認済みの要件を同じ案件の画面・API・DB設計に紐付ける。指定版を照合し、関連IDを返す。",
        write=True,
        additive_only=True,
    ),
    "unlink_requirement_from_design": McpTool(
        w.UnlinkRequirement,
        (
            "document:read",
            "document:update",
            "requirement:read",
        ),
        "設計版・要件ID・関連IDを照合し、確認した要件との関連のみ解除する。",
        write=True,
    ),
}
