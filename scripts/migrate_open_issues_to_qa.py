"""未決事項をQ&Aへ移す（未決事項統合の段階2、OI-002）。

標準は試行（dry-run）で、DBは変わらない。``--execute`` を付けたときだけ反映する。
本番の本移行は、``report`` の結果（承認前解決ありのクローズ件数と対象文書）を
利用者へ報告し、了承を得てから行う（Q-04）。

    uv run python scripts/migrate_open_issues_to_qa.py report --tenant-id 1
    uv run python scripts/migrate_open_issues_to_qa.py migrate --tenant-id 1
    uv run python scripts/migrate_open_issues_to_qa.py migrate --tenant-id 1 --execute
    uv run python scripts/migrate_open_issues_to_qa.py rollback --tenant-id 1 --execute
"""

import argparse
import json
import logging
import sys
from pathlib import Path

from sqlalchemy import select

from app.core.exceptions import BadRequestError
from app.db.session import session_local
from app.models.tenant import TenantMember
from app.models.user import User
from app.services.open_issue_migration import MigrationScope, OpenIssueMigration

logger = logging.getLogger(__name__)


def _actor(db, tenant_id: int, email: str | None) -> int | None:
    """操作者は対象組織の有効なメンバーに限る。指定がなければ記録しない。"""
    if email is None:
        return None
    user_id = db.scalar(
        select(User.id)
        .join(TenantMember, TenantMember.user_id == User.id)
        .where(
            User.email == email,
            User.deleted_at.is_(None),
            TenantMember.tenant_id == tenant_id,
            TenantMember.status == "active",
        )
    )
    if user_id is None:
        raise SystemExit("--actor-email is not an active member of the tenant")
    return user_id


def run(args: argparse.Namespace) -> dict:
    """1組織ずつ実行する。組織境界はセッションの検証で強制する。"""
    if args.tenant_id < 1:
        raise SystemExit("--tenant-id must be positive")
    scope = MigrationScope(
        tenant_id=args.tenant_id,
        project_id=args.project_id,
        document_id=args.document_id,
        include_deleted=args.include_deleted,
    )
    service = OpenIssueMigration()
    with session_local() as db:
        db.info["tenant_id"] = args.tenant_id
        actor_id = _actor(db, args.tenant_id, args.actor_email)
        if args.command == "report":
            return service.report(db, scope)
        if args.command == "migrate":
            return service.migrate(
                db, scope, actor_id=actor_id, dry_run=not args.execute
            ).as_dict()
        return service.rollback(
            db,
            scope,
            actor_id=actor_id,
            force=args.force,
            dry_run=not args.execute,
        ).as_dict()


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate open issues to Q&A")
    parser.add_argument("command", choices=("report", "migrate", "rollback"))
    parser.add_argument("--tenant-id", required=True, type=int)
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--document-id", type=int)
    parser.add_argument("--actor-email")
    parser.add_argument(
        "--execute", action="store_true", help="反映する。省略時は試行して戻す"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="rollbackで、移行後にQ&Aへ増えたコメントなどを捨てて戻す",
    )
    parser.add_argument(
        "--include-deleted",
        action="store_true",
        help="削除済み・ごみ箱の文書の未決事項も削除済みのQ&Aとして移す（旧テーブル廃止の前提）",
    )
    parser.add_argument("--output", type=Path, help="照合表のJSONを保存する")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        result = run(args)
    except BadRequestError as exc:
        # 中止理由だけを出す。DBは変わっていない。
        raise SystemExit(exc.message) from None
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.output is not None:
        args.output.write_text(text + "\n", encoding="utf-8")
        summary = result.get("summary", {"count": result.get("count")})
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, default=str) + "\n")
    else:
        sys.stdout.write(text + "\n")


if __name__ == "__main__":
    main()
