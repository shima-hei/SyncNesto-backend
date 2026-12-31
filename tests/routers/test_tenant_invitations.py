"""組織への招待は、本人が承諾するまで所属を作らず、登録の有無も伝えない。"""

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.core.exceptions import EmailUnavailableError
from app.core.security import verify_password
from app.models.audit_log import AuditLog
from app.models.rbac import Role
from app.models.tenant import Tenant, TenantMember
from app.models.tenant_invitation import TenantInvitation
from app.models.user import User
from app.routers import tenant_invitations
from tests.helpers.auth import authorize_as

URL = "/tenants/current/invitations"
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Invited-password-2026!"


class Mail:
    """外部へ送らず、届いたメールを保持する。"""

    def __init__(self):
        self.messages = []
        self.fail = False

    def ensure_available(self):
        """送信設定は有効とみなす。"""

    def send(self, message):
        """失敗を指定されたときだけ送信エラーにする。"""
        if self.fail:
            raise EmailUnavailableError()
        self.messages.append(message)


@pytest.fixture
def mail(monkeypatch):
    fake = Mail()
    monkeypatch.setattr(tenant_invitations.service, "email", fake)
    monkeypatch.setattr(settings, "frontend_public_url", "http://localhost:3000")
    return fake


@pytest.fixture
def people(client, db, create_test_user):
    """招待する組織の所有者・管理者と、別組織だけに属する利用者。"""
    owner, admin, outsider = (
        create_test_user(email=f"{key}@example.com", name=key)
        for key in ("owner", "admin", "outsider")
    )
    tenant = db.query(Tenant).filter(Tenant.slug == "default").one()
    for user, role in ((owner, "tenant_owner"), (admin, "tenant_admin")):
        db.query(TenantMember).filter_by(user_id=user.id).update(
            {"role_id": db.query(Role.id).filter(Role.key == role).scalar()}
        )
    other = Tenant(name="別の組織", slug="other")
    db.add(other)
    db.flush()
    db.query(TenantMember).filter_by(user_id=outsider.id).update(
        {"tenant_id": other.id}
    )
    db.commit()
    authorize_as(client, admin)
    return {"owner": owner, "admin": admin, "outsider": outsider, "tenant": tenant}


def invite(client, email, **data):
    return client.post(URL, json={"email": email, "display_name": "招待する人", **data})


def link(message):
    match = re.search(
        r"/organization-invitations/([0-9a-f-]{36})#token=([\w-]+)", message.text
    )
    assert match is not None
    return match.group(1), match.group(2)


def membership(db, tenant, email):
    return (
        db.query(TenantMember)
        .join(User, User.id == TenantMember.user_id)
        .filter(TenantMember.tenant_id == tenant.id, User.email == email)
        .one_or_none()
    )


def test_response_does_not_reveal_whether_the_email_is_registered(
    client, db, people, mail
):
    """登録済みと未登録で、応答・一覧・メールの文面が変わらない。"""
    registered = invite(client, people["outsider"].email)
    unknown = invite(client, "unknown@example.com")

    assert registered.status_code == unknown.status_code == 201, registered.text
    varying = {"id", "email", "expires_at", "created_at"}
    assert [
        {key: value for key, value in response.json().items() if key not in varying}
        for response in (registered, unknown)
    ] == [
        {
            "display_name": "招待する人",
            "department": None,
            "position": None,
            "role_key": "tenant_member",
            "status": "pending",
            "email_delivery": "sent",
        }
    ] * 2
    first, second = (
        re.sub(r"/organization-invitations/\S+", "", message.text)
        for message in mail.messages
    )
    assert first == second
    assert client.get(URL).json()[1]["display_name"] == "招待する人"
    assert membership(db, people["tenant"], people["outsider"].email) is None
    assert db.query(User).filter_by(email="unknown@example.com").count() == 0


