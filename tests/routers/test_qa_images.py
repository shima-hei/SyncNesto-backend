"""Q&Aの質問・回答・コメントの画像と、ゲストに見せる範囲（AC-05・AC-11）。"""

from io import BytesIO

import pytest
from PIL import Image

from app.core.config import settings
from app.models.user import UserType
from app.routers import body_images, comment_images
from app.services.body_image import BodyImageService
from app.services.comment_image import CommentImageService
from app.services.storage import StorageService
from tests.fakes.storage import MemoryS3Client
from tests.helpers.auth import authorize_as
from tests.routers.test_guest_qa import guest_qa as guest_qa  # noqa: F401
from tests.routers.test_guest_qa import ok, shared


@pytest.fixture
def png(monkeypatch):
    """本文・コメント・招待ゲストの配信で同じ保存先を使う。"""
    storage = StorageService(MemoryS3Client())
    monkeypatch.setattr(body_images, "service", BodyImageService(storage))
    monkeypatch.setattr(comment_images, "service", CommentImageService(storage))
    monkeypatch.setattr("app.services.guest_qa.StorageService", lambda: storage)
    monkeypatch.setattr(settings, "file_upload_mode", "server")
    stream = BytesIO()
    Image.new("RGB", (12, 8), "blue").save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture
def scene(
    guest_qa,  # noqa: F811
    db,
    create_test_user,
    assign_project_role,
    png,
):
    """招待ゲストに加え、案件メンバーのゲスト種別も用意する。"""
    project, users, parts, as_ = guest_qa
    user = create_test_user(email="guest-member@example.com", name="ゲスト種別")
    assign_project_role(user=user, project=project, role_key="member")
    user.user_type = UserType.GUEST
    users["guest_member"] = user
    db.commit()
    base = f"/projects/{project.id}"

    def upload(client, area, code=201):
        return ok(
            client.post(
                f"{base}/{area}/qa/upload", files={"file": ("a.png", png, "image/png")}
            ),
            code,
        )

    return base, users, parts, as_, upload


def marker(image, alt="画面"):
    return f"![{alt}](/api/body-images/{image['id']})"


def test_body_images_follow_question_visibility(scene, png):
    """質問・回答の画像は、顧客公開で今も載っているものだけをゲストに見せる。"""
    base, users, parts, as_, upload = scene
    client = as_("admin")
    asked, answered, unused = (upload(client, "body-images") for _ in range(3))
    item = ok(
        client.post(
            f"{base}/qa-items",
            json={
                "title": "画像の質問",
                "question": marker(asked),
                "answerer_id": users["member"].id,
            },
        ),
        201,
    )
    path = f"/body-images/{asked['id']}"
    assert as_("viewer").get(path).content == png
    # 社内限定の間は、ゲスト種別にも招待ゲストにも存在を知らせない。
    guest_path = shared(parts["guest"], f"/{item['id']}/images/{asked['id']}")
    assert as_("guest_member").get(path).status_code == 404
    assert as_("guest").get(guest_path).status_code == 404

    client = as_("admin")
    item = ok(
        client.patch(
            f"{base}/qa-items/{item['id']}",
            json={"version": item["version"], "visibility": "customer"},
        )
    )
    item = ok(
        client.post(
            f"{base}/qa-items/{item['id']}/answer",
            json={"version": item["version"], "answer": marker(answered)},
        )
    )
    assert as_("guest_member").get(path).content == png
    client = as_("guest")
    for image in (asked, answered):
        response = client.get(
            shared(parts["guest"], f"/{item['id']}/images/{image['id']}")
        )
        assert response.status_code == 200 and response.content == png
        assert response.headers["cache-control"] == "private, no-store"
    # 質問に載っていない画像と、参加していない案件の人には返さない。
    assert (
        client.get(
            shared(parts["guest"], f"/{item['id']}/images/{unused['id']}")
        ).status_code
        == 404
    )
    assert as_("outsider").get(guest_path).status_code == 404

    # 本文から外した画像は、ゲストに見せない。
    client = as_("admin")
    ok(
        client.patch(
            f"{base}/qa-items/{item['id']}",
            json={"version": item["version"], "question": "文章だけ"},
        )
    )
    assert as_("guest_member").get(path).status_code == 404
    assert as_("guest").get(guest_path).status_code == 404


