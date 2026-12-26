"""公開APIに対するinstance共通のリクエスト制限。"""

import hashlib
import hmac
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Literal

from app.core.config import settings
from app.core.exceptions import AccountActionRateLimitedError
from app.db.session import independent_session
from app.repositories.request_limit import RequestLimitRepository

RequestGroup = Literal["direct", "anonymous", "member"]


def client_network(client_ip: str) -> str:
    """1契約に広く割り当てられるIPv6は、/64を1つの利用元として数える。

    IP以外の識別子はそのまま返す。
    """
    try:
        address = ip_address(client_ip)
    except ValueError:
        return client_ip
    if not isinstance(address, IPv6Address):
        return client_ip
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ip_network((address.packed[:8] + bytes(8), 64)))


def consume_request_budget(
    client_ip: str,
    login: bool,
    demo: bool = False,
    group: RequestGroup = "anonymous",
) -> int:
    """IPを保存せず、用途別上限を短い独立トランザクションで確認する。

    全体上限は、BFFを通らない公開経路・未ログイン・ログイン処理・ログイン済みで
    分ける。誰でも送れる要求の急増で、ログイン済みの利用者を止めないため。
    """
    scope = "login" if login else "api"
    digest = hmac.new(
        (settings.demo_secret_key if demo else settings.secret_key).encode(),
        client_network(client_ip).encode(),
        hashlib.sha256,
    ).hexdigest()
    with independent_session("limit", demo=demo) as db:
        return RequestLimitRepository(db).consume(
            f"{scope}:{digest}",
            10 if login else 240,
            group="login" if login and group != "direct" else group,
        )


def consume_daily_budget(
    scope: str, identifier: str, limit: int, *, amount: int = 1
) -> None:
    """識別子を保存せず、1日あたりの合計を制限する。"""
    digest = hmac.new(
        settings.secret_key.encode(),
        client_network(identifier).encode(),
        hashlib.sha256,
    ).hexdigest()
    with independent_session("limit") as db:
        if RequestLimitRepository(db).consume(
            f"{scope}:{digest}", limit, daily=True, amount=amount
        ):
            raise AccountActionRateLimitedError()


def consume_email_request_budget(identifier: str, client_ip: str) -> None:
    """送信申請をIPごと5回/分、同じIPから同じ宛先へ2回/分、宛先全体で5回/分に制限する。

    配信サービスの1日の枠を1つの利用元が使い切らないよう、IPごと200回/日、
    同じIPから同じ宛先へ10回/日でも制限する。宛先全体の日次上限は、第三者が
    本人の再設定を1日止められるため設けない。

    登録有無の検索より前に同じ処理を行い、識別子とIPはHMACだけ保存する。
    IP側で拒否した要求は宛先全体の枠を消費しない。第三者が1つのIPから申請を
    繰り返しても、本人の申請が止まらないようにする。
    """
    recipient = identifier.lower()
    for scope, value, limit in (
        ("email-ip", client_ip, 5),
        ("email-pair", f"{recipient}\n{client_ip}", 2),
        ("email-recipient", recipient, 5),
    ):
        digest = hmac.new(
            settings.secret_key.encode(),
            client_network(value).encode(),
            hashlib.sha256,
        ).hexdigest()
        with independent_session("limit") as db:
            if RequestLimitRepository(db).consume(f"{scope}:{digest}", limit):
                raise AccountActionRateLimitedError()
    consume_daily_budget("email-ip-day", client_ip, 200)
    consume_daily_budget("email-pair-day", f"{recipient}\n{client_ip}", 10)


def consume_mfa_budget(identifier: str, client_ip: str) -> None:
    """限定Cookieを作り直しても本人・IPの試行上限を共有する。"""
    for scope, value, limit in (
        ("mfa-user", identifier, 10),
        ("mfa-ip", client_ip, 30),
    ):
        digest = hmac.new(
            settings.secret_key.encode(),
            client_network(value).encode(),
            hashlib.sha256,
        ).hexdigest()
        with independent_session("limit") as db:
            if RequestLimitRepository(db).consume(f"{scope}:{digest}", limit):
                raise AccountActionRateLimitedError()
