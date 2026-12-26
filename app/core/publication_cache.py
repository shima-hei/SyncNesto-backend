"""公開準備APIの成功・エラー応答だけを保存禁止にする。"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.api_version import unversioned_api_path


class PublicationCacheMiddleware:
    """公開用の経路はno-storeを強制し、ほかの応答は未指定の場合だけ補う。"""

    def __init__(self, app: ASGIApp):
        """次のASGI appを保持する。"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        """認可失敗やvalidationも含め、対象応答へno-storeを付ける。"""
        parts = unversioned_api_path(scope.get("path", "")).split("/")
        target = scope["type"] == "http" and (
            (
                len(parts) >= 4
                and parts[1] == "projects"
                and parts[3]
                in {
                    "artifact-publications",
                    "guest-participations",
                    "guest-invitations",
                    "guest-profile",
                    "guest-fixed-approvals",
                    "guest-requirement-reviews",
                    "guest-requirement-approvals",
                    "requirement-verification-plans",
                    "requirement-verification-requests",
                    "requirement-verdicts",
                }
            )
            or (len(parts) >= 3 and parts[1:3] == ["shared", "publications"])
            or (len(parts) >= 3 and parts[1:3] == ["shared", "notifications"])
            or (len(parts) >= 2 and parts[1] == "notifications")
            or (
                len(parts) >= 3
                and parts[1] == "shared"
                and parts[2] in {"projects", "comments", "activity"}
            )
            or (
                len(parts) == 6
                and parts[1] == "projects"
                and parts[3] == "fixed-approvals"
                and parts[5] == "next-actions"
            )
            or (len(parts) >= 2 and parts[1] == "guest-invitations")
            or (len(parts) == 2 and parts[1] == "notification-preferences")
        )

        async def private_send(message: Message):
            if target and message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers["Referrer-Policy"] = "no-referrer"
            elif scope["type"] == "http" and message["type"] == "http.response.start":
                # 経路ごとの付け忘れで、本人だけの内容が中継などに残るのを防ぐ。
                MutableHeaders(scope=message).setdefault(
                    "Cache-Control", "private, no-store"
                )
            await send(message)

        await self.app(scope, receive, private_send)
