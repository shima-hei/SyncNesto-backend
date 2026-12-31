"""メールの小文字化と、接続元ごとの失敗回数へ移すmigration。"""

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from alembic import command

PREVIOUS = "c4d8f1a6e932"


@pytest.fixture
def previous_schema(db, create_test_user):
    """移行前のschemaに戻し、失敗しても最新へ戻す。"""
    user_id = create_test_user(email="person@example.com").id
    db.commit()
    config = Config("alembic.ini")
    command.downgrade(config, PREVIOUS)
    yield config, user_id
    db.rollback()
    db.execute(text("DELETE FROM users WHERE email = 'PERSON@example.com'"))
    db.commit()
    command.upgrade(config, "head")


def test_upgrade_lowercases_emails_and_keeps_failed_counts(db, previous_schema):
    """保存済みのメールをそろえ、失敗回数はメール全体の合計として引き継ぐ。"""
    config, user_id = previous_schema
    db.execute(
        text("UPDATE users SET email = 'Person@Example.com' WHERE id = :id"),
        {"id": user_id},
    )
    db.execute(
        text(
            "INSERT INTO login_attempts (email, failed_count) "
            "VALUES ('person@example.com', 3)"
        )
    )
    db.commit()
    command.upgrade(config, "head")
    assert (
        db.scalar(text("SELECT email FROM users WHERE id = :id"), {"id": user_id})
        == "person@example.com"
    )
    assert db.execute(
        text("SELECT client_key, failed_count FROM login_attempts")
    ).all() == [("", 3)]
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO users (email, name, hashed_password, is_active, version) "
                "VALUES ('PERSON@example.com', 'x', 'x', true, 1)"
            )
        )
    db.rollback()


def test_upgrade_stops_when_only_case_differs(db, previous_schema):
    """大文字と小文字だけが違う利用者がいれば、まとめずに止める。"""
    config, user_id = previous_schema
    db.execute(
        text(
            "INSERT INTO users (email, name, hashed_password, is_active, version) "
            "VALUES ('PERSON@example.com', 'x', 'x', true, 1)"
        )
    )
    db.commit()
    with pytest.raises(RuntimeError, match="1組"):
        command.upgrade(config, "head")
    assert db.scalar(text("SELECT count(*) FROM users")) >= 2
    db.commit()