def test_registered_person_joins_only_after_accepting(client, db, people, mail):
    """承諾後に、招待で決めた権限と組織内の情報で所属する。"""
    row = invite(
        client, "OUTSIDER@example.com", role_key="tenant_admin", department="開発"
    ).json()
    invitation, token = link(mail.messages[0])
    assert row["id"] == invitation
    client.cookies.clear()
    inspected = client.post(
        f"/tenants/invitations/{invitation}/inspect",
        json={"token": token},
        headers=ORIGIN,
    )
    assert inspected.status_code == 200, inspected.text
    assert inspected.json()["next_step"] == "login"

    authorize_as(client, people["outsider"])
    mine = client.get("/tenants/invitations").json()
    assert [item["id"] for item in mine] == [invitation]
    assert mine[0]["invited_by_name"] == "admin"
    accepted = client.post(f"/tenants/invitations/{invitation}/accept")
    assert accepted.json() == {"tenant_id": people["tenant"].id}
    member = membership(db, people["tenant"], people["outsider"].email)
    assert member is not None
    assert (member.status, member.display_name, member.department) == (
        "active",
        "招待する人",
        "開発",
    )
    assert client.get("/tenants/invitations").json() == []
    assert client.post(f"/tenants/invitations/{invitation}/accept").status_code == 404
    events = {row.event_type for row in db.query(AuditLog)}
    assert {"tenant.invitation_created", "tenant.invitation_accepted"} <= events


def test_unregistered_person_creates_account_and_joins(client, db, people, mail):
    """メールを受け取った本人だけが、氏名とパスワードを決めて参加できる。"""
    invite(client, "newcomer@example.com")
    invitation, token = link(mail.messages[0])
    client.cookies.clear()
    path = f"/tenants/invitations/{invitation}"
    body = {"token": token, "name": "新しい人", "password": PASSWORD}
    assert client.post(f"{path}/register", json=body).status_code == 403
    wrong = client.post(
        f"{path}/register", json={**body, "token": "x" * 43}, headers=ORIGIN
    )
    assert wrong.status_code == 404
    short = client.post(
        f"{path}/register", json={**body, "password": "short"}, headers=ORIGIN
    )
    assert short.status_code == 422 and token not in short.text

    assert client.post(f"{path}/register", json=body, headers=ORIGIN).status_code == 204

    user = db.query(User).filter_by(email="newcomer@example.com").one()
    assert user.name == "新しい人" and verify_password(PASSWORD, user.hashed_password)
    member = membership(db, people["tenant"], user.email)
    assert member is not None and member.status == "active"
    again = client.post(f"{path}/register", json=body, headers=ORIGIN)
    assert again.status_code == 404


def test_registration_cannot_replace_an_existing_account(client, db, people, mail):
    """登録済みの宛先では、リンクだけでパスワードを変えられない。"""
    before = people["outsider"].hashed_password
    invite(client, people["outsider"].email)
    invitation, token = link(mail.messages[0])
    client.cookies.clear()
    response = client.post(
        f"/tenants/invitations/{invitation}/register",
        json={"token": token, "name": "乗っ取り", "password": PASSWORD},
        headers=ORIGIN,
    )
    assert response.status_code == 409
    db.refresh(people["outsider"])
    assert people["outsider"].hashed_password == before


def test_only_the_invited_person_can_answer(client, people, mail, create_test_user):
    """別の利用者には招待が見えず、承諾も辞退もできない。"""
    stranger = create_test_user(email="stranger@example.com")
    invite(client, people["outsider"].email)
    invitation, _ = link(mail.messages[0])
    authorize_as(client, stranger)
    assert client.get("/tenants/invitations").json() == []
    for action in ("accept", "decline"):
        response = client.post(f"/tenants/invitations/{invitation}/{action}")
        assert response.status_code == 404


