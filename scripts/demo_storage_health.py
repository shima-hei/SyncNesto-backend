"""デモStorageの既定アバターだけを読み、稼働とS3接続を定期確認する。

無料のSupabase Projectは使われない状態が続くと一時停止されるため、定期的に読む。
接続先はデモ専用Projectに固定し、一覧取得・書き込み・削除はしない。
"""

import os
import sys

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

DEMO_ENDPOINT = "https://jxtwcdmaooiasodubofu.storage.supabase.co/storage/v1/s3"
DEMO_REGION = "ap-southeast-1"
DEMO_BUCKET = "syncnesto-demo"
AVATAR_KEY = "default-avatar.png"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
ACCESS_KEY = "DEMO_SUPABASE_S3_ACCESS_KEY_ID"
SECRET_KEY = "DEMO_SUPABASE_S3_SECRET_ACCESS_KEY"


def check(env: dict[str, str]) -> None:
    """HEADと先頭8 bytesのGETだけを実行し、想定外の応答なら例外を出す。"""
    if not env.get(ACCESS_KEY) or not env.get(SECRET_KEY):
        raise RuntimeError("Set the dedicated demo S3 keys")
    client = boto3.client(
        "s3",
        endpoint_url=DEMO_ENDPOINT,
        region_name=DEMO_REGION,
        aws_access_key_id=env[ACCESS_KEY],
        aws_secret_access_key=env[SECRET_KEY],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=10,
            retries={"mode": "standard", "total_max_attempts": 3},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    try:
        head = client.head_object(Bucket=DEMO_BUCKET, Key=AVATAR_KEY)
        size = head.get("ContentLength", 0)
        if size < len(PNG_SIGNATURE) or head.get("ContentType") != "image/png":
            raise RuntimeError("Demo avatar metadata is invalid")
        response = client.get_object(
            Bucket=DEMO_BUCKET, Key=AVATAR_KEY, Range="bytes=0-7"
        )
        body = response["Body"]
        try:
            if (
                response["ResponseMetadata"]["HTTPStatusCode"] != 206
                or response.get("ContentRange") != f"bytes 0-7/{size}"
                or body.read(len(PNG_SIGNATURE) + 1) != PNG_SIGNATURE
            ):
                raise RuntimeError("Demo avatar range response is invalid")
        finally:
            body.close()
    finally:
        client.close()


def main() -> int:
    try:
        check(dict(os.environ))
    except (BotoCoreError, ClientError, RuntimeError, OSError) as error:
        # SDKの例外は署名やURLを含み得るため、種類だけを出す。
        print(
            f"Demo storage health check failed ({type(error).__name__}). "
            "Check the demo project status, S3 keys, and default avatar.",
            file=sys.stderr,
        )
        return 1
    print("Demo storage healthy: existing private avatar metadata and PNG read OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
