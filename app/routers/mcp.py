"""OAuthの直接経路と、既存Cookieで保護する接続同意・管理。"""

import re
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.core.mcp import SCOPES, McpOAuthError, oauth_issuer, require_mcp_enabled
from app.db.session import get_db, get_normal_db
from app.models.user import User
from app.schemas.mcp import (
    McpAvailabilityRead,
    McpConnectionRead,
    McpConsentCreate,
    McpConsentRead,
    McpRedirectRead,
)
from app.schemas.mcp_tools import McpOperation
from app.services.mcp_auth import McpAuthService
from app.services.mcp_operations import McpOperationsService

router = APIRouter(tags=["mcp"], dependencies=[Depends(require_mcp_enabled)])
browser_router = APIRouter(tags=["mcp"], dependencies=[Depends(require_mcp_enabled)])
service = McpAuthService()


def no_cookie(request: Request) -> None:
    """連携用直接経路でブラウザCookieを受け付けない。"""
    if request.cookies:
        raise McpOAuthError("invalid_request")


def api_credential(request: Request) -> str:
    """Cookieや通常ログインJWTでは業務連携APIを利用できない。"""
    no_cookie(request)
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not credential:
        raise McpOAuthError("invalid_token", 401)
    return credential


async def oauth_form(request: Request) -> dict[str, str]:
    """フォームの受信を待つ間、DBの処理と接続を持たない。"""
    params = await request.form(max_fields=10)
    if any(len(params.getlist(key)) != 1 for key in params):
        raise McpOAuthError("invalid_request")
    return {key: str(value) for key, value in params.items()}


@router.get("/integrations/mcp/catalog", include_in_schema=False)
def catalog(response: Response, credential: str = Depends(api_credential)):
    """ローカルMCPへ現在の権限に対応するツール契約を返す。"""
    response.headers["Cache-Control"] = "no-store"
    with service.api_session(credential) as (db, connection, user):
        return {"tools": McpOperationsService().catalog(db, connection, user)}


@router.post("/integrations/mcp/operations", include_in_schema=False)
def operate(
    data: McpOperation,
    response: Response,
    credential: str = Depends(api_credential),
):
    """業務操作とreceiptを一つのtransactionで実行する。"""
    response.headers["Cache-Control"] = "no-store"
    with service.api_session(credential) as (db, connection, user):
        return McpOperationsService().execute(db, connection, user, data)


@router.get("/.well-known/openai-apps-challenge", include_in_schema=False)
def plugin_domain_challenge() -> PlainTextResponse:
    """管理画面が発行した公開ドメイン検証値だけを正確に返す。"""
    value = settings.mcp_plugin_domain_challenge
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value):
        raise NotFoundError()
    return PlainTextResponse(value, headers={"Cache-Control": "no-store"})


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
def metadata() -> dict:
    """固定のissuer・public client・PKCEを広告する。"""
    issuer = settings.mcp_issuer_url.rstrip("/")
    return {
        "issuer": oauth_issuer(),
        "authorization_endpoint": issuer + "/oauth/authorize",
        "token_endpoint": issuer + "/oauth/token",
        "revocation_endpoint": issuer + "/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": SCOPES,
        "authorization_response_iss_parameter_supported": True,
    }


@router.get("/oauth/authorize", include_in_schema=False)
def authorize(request: Request, db: Session = Depends(get_normal_db)):
    """本人のログイン・同意はフロントエンドで行う。"""
    if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
        raise McpOAuthError("invalid_request")
    return RedirectResponse(
        service.start(db, dict(request.query_params)),
        status_code=302,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/oauth/token", include_in_schema=False, dependencies=[Depends(no_cookie)])
def token(
    response: Response,
    params: dict[str, str] = Depends(oauth_form),
    db: Session = Depends(get_normal_db),
):
    """コード/refreshだけをフォームで交換する。"""
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    return service.token(db, params)


@router.post(
    "/oauth/exchange", include_in_schema=False, dependencies=[Depends(no_cookie)]
)
def exchange(
    request: Request, response: Response, db: Session = Depends(get_normal_db)
):
    """MCPのTokenVerifierが専用の資格情報に交換する。"""
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not credential:
        raise McpOAuthError("invalid_token", 401)
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    return service.exchange(db, credential)


@router.post(
    "/oauth/revoke", include_in_schema=False, dependencies=[Depends(no_cookie)]
)
def revoke_token(
    params: dict[str, str] = Depends(oauth_form), db: Session = Depends(get_normal_db)
):
    """OAuth logoutで委任全体を失効する。存在は応答で漏らさない。"""
    service.revoke_token(db, params.get("client_id", ""), params.get("token", ""))
    return Response(status_code=200, headers={"Cache-Control": "no-store"})


@browser_router.get(
    "/integrations/mcp/authorization-requests/{request_id}",
    response_model=McpConsentRead,
)
def consent(
    request_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """本人の現在の権限で接続候補を返す。"""
    return service.consent(db, user, request_id)


@browser_router.post(
    "/integrations/mcp/authorization-requests/{request_id}/approve",
    response_model=McpRedirectRead,
)
def approve(
    request_id: UUID,
    data: McpConsentCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Cookie/CSRFで保護された同意だけを受け付ける。"""
    return McpRedirectRead(
        redirect_url=service.approve(db, user, request_id, data.project_ids)
    )


@browser_router.post(
    "/integrations/mcp/authorization-requests/{request_id}/deny",
    response_model=McpRedirectRead,
)
def deny(
    request_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """本人が拒否した要求を閉じる。"""
    return McpRedirectRead(redirect_url=service.deny(db, user, request_id))


@browser_router.get(
    "/integrations/mcp/availability", response_model=McpAvailabilityRead
)
def availability(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """連携開始前に本人の現在の利用資格だけを返す。"""
    return McpAvailabilityRead(can_connect=bool(service.available_projects(db, user)))


@browser_router.get(
    "/integrations/mcp/connections", response_model=list[McpConnectionRead]
)
def connections(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """秘密を含めず本人の接続だけを返す。"""
    service.validate_browser(db, user)
    return service.repository.list_connections(db, user.id)


@browser_router.delete("/integrations/mcp/connections/{connection_id}", status_code=204)
def revoke_connection(
    connection_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """アカウント画面から本人が接続を取り消す。"""
    service.revoke(db, user, connection_id)
