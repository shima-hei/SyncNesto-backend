"""Q&A・ToDo migrationの往復と、seedと同じ権限付与。"""

from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command
from scripts.seed_rbac import ROLE_PERMISSIONS

PREFIXES = ("qa:", "todo:")
TABLES = {
    "qa_categories",
    "qa_items",
    "qa_item_links",
    "qa_comments",
    "qa_change_logs",
    "todos",
    "todo_links",
}


def grants(db) -> dict[str, set[str]]:
    rows = db.execute(
        text("""
            SELECT r.key, p.code FROM role_permissions rp
            JOIN roles r ON r.id = rp.role_id
            JOIN permissions p ON p.id = rp.permission_id
            WHERE r.scope = 'project' AND (p.code LIKE 'qa:%' OR p.code LIKE 'todo:%')
        """)
    ).all()
    result: dict[str, set[str]] = {}
    for role, code in rows:
        result.setdefault(role, set()).add(code)
    return result


def test_downgrade_and_upgrade_round_trip_matches_seed(db, create_test_project):
    """downgradeで追加分だけを消し、upgradeでseedと同じ付与に戻す。"""
    create_test_project()
    db.commit()
    expected = {
        role: {code for code in codes if code.startswith(PREFIXES)}
        for role, codes in ROLE_PERMISSIONS.items()
        if any(code.startswith(PREFIXES) for code in codes)
    }
    assert grants(db) == expected
    # rolesを読んだままにすると、rolesを参照する表の削除と待ち合う。
    db.commit()
    config = Config("alembic.ini")
    command.downgrade(config, "b6aa01a2cdfe")
    db.expire_all()
    names = set(inspect(db.get_bind()).get_table_names())
    assert not names & TABLES
    columns = {
        c["name"] for c in inspect(db.get_bind()).get_columns("comment_mentions")
    }
    assert "qa_comment_id" not in columns
    assert grants(db) == {}
    assert db.execute(text("SELECT count(*) FROM projects")).scalar_one() == 1
    db.commit()
    command.upgrade(config, "head")
    assert TABLES <= set(inspect(db.get_bind()).get_table_names())
    assert grants(db) == expected
    assert "qa:manage" not in expected["member"]
    assert expected["viewer"] == {"qa:read", "todo:read"}