@pytest.mark.parametrize("registered", [True, False])
def test_decline_looks_the_same_and_can_be_invited_again(
    client, people, mail, registered
):
    """登録の有無によらずメールから辞退でき、管理者は消してから招待し直せる。"""
    email = people["outsider"].email if registered else "unknown@example.com"
    invite(client, email)
    invitation, token = link(mail.messages[0])
    client.cookies.clear()
    declined = client.post(
        f"/tenants/invitations/{invitation}/decline-by-mail",
        json={"token": token},
        headers=ORIGIN,
    )
    assert declined.status_code == 204
    authorize_as(client, people["admin"])
    assert [row["status"] for row in client.get(URL).json()] == ["declined"]
    assert client.delete(f"{URL}/{invitation}").status_code == 204
    assert client.get(URL).json() == []
    assert invite(client, email).status_code == 201


def test_resend_replaces_link_and_cancel_stops_it(client, db, people, mail):
    """送り直すと期限が延びて以前のリンクが無効になり、取り消し後は使えない。"""
    mail.fail = True
    row = invite(client, "newcomer@example.com").json()
    assert row["email_delivery"] == "failed"
    assert invite(client, "newcomer@example.com").status_code == 409
    mail.fail = False
    db.query(TenantInvitation).update(
        {"expires_at": datetime.now(UTC) - timedelta(minutes=1)}
    )
    db.commit()
    assert client.get(URL).json()[0]["status"] == "expired"
    for _ in range(2):
        resent = client.post(f"{URL}/{row['id']}/resend")
        assert resent.status_code == 200, resent.text
    assert resent.json()["status"] == "pending"
    old, new = (link(message)[1] for message in mail.messages)

    def inspect(token):
        return client.post(
            f"/tenants/invitations/{row['id']}/inspect",
            json={"token": token},
            headers=ORIGIN,
        ).status_code

    client.cookies.clear()
    assert (inspect(old), inspect(new)) == (404, 200)
    authorize_as(client, people["admin"])
    assert client.delete(f"{URL}/{row['id']}").status_code == 204
    assert inspect(new) == 404


def test_authority_is_checked_when_inviting_and_when_accepting(
    client, db, people, mail
):
    """所有者の招待は所有者だけができ、権限を失った管理者の招待は無効になる。"""
    email = people["outsider"].email
    assert invite(client, email, role_key="tenant_owner").status_code == 403
    assert invite(client, people["owner"].email).status_code == 409
    invite(client, email)
    invitation, _ = link(mail.messages[0])
    db.query(TenantMember).filter_by(user_id=people["admin"].id).update(
        {"role_id": db.query(Role.id).filter(Role.key == "tenant_member").scalar()}
    )
    db.commit()
    assert client.get(URL).status_code == 403
    authorize_as(client, people["outsider"])
    assert client.post(f"/tenants/invitations/{invitation}/accept").status_code == 404
    assert membership(db, people["tenant"], email) is None


def test_invitation_mail_is_rate_limited(client, db, people, mail):
    """送信の上限を超えた要求では、招待を作らない。"""
    codes = [
        invite(client, f"limit-{index}@example.com").status_code for index in range(6)
    ]
    assert codes == [201] * 5 + [429]
    assert db.query(TenantInvitation).count() == len(mail.messages) == 5


def test_removed_member_returns_by_invitation(client, db, people, mail):
    """所属を削除した人も、承諾してから戻る。"""
    member = membership(db, people["tenant"], people["owner"].email)
    outsider = people["outsider"]
    db.add(
        TenantMember(
            tenant_id=people["tenant"].id,
            user_id=outsider.id,
            role_id=member.role_id,
            status="removed",
        )
    )
    db.commit()
    assert invite(client, outsider.email).status_code == 201
    invitation, _ = link(mail.messages[0])
    authorize_as(client, outsider)
    assert client.post(f"/tenants/invitations/{invitation}/accept").status_code == 200
    db.expire_all()
    restored = membership(db, people["tenant"], outsider.email)
    assert restored.status == "active" and restored.role_id != member.role_id
