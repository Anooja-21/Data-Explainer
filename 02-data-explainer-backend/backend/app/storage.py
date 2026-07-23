from __future__ import annotations

import os
import uuid

from app.config import get_settings

settings = get_settings()


class StorageBackend:
    def save(self, user_id: str, filename: str, content: bytes) -> str:
        """Persist bytes and return a storage_url."""
        raise NotImplementedError

    def read(self, storage_url: str) -> bytes:
        raise NotImplementedError

    def delete(self, storage_url: str) -> None:
        raise NotImplementedError


class LocalStorageBackend(StorageBackend):
    """Filesystem-backed storage used for local development and tests."""

    def __init__(self, base_dir: str):
        self.base_dir = base_dir
        os.makedirs(self.base_dir, exist_ok=True)

    def _path_for(self, storage_url: str) -> str:
        # storage_url format: local://<user_id>/<uuid>_<filename>
        rel = storage_url.replace("local://", "", 1)
        return os.path.join(self.base_dir, rel)

    def save(self, user_id: str, filename: str, content: bytes) -> str:
        user_dir = os.path.join(self.base_dir, user_id)
        os.makedirs(user_dir, exist_ok=True)
        safe_name = f"{uuid.uuid4().hex}_{os.path.basename(filename)}"
        full_path = os.path.join(user_dir, safe_name)
        with open(full_path, "wb") as fh:
            fh.write(content)
        return f"local://{user_id}/{safe_name}"

    def read(self, storage_url: str) -> bytes:
        with open(self._path_for(storage_url), "rb") as fh:
            return fh.read()

    def delete(self, storage_url: str) -> None:
        path = self._path_for(storage_url)
        if os.path.exists(path):
            os.remove(path)


class S3StorageBackend(StorageBackend):
    """
    Production storage backend backed by AWS S3.

    Requires `boto3` to be installed and AWS credentials configured (env
    vars, instance profile, or shared credentials file). Objects are
    stored under `<user_id>/<uuid>_<filename>` inside `S3_BUCKET`, encrypted
    at rest using SSE-S3 (AES-256) per the PRD's security requirements.
    """

    def __init__(self, bucket: str, region: str):
        import boto3  # imported lazily so local dev doesn't need boto3 installed

        self.bucket = bucket
        self.client = boto3.client("s3", region_name=region)

    def save(self, user_id: str, filename: str, content: bytes) -> str:
        key = f"{user_id}/{uuid.uuid4().hex}_{filename}"
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=content,
            ServerSideEncryption="AES256",
        )
        return f"s3://{self.bucket}/{key}"

    def read(self, storage_url: str) -> bytes:
        _, _, rest = storage_url.partition("s3://")
        bucket, _, key = rest.partition("/")
        obj = self.client.get_object(Bucket=bucket, Key=key)
        return obj["Body"].read()

    def delete(self, storage_url: str) -> None:
        _, _, rest = storage_url.partition("s3://")
        bucket, _, key = rest.partition("/")
        self.client.delete_object(Bucket=bucket, Key=key)


def get_storage_backend() -> StorageBackend:
    if settings.STORAGE_BACKEND == "s3":
        return S3StorageBackend(bucket=settings.S3_BUCKET, region=settings.S3_REGION)
    return LocalStorageBackend(base_dir=settings.LOCAL_STORAGE_DIR)
