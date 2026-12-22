"""Private object storage abstraction for uploaded originals and saved exports.

Local filesystem storage is used by default (`DATA_STORAGE_DIR`, defaulting to
`<repo>/private_data`, which is gitignored and dockerignored). Setting
`STORAGE_BACKEND=s3` and `S3_BUCKET_NAME` switches to AWS S3 using IAM roles
without changing any route code.
"""

import os
import re
from pathlib import Path
from typing import Protocol

_SAFE_KEY_RE = re.compile(r"^[a-zA-Z0-9/_\-\.]+$")


def _validate_object_key(key: str) -> str:
    if not key or key.startswith("/") or ".." in key.split("/") or not _SAFE_KEY_RE.match(key):
        raise ValueError("Invalid object key.")
    return key


class ObjectStorage(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str: ...
    def get_bytes(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalObjectStorage:
    def __init__(self, base_dir: str):
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> Path:
        clean_key = _validate_object_key(key)
        target = (self.base_dir / clean_key).resolve()
        if self.base_dir not in target.parents:
            raise ValueError("Object key escapes storage root.")
        return target

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)
        return _validate_object_key(key)

    def get_bytes(self, key: str) -> bytes:
        target = self._resolve(key)
        if not target.exists():
            raise FileNotFoundError(f"Stored object not found: {key}")
        return target.read_bytes()

    def delete(self, key: str) -> None:
        target = self._resolve(key)
        if target.exists():
            target.unlink()


class S3ObjectStorage:
    def __init__(self, bucket: str, prefix: str = "aidb"):
        import boto3  # imported lazily so local dev/CI has no hard dependency

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.client = boto3.client("s3")

    def _full_key(self, key: str) -> str:
        clean_key = _validate_object_key(key)
        return f"{self.prefix}/{clean_key}" if self.prefix else clean_key

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        self.client.put_object(
            Bucket=self.bucket,
            Key=self._full_key(key),
            Body=data,
            ContentType=content_type,
            ServerSideEncryption="AES256",
        )
        return _validate_object_key(key)

    def get_bytes(self, key: str) -> bytes:
        resp = self.client.get_object(Bucket=self.bucket, Key=self._full_key(key))
        return resp["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self._full_key(key))


def get_storage() -> ObjectStorage:
    backend = os.environ.get("STORAGE_BACKEND", "local").lower()
    if backend == "s3":
        bucket = os.environ.get("S3_BUCKET_NAME", "").strip()
        if not bucket:
            raise RuntimeError("S3_BUCKET_NAME must be configured when STORAGE_BACKEND=s3.")
        return S3ObjectStorage(bucket=bucket, prefix=os.environ.get("S3_KEY_PREFIX", "aidb"))
    default_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "private_data"))
    return LocalObjectStorage(os.environ.get("DATA_STORAGE_DIR", default_dir))
