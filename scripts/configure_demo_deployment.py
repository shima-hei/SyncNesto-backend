"""Vercelの取得済みDEMO_MODEに対応する公開設定だけを生成する。"""

import json
from pathlib import Path

from dotenv import dotenv_values


def deployment_config(
    config: dict,
    app_env: str,
    cleanup_mode: str = "disabled",
    *,
    demo_mode: bool = False,
    demo_cleanup_configured: bool = False,
    reminder_enabled: bool = False,
) -> dict:
    """環境ごとに明示した回収だけを日次登録し、秘密を含めない。"""
    if app_env != "production":
        raise ValueError("Vercel deployment requires APP_ENV=production")
    result = dict(config)
    if cleanup_mode not in {"disabled", "dry_run", "execute"}:
        raise ValueError("Unknown DELETED_DATA_CLEANUP_MODE")
    # 前の環境向けCronを持ち込まない。
    result.pop("crons", None)
    crons = [{"path": "/internal/approval-mail/deliver", "schedule": "0 20 * * *"}]
    if demo_mode or demo_cleanup_configured:
        crons.append({"path": "/internal/demo/cleanup", "schedule": "0 18 * * *"})
    if cleanup_mode != "disabled":
        crons.append({"path": "/internal/trash/cleanup", "schedule": "0 19 * * *"})
    if reminder_enabled:
        # 日本時間の朝8時台。業務日付はAPI側が日本時間で決める。
        crons.append(
            {"path": "/internal/deadline-reminders/deliver", "schedule": "0 23 * * *"}
        )
    if crons:
        result["crons"] = crons
    return result


def main() -> None:
    """取得済み秘密を出力・設定JSONへコピーしない。"""
    root = Path(__file__).resolve().parents[1]
    pulled = dotenv_values(root / ".vercel/.env.production.local")
    config = deployment_config(
        json.loads((root / "vercel.json").read_text()),
        pulled.get("APP_ENV") or "",
        pulled.get("DELETED_DATA_CLEANUP_MODE") or "disabled",
        demo_mode=(pulled.get("DEMO_MODE") or "").lower() in {"1", "true", "yes", "on"},
        demo_cleanup_configured=(pulled.get("DEMO_DATA_ISOLATED") or "").lower()
        in {"1", "true", "yes", "on"}
        and bool(pulled.get("DEMO_DATABASE_URL")),
        reminder_enabled=(pulled.get("DEADLINE_REMINDER_ENABLED") or "").lower()
        in {"1", "true", "yes", "on"},
    )
    (root / ".vercel/deploy-config.json").write_text(
        json.dumps(config, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