def test_guests_cannot_add_images(scene):
    """ゲストは添付できず、画像のIDを書いて見えない画像を引き出すこともできない。"""
    base, users, parts, as_, upload = scene
    hidden = upload(as_("admin"), "body-images")
    ok(
        as_("admin").post(
            f"{base}/qa-items", json={"title": "社内", "question": marker(hidden)}
        ),
        201,
    )
    client = as_("guest_member")
    upload(client, "body-images", 403)
    upload(client, "comment-images", 403)
    data = {"title": "推測", "question": marker(hidden)}
    assert client.post(f"{base}/qa-items", json=data).status_code == 403
    assert client.get(f"/body-images/{hidden['id']}").status_code == 404
    assert as_("guest").post(shared(parts["guest"]), json=data).status_code == 403


def test_comment_images_follow_audience(scene, png):
    """社内向けコメントの画像は、顧客公開の質問でもゲストに見せない。"""
    base, users, parts, as_, upload = scene
    client = as_("admin")
    item = ok(
        client.post(
            f"{base}/qa-items", json={"title": "公開", "visibility": "customer"}
        ),
        201,
    )
    url = f"{base}/qa-items/{item['id']}/comments"
    posted = {}
    for audience in ("internal", "customer"):
        image = upload(client, "comment-images")
        comment = ok(
            client.post(
                url,
                json={
                    "body": audience,
                    "audience": audience,
                    "image_ids": [image["id"]],
                },
            ),
            201,
        )
        assert comment["images"] == [image]
        posted[audience] = (image, comment)

    def direct(audience):
        return f"{base}/comment-images/{posted[audience][0]['id']}"

    def through_share(audience):
        return shared(
            parts["guest"], f"/{item['id']}/images/{posted[audience][0]['id']}"
        )

    assert as_("viewer").get(direct("internal")).content == png
    assert as_("guest_member").get(direct("internal")).status_code == 404
    assert as_("guest_member").get(direct("customer")).content == png
    client = as_("guest")
    assert client.get(through_share("internal")).status_code == 404
    assert client.get(through_share("customer")).content == png
    comments = ok(client.get(shared(parts["guest"], f"/{item['id']}/comments")))
    assert [len(row["images"]) for row in comments["items"]] == [1]

    comment = posted["customer"][1]
    client = as_("admin")
    assert (
        client.delete(
            f"{url}/{comment['id']}", params={"version": comment["version"]}
        ).status_code
        == 204
    )
    assert client.get(direct("customer")).status_code == 404
    assert as_("guest").get(through_share("customer")).status_code == 404


def test_task_from_question_points_back_to_the_images(scene):
    """画像付きの質問もタスクにでき、タスクには元のQ&Aへの案内を残す。"""
    base, users, _, as_, upload = scene
    client = as_("admin")
    image = upload(client, "body-images")
    item = ok(
        client.post(
            f"{base}/qa-items",
            json={"title": "対応", "question": "前 " + marker(image) + " 後"},
        ),
        201,
    )
    created = ok(
        client.post(
            f"{base}/qa-items/{item['id']}/tasks", json={"version": item["version"]}
        ),
        201,
    )
    authorize_as(client, users["admin"])
    description = ok(client.get(f"/tasks/{created['task_id']}"))["description"]
    assert f"前 ［画像「画面」は{item['qa_code']}を参照］ 後" in description


def test_csv_import_replaces_images_with_a_note(scene):
    """ほかの案件から写した質問に画像の記法があっても、取り込みを止めない。"""
    base, _, _, as_, upload = scene
    client = as_("admin")
    content = f"件名,質問内容\n写し,{marker(upload(client, 'body-images'))}"
    result = ok(
        client.post(
            f"{base}/qa-items/import/commit",
            json={"content": content, "on_error": "abort"},
        )
    )
    copied = ok(client.get(f"{base}/qa-items/{result['created'][0]['id']}"))
    assert copied["question"] == "［画像「画面」は出力元のQ&Aを参照］"
