"""運用者専用の期限のお知らせの結果。件名や宛先を含めない。"""

from typing import Literal

from pydantic import BaseModel


class DeadlineReminderResult(BaseModel):
    """確認した件数。すでに知らせた分も含む。"""

    status: Literal["completed", "busy"] = "completed"
    checked_count: int = 0
    failed_count: int = 0
    has_more: bool = False
