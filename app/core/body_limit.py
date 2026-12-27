"""BFFを通らないMCP連携の要求本文を、解析の前に制限する。"""

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# 正規の要求より十分に大きく、解析に負担がかからない大きさにする。
BODY_LIMITS = {
    "/oauth/token": 32_768,
    "/oauth/revoke": 32_768,
    "/oauth/exchange": 32_768,
    "/integrations/mcp/operations": 270_336,
}


class McpBodyLimitMiddleware:
    """宣言された長さに頼らず、実際に受信した量でも打ち切る。"""

    def __init__(self, app: ASGIApp):
        """次のASGI appを保持する。"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """上限内の本文だけを、受信済みとして後続へ渡す。"""
        limit = BODY_LIMITS.get(scope.get("path", ""))
        if scope["type"] != "http" or limit is None:
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length", "")
        too_large = declared.isdecimal() and int(declared[:20]) > limit
        chunks: list[bytes] = []
        size, more = 0, not too_large
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > limit:
                too_large = True
                break
            chunks.append(chunk)
            more = message.get("more_body", False)
        if too_large:
            response = JSONResponse(
                {"message": "Request body is too large", "code": "PAYLOAD_TOO_LARGE"},
                status_code=413,
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return
        body: bytes | None = b"".join(chunks)

        async def replay() -> Message:
            nonlocal body
            if body is None:
                return await receive()
            message: Message = {
                "type": "http.request",
                "body": body,
                "more_body": False,
            }
            body = None
            return message

        await self.app(scope, replay, send)
