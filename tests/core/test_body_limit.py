"""BFFを通らない経路の本文制限と、応答の保存禁止を確認する。"""

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.middleware import register_middleware

pytestmark = pytest.mark.no_db


@pytest.fixture
def direct():
    app = FastAPI()

    @app.post("/oauth/token")
    @app.post("/integrations/mcp/operations")
    @app.post("/other")
    async def read(request: Request):
        return {"size": len(await request.body())}

    register_middleware(app)
    return TestClient(app)


@pytest.mark.parametrize(
    "path,limit",
    [("/oauth/token", 32_768), ("/integrations/mcp/operations", 270_336)],
)
def test_direct_body_is_limited_by_declared_and_received_size(direct, path, limit):
    """長さを宣言しない分割送信でも、上限を超えた時点で拒否する。"""
    accepted = direct.post(path, content=b"x" * limit)
    assert accepted.json() == {"size": limit}
    assert direct.post(path, content=b"x" * (limit + 1)).status_code == 413
    chunks = (b"x" * 1024 for _ in range(limit // 1024 + 1))
    assert direct.post(path, content=chunks).status_code == 413
    assert direct.post("/other", content=b"x" * (limit + 1)).status_code == 200


def test_responses_are_not_stored_unless_route_decides(direct):
    """個別の指定がない応答には、エラーも含めて保存禁止を付ける。"""

    @direct.app.get("/public")
    def public(request: Request):
        from fastapi.responses import PlainTextResponse

        return PlainTextResponse("ok", headers={"Cache-Control": "max-age=60"})

    assert direct.get("/public").headers["cache-control"] == "max-age=60"
    for path in ("/missing", "/other"):
        response = direct.get(path)
        assert response.headers["cache-control"] == "private, no-store"
