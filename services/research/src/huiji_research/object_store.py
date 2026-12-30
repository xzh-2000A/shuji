"""Versioned S3-compatible object storage for G5 research and workshop artifacts."""
from __future__ import annotations

import hashlib
import json
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ObjectStoreError(Exception):
    pass


class S3ObjectStore:
    def __init__(self, endpoint_url: str, bucket: str, *, access_key: str = "any", secret_key: str = "any", region: str = "us-east-1") -> None:
        self.endpoint_url = endpoint_url
        self.bucket = bucket
        self.client = boto3.client(
            "s3", endpoint_url=endpoint_url, region_name=region,
            aws_access_key_id=access_key, aws_secret_access_key=secret_key,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 1}),
        )
        self.versioning_enabled = False

    def ensure_bucket(self) -> dict[str, Any]:
        try:
            self.client.head_bucket(Bucket=self.bucket)
            created = False
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)
            created = True
        try:
            self.client.put_bucket_versioning(Bucket=self.bucket, VersioningConfiguration={"Status": "Enabled"})
            self.versioning_enabled = True
        except Exception:
            self.versioning_enabled = False
        return {"bucket": self.bucket, "created": created, "versioning_enabled": self.versioning_enabled}

    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> dict[str, Any]:
        if not isinstance(data, (bytes, bytearray)):
            raise ObjectStoreError("put_bytes requires bytes")
        raw = bytes(data)
        sha = hashlib.sha256(raw).hexdigest()
        resp = self.client.put_object(Bucket=self.bucket, Key=key, Body=raw, ContentType=content_type)
        return {"key": key, "bucket": self.bucket, "sha256": sha, "bytes": len(raw), "etag": str(resp.get("ETag", "")).strip('"'), "version_id": resp.get("VersionId")}

    def put_json(self, key: str, value: Any) -> dict[str, Any]:
        return self.put_bytes(key, canonical_json(value).encode("utf-8"), content_type="application/json")

    def get_bytes(self, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            raise ObjectStoreError(f"object_not_found_or_unreadable:{key}:{exc}") from exc

    def get_json(self, key: str) -> Any:
        return json.loads(self.get_bytes(key).decode("utf-8"))

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError:
            return False

    def bucket_versioning(self) -> str:
        try:
            return str(self.client.get_bucket_versioning(Bucket=self.bucket).get("Status", "Unversioned"))
        except Exception:
            return "Unknown"
