"""デモStorageの定期確認が、固定した画像の読み取りだけで終わることを検証する。"""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from scripts import demo_storage_health as health

pytestmark = pytest.mark.no_db

KEYS = {health.ACCESS_KEY: "demo-key", health.SECRET_KEY: "demo-secret"}


@pytest.fixture
def factory(monkeypatch):
    client = MagicMock()
    client.head_object.return_value = {
        "ContentLength": 100,
        "ContentType": "image/png",
    }
    body = MagicMock()
    body.read.return_value = health.PNG_SIGNATURE
    client.get_object.return_value = {
        "Body": body,
        "ContentRange": "bytes 0-7/100",
        "ResponseMetadata": {"HTTPStatusCode": 206},
    }
    factory = MagicMock(return_value=client)
    monkeypatch.setattr(health.boto3, "client", factory)
    return factory


@pytest.mark.parametrize("missing", KEYS)
def test_missing_demo_key_fails_before_network(factory, missing):
    """通常用のキーがあっても、デモ用の代わりに使わない。"""
    env = {**KEYS, "AWS_ACCESS_KEY_ID": "normal", "AWS_SECRET_ACCESS_KEY": "normal"}
    del env[missing]
    with pytest.raises(RuntimeError):
        health.check(env)
    factory.assert_not_called()


def test_reads_only_fixed_avatar_and_closes_connections(factory):
    health.check(KEYS)
    client = factory.return_value
    assert factory.call_args.kwargs["endpoint_url"] == health.DEMO_ENDPOINT
    assert [call[0] for call in client.method_calls] == [
        "head_object",
        "get_object",
        "close",
    ]
    client.get_object.assert_called_once_with(
        Bucket="syncnesto-demo", Key="default-avatar.png", Range="bytes=0-7"
    )
    client.get_object.return_value["Body"].close.assert_called_once()


@pytest.mark.parametrize(
    ("prefix", "status"), [(b"wrong", 206), (health.PNG_SIGNATURE, 200)]
)
def test_unexpected_response_fails_and_closes_body(factory, prefix, status):
    response = factory.return_value.get_object.return_value
    response["Body"].read.return_value = prefix
    response["ResponseMetadata"]["HTTPStatusCode"] = status
    with pytest.raises(RuntimeError):
        health.check(KEYS)
    response["Body"].close.assert_called_once()
    factory.return_value.close.assert_called_once()


def test_failure_exits_nonzero_without_leaking_sdk_message(
    factory, monkeypatch, capsys
):
    for key, value in KEYS.items():
        monkeypatch.setenv(key, value)
    factory.return_value.head_object.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "demo-secret signed-url"}},
        "HeadObject",
    )
    assert health.main() == 1
    error = capsys.readouterr().err
    assert "ClientError" in error
    assert "demo-secret" not in error
    assert "signed-url" not in error
