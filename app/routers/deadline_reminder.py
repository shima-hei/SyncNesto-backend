"""期限のお知らせの日次実行。専用秘密とサーバー設定だけで認可する。"""

import hmac
import logging

from fastapi import APIRouter, Request, Response

from app.core.config import settings
from app.core.exceptions import ForbiddenError, NotFoundError
from app.schemas.deadline_reminder import DeadlineReminderResult
from app.services.deadline_reminder import DeadlineReminderService

router = APIRouter(tags=["internal"])
logger = logging.getLogger(__name__)


@router.get(
    "/internal/deadline-reminders/deliver",
    response_model=DeadlineReminderResult,
    include_in_schema=False,
)
def deliver_deadline_reminders(
    request: Request, response: Response
) -> DeadlineReminderResult:
    """Vercel CronのGETだけを受け付け、利用者のCookieを権限に使わない。"""
    if not settings.deadline_reminder_enabled:
        raise NotFoundError()
    expected = f"Bearer {settings.demo_cron_secret}"
    if len(settings.demo_cron_secret) < 32 or not hmac.compare_digest(
        request.headers.get("authorization", "").encode(), expected.encode()
    ):
        raise ForbiddenError()
    response.headers["Cache-Control"] = "private, no-store"
    try:
        result = DeadlineReminderService().run()
    except Exception:
        logger.error("Deadline reminders failed; the next daily run retries")
        result = DeadlineReminderResult(failed_count=1)
    if result.failed_count:
        response.status_code = 503
    return result
