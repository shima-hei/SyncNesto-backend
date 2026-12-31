"""DBエンジンとセッション生成処理を定義するモジュール。"""

import os
import ssl
from collections.abc import AsyncGenerator, Generator
from functools import lru_cache
from typing import Literal

import certifi
import jwt
from fastapi import Depends, Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.error_messages import AUTHENTICATION_CONTEXT_CHANGED
from app.core.security import DEMO_AUDIENCE, decode_access_token
from app.db import (
    demo_scope,  # noqa: F401
    tenant_scope,  # noqa: F401
)

connect_args = {}
if settings.is_public_environment:
    settings.validate_production()
    ca_file = (
        os.getenv("PGSSLROOTCERT")
        or ssl.get_default_verify_paths().cafile
        or certifi.where()
    )
    if not ca_file:
        raise RuntimeError("Production requires a trusted PostgreSQL CA bundle")
    connect_args["sslrootcert"] = ca_file

# 要求は接続を持ったまま次の処理スレッドを待つ。全スレッドが接続待ちで埋まると
# 互いに進めなくなるため、同時に処理する要求の数を接続の上限と同じにする。
POOL_SIZE, POOL_OVERFLOW = 5, 10
REQUEST_CONCURRENCY = POOL_SIZE + POOL_OVERFLOW

# 例外の文面に、SQLへ渡した本文やトークンのハッシュを含めない。
# 値の確認が必要なローカル調査だけ、SQL_ECHO=trueで表示する（公開環境では使えない）。
HIDE_PARAMETERS = not settings.sql_echo

# 使わない間にDBや中継側が閉じた接続を渡すと、その要求が失敗する。
# 渡す直前に疎通を確認し、切れていれば新しい接続へ替える。
CHECK_BEFORE_USE = True

engine = create_engine(
    settings.database_url,
    echo=settings.sql_echo,
    hide_parameters=HIDE_PARAMETERS,
    pool_pre_ping=CHECK_BEFORE_USE,
    connect_args=connect_args,
    pool_size=POOL_SIZE,
    max_overflow=POOL_OVERFLOW,
)
session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@lru_cache(maxsize=16)
def independent_engine(
    primary: Engine,
    purpose: Literal["transaction", "limit", "mcp", "mail"] = "transaction",
) -> Engine:
    """要求の接続とは別に使う、用途ごとの少数の接続枠を返す。

    要求と同じ枠から2本目を取ると、全員が1本目を持って2本目を待つ状態になり得る。
    この枠の接続は1回のスレッド処理の中で返し、持ったまま同じ枠からもう1本取らないこと。
    """
    return create_engine(
        primary.url,
        echo=settings.sql_echo,
        hide_parameters=HIDE_PARAMETERS,
        pool_pre_ping=CHECK_BEFORE_USE,
        connect_args=connect_args,
        pool_size=1,
        max_overflow=3,
        pool_timeout=10,
    )


def independent_session(
    purpose: Literal["limit", "mcp"], *, demo: bool = False
) -> Session:
    """要求のSessionとは別に短く確定する処理のSessionを作る。"""
    db = demo_session_local() if demo else session_local()
    db.bind = independent_engine(db.get_bind().engine, purpose)
    return db


async def _request_slot() -> AsyncGenerator[None]:
    """DBを使う要求の開始から接続の返却までを1件と数える。"""
    yield


# 上限はDependsの実体ごとに数えるため、全Sessionの依存で同じ実体を使う。
REQUEST_SLOT = Depends(_request_slot, max_concurrency=REQUEST_CONCURRENCY)


@lru_cache(maxsize=1)
def _demo_factory(database_url: str) -> sessionmaker[Session]:
    """専用接続を遅延生成し、通常engineを変更しない。"""
    demo_engine = create_engine(
        database_url,
        echo=settings.sql_echo,
        hide_parameters=HIDE_PARAMETERS,
        pool_pre_ping=CHECK_BEFORE_USE,
        connect_args=connect_args,
    )
    return sessionmaker(
        autocommit=False, autoflush=False, bind=demo_engine, info={"data_realm": "demo"}
    )


def demo_session_local() -> Session:
    """受付停止中も回収に使える専用DBセッションを作る。"""
    settings.validate_demo_database()
    return _demo_factory(settings.demo_database_url)()


def verified_request_realm(request: Request) -> str | None:
    """署名とaudienceを検証したCookieだけで接続を選ぶ。"""
    token = request.cookies.get(settings.auth_cookie_name)
    if not token and settings.allow_authorization_header:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            token = value
    if not token:
        return None
    try:
        payload = decode_access_token(token, verify_exp=False)
        return "demo" if payload.get("aud") == DEMO_AUDIENCE else "normal"
    except jwt.PyJWTError:
        # 認証・logout側で不正tokenを処理する。未検証の内容をDB選択に使わない。
        return None


def get_normal_db(_slot: None = REQUEST_SLOT) -> Generator[Session]:
    """通常ログイン・本人確認リンクは常に既存DBで扱う。"""
    with session_local() as db:
        yield db


def get_demo_db(_slot: None = REQUEST_SLOT) -> Generator[Session]:
    """匿名デモの発行先を専用DBへ固定する。"""
    from app.core.exceptions import NotFoundError

    if not settings.demo_mode:
        raise NotFoundError()
    with demo_session_local() as db:
        yield db


def get_db(request: Request, _slot: None = REQUEST_SLOT) -> Generator[Session]:
    """リクエストごとのDBセッションを提供する。

    Yields:
        DBセッション。
    """
    realm = verified_request_realm(request)
    expected = request.headers.get("X-Syncnesto-Data-Realm")
    if expected is not None and realm is not None and expected != realm:
        from app.core.exceptions import ForbiddenError

        # 別タブでCookieが通常/デモに変わった後の旧画面の操作を拒否する。
        raise ForbiddenError(AUTHENTICATION_CONTEXT_CHANGED)
    db = demo_session_local() if realm == "demo" else session_local()
    try:
        yield db
    finally:
        db.close()
