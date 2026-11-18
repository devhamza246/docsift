from datetime import datetime

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from app.config import get_settings


def _client(*, bounded: bool = False):
    s = get_settings()
    extra = {"connect_timeout": 3, "read_timeout": 5, "retries": {"max_attempts": 2}} if bounded else {}
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint,
        aws_access_key_id=s.s3_access_key,
        aws_secret_access_key=s.s3_secret_key,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4", **extra),
    )


def ensure_bucket() -> None:
    client, bucket = _client(bounded=True), get_settings().s3_bucket
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError:
        client.create_bucket(Bucket=bucket)


def put(key: str, data: bytes) -> None:
    _client().put_object(Bucket=get_settings().s3_bucket, Key=key, Body=data)


def get(key: str) -> bytes:
    return _client().get_object(Bucket=get_settings().s3_bucket, Key=key)["Body"].read()


def delete_prefix(prefix: str) -> int:
    """Delete every object whose key starts with `prefix`; return the count removed."""
    client, bucket = _client(), get_settings().s3_bucket
    removed = 0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
        if keys:
            client.delete_objects(Bucket=bucket, Delete={"Objects": keys})
            removed += len(keys)
    return removed


def list_objects(prefix: str) -> list[tuple[str, datetime]]:
    """(key, last_modified) of every object whose key starts with `prefix`."""
    client, bucket = _client(), get_settings().s3_bucket
    out = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        out.extend((o["Key"], o["LastModified"]) for o in page.get("Contents", []))
    return out


def delete_keys(keys: list[str]) -> int:
    """Delete exactly these keys (batched); return the count requested."""
    client, bucket = _client(), get_settings().s3_bucket
    for i in range(0, len(keys), 1000):
        client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})
    return len(keys)
