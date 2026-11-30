from __future__ import annotations

from dataclasses import dataclass
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
import time

from fastapi import HTTPException, UploadFile

from app.core.runtime import media_dir_path


@dataclass(frozen=True)
class StoredMedia:
    name: str
    url: str


@dataclass(frozen=True)
class StoredObjectMetadata:
    size: int
    content_type: str
    etag: str | None = None


class MediaStorage:
    def store_upload(
        self,
        file: UploadFile,
        object_name: str,
        max_bytes: int,
        *,
        local_base_url: str,
    ) -> StoredMedia:
        raise NotImplementedError


class LocalMediaStorage(MediaStorage):
    def store_upload(
        self,
        file: UploadFile,
        object_name: str,
        max_bytes: int,
        *,
        local_base_url: str,
    ) -> StoredMedia:
        media_dir = media_dir_path()
        media_dir.mkdir(parents=True, exist_ok=True)
        target_path = media_dir / object_name
        _write_upload_with_limit(file, target_path, max_bytes)
        return StoredMedia(
            name=object_name,
            url=f"{local_base_url.rstrip('/')}/media/{object_name}",
        )


class R2MediaStorage(MediaStorage):
    def __init__(self, *, metadata_probe: bool = False) -> None:
        self.bucket = _required_env("CLOUDFLARE_R2_BUCKET")
        self.public_url = _required_env("CLOUDFLARE_R2_PUBLIC_URL").rstrip("/")
        self.prefix = os.getenv("CLOUDFLARE_R2_PREFIX", "uploads").strip("/")
        self._client = None
        self._metadata_probe = metadata_probe

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "s3",
                endpoint_url=getattr(self, "_endpoint_url", None) or _r2_endpoint_url(),
                aws_access_key_id=_required_env("CLOUDFLARE_R2_ACCESS_KEY_ID"),
                aws_secret_access_key=_required_env(
                    "CLOUDFLARE_R2_SECRET_ACCESS_KEY"
                ),
                region_name="auto",
                config=(Config(connect_timeout=2, read_timeout=3,
                               retries={"total_max_attempts": 1})
                        if getattr(self, "_metadata_probe", False) else None),
            )
        return self._client

    def bounded_metadata_reader(self):
        """Same server-configured bucket/key space, separate short-timeout SDK.

        Upload signing/copy/deletion keep their normal client. Injected storage
        adapters can supply their own bounded reader without loading real keys.
        Private message storage never enters this public-client constructor.
        """
        if type(self) is not R2MediaStorage:
            return self
        reader = object.__new__(R2MediaStorage)
        reader.bucket, reader.prefix, reader.public_url = self.bucket, self.prefix, self.public_url
        endpoint = (getattr(getattr(self._client, "meta", None), "endpoint_url", None)
                    or getattr(self, "_endpoint_url", None) or _r2_endpoint_url())
        # Both the validation reader and the later signed source GET use this
        # exact configured origin, not a URL/bucket supplied in an upload body.
        reader._endpoint_url = self._endpoint_url = endpoint
        reader._metadata_probe, reader._client = True, None
        return reader

    def bind_metadata_version(self, object_name: str, etag: str) -> None:
        if (not isinstance(etag, str)
                or not re.fullmatch(r'"[0-9a-fA-F]{32}(?:-[1-9][0-9]*)?"', etag)):
            raise ValueError("Uploaded video version could not be verified.")
        self._metadata_object_name, self._metadata_etag = object_name, etag

    def store_upload(
        self,
        file: UploadFile,
        object_name: str,
        max_bytes: int,
        *,
        local_base_url: str,
    ) -> StoredMedia:
        del local_base_url
        key = f"{self.prefix}/{object_name}" if self.prefix else object_name
        temp_path = _write_upload_to_temp_file(file, max_bytes)
        try:
            self.client.upload_file(
                str(temp_path),
                self.bucket,
                key,
                ExtraArgs={
                    "ContentType": file.content_type or "application/octet-stream",
                    "CacheControl": "public, max-age=31536000, immutable",
                },
            )
        finally:
            temp_path.unlink(missing_ok=True)
        return StoredMedia(name=object_name, url=f"{self.public_url}/{key}")

    def public_object_url(self, object_name: str) -> str:
        return f"{self.public_url}/{self._key(object_name)}"

    def create_direct_upload_url(
        self,
        object_name: str,
        *,
        content_type: str,
        content_length: int,
        expires_seconds: int,
    ) -> str:
        return self.client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": self._key(object_name),
                "ContentType": content_type,
                "ContentLength": content_length,
                "IfNoneMatch": "*",
            },
            ExpiresIn=expires_seconds,
            HttpMethod="PUT",
        )

    def object_metadata(self, object_name: str) -> StoredObjectMetadata:
        response = self.client.head_object(
            Bucket=self.bucket,
            Key=self._key(object_name),
        )
        return StoredObjectMetadata(
            size=int(response.get("ContentLength", 0)),
            content_type=str(response.get("ContentType") or "application/octet-stream"),
            etag=str(response["ETag"]) if response.get("ETag") else None,
        )

    def read_object_range(self, object_name: str, start: int, end: int) -> bytes:
        if start < 0 or end < start or end - start + 1 > 8 * 1024 * 1024:
            raise ValueError("Media metadata range is outside its bounded budget")
        version = {}
        if getattr(self, "_metadata_object_name", None) is not None:
            if self._metadata_object_name != object_name:
                raise ValueError("Metadata reader is bound to a different object.")
            version["IfMatch"] = self._metadata_etag
        response = self.client.get_object(
            Bucket=self.bucket,
            Key=self._key(object_name),
            Range=f"bytes={start}-{end}",
            **version,
        )
        body = response["Body"]
        try:
            # Even a misbehaving origin that ignores Range cannot make this API
            # download an entire large original.
            data = bytes(body.read(end - start + 2))
            if len(data) > end - start + 1:
                raise ValueError("Media origin exceeded the metadata range")
            return data
        finally:
            body.close()

    def promote_object(
        self,
        pending_name: str,
        final_name: str,
        *,
        content_type: str,
    ) -> None:
        self.client.copy_object(
            Bucket=self.bucket,
            Key=self._key(final_name),
            CopySource={"Bucket": self.bucket, "Key": self._key(pending_name)},
            ContentType=content_type,
            CacheControl="public, max-age=31536000, immutable",
            MetadataDirective="REPLACE",
        )
        # Keep the immutable source while its signed PUT can still be used.
        # This makes retry after a thumbnail/copy/DB failure idempotent and
        # prevents a client recreating an untracked source after deletion.
        # Ledger-driven cleanup removes it only after the grant expires.

    def signed_read_url(self, object_name: str, *, expires_seconds: int,
                        etag: str | None = None) -> str:
        params = {"Bucket": self.bucket, "Key": self._key(object_name),
                  "ResponseCacheControl": "private, no-store"}
        if etag is not None:
            params["IfMatch"] = etag
        return self.client.generate_presigned_url(
            "get_object", Params=params,
            ExpiresIn=expires_seconds, HttpMethod="GET",
        )

    def delete_object(self, object_name: str | None) -> None:
        if object_name is None:
            return
        self.client.delete_object(Bucket=self.bucket, Key=self._key(object_name))

    def _key(self, object_name: str) -> str:
        return f"{self.prefix}/{object_name}" if self.prefix else object_name


class PrivateChatR2Storage(R2MediaStorage):
    """Separate, explicitly verified private bucket. Never expose a public URL."""

    def __init__(self) -> None:
        if os.getenv("CHAT_R2_PRIVATE_VERIFIED", "").lower() != "true":
            raise RuntimeError("Private photo storage has not been verified")
        self.bucket = _required_env("CHAT_R2_PRIVATE_BUCKET")
        if self.bucket == os.getenv("CLOUDFLARE_R2_BUCKET", "").strip():
            raise RuntimeError("Private messages require a separate bucket")
        self.prefix = "chat"
        self._client = None

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config
            self._client = boto3.client(
                "s3", endpoint_url=os.getenv("CHAT_R2_ENDPOINT_URL", "").strip() or _r2_endpoint_url(),
                aws_access_key_id=_required_env("CHAT_R2_ACCESS_KEY_ID"),
                aws_secret_access_key=_required_env("CHAT_R2_SECRET_ACCESS_KEY"),
                region_name="auto",
                config=Config(connect_timeout=5, read_timeout=8,
                              retries={"max_attempts": 1, "mode": "standard"}),
            )
        return self._client

    def public_object_url(self, object_name: str) -> str:
        raise RuntimeError("Private message objects have no public URL")

    def store_upload(self, *args, **kwargs):
        raise RuntimeError("Private message bytes must upload directly to storage")

    def promote_object(self, pending_name: str, final_name: str, *, content_type: str) -> None:
        self.client.copy_object(
            Bucket=self.bucket, Key=self._key(final_name),
            CopySource={"Bucket": self.bucket, "Key": self._key(pending_name)},
            ContentType=content_type, CacheControl="private, no-store",
            MetadataDirective="REPLACE",
        )
        self.delete_object(pending_name)

    def signed_read_url(self, object_name: str, *, expires_seconds: int,
                        etag: str | None = None) -> str:
        params = {"Bucket": self.bucket, "Key": self._key(object_name),
                  "ResponseCacheControl": "private, no-store"}
        if etag is not None:
            params["IfMatch"] = etag
        return self.client.generate_presigned_url(
            "get_object", Params=params,
            ExpiresIn=expires_seconds, HttpMethod="GET",
        )

    def download_for_validation(self, object_name: str, output,
                                metadata: StoredObjectMetadata) -> None:
        """Read only the reserved, immutable private object, with a hard bound.

        These are R2-to-Render incoming bytes, not a Render-to-Bunny upload.
        Bunny later fetches the same ETag directly from R2.
        """
        if not metadata.etag or not 0 < metadata.size <= 50 * 1024 * 1024:
            raise ValueError("Video source metadata could not be verified.")
        response = self.client.get_object(
            Bucket=self.bucket, Key=self._key(object_name), IfMatch=metadata.etag,
        )
        body = response["Body"]
        try:
            if (int(response.get("ContentLength", -1)) != metadata.size
                    or response.get("ETag") != metadata.etag):
                raise ValueError("Video changed during verification. Choose it again.")
            total = 0
            deadline = time.monotonic() + 15
            while True:
                if time.monotonic() > deadline:
                    raise RuntimeError("Private video verification download timed out")
                chunk = body.read(min(1024 * 1024, metadata.size - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > metadata.size:
                    raise ValueError("Video exceeds its reserved upload size.")
                output.write(chunk)
            if total != metadata.size:
                raise ValueError("Video upload is incomplete. Choose it again.")
        finally:
            body.close()


def configured_media_storage() -> MediaStorage:
    backend = os.getenv("MEDIA_STORAGE_BACKEND", "local").strip().lower()
    if backend in {"", "local", "disk"}:
        return LocalMediaStorage()
    if backend in {"r2", "cloudflare_r2", "cloudflare"}:
        return R2MediaStorage()
    raise HTTPException(
        status_code=500,
        detail=f"Unknown media backend: {backend}",
    )


def _write_upload_with_limit(file: UploadFile, path: Path, max_bytes: int) -> int:
    bytes_written = 0
    with path.open("wb") as output:
        while chunk := file.file.read(1024 * 1024):
            bytes_written += len(chunk)
            if bytes_written > max_bytes:
                output.close()
                path.unlink(missing_ok=True)
                _raise_file_too_large(max_bytes)
            output.write(chunk)
    return bytes_written


def _write_upload_to_temp_file(file: UploadFile, max_bytes: int) -> Path:
    bytes_written = 0
    with NamedTemporaryFile(delete=False) as output:
        temp_path = Path(output.name)
        try:
            while chunk := file.file.read(1024 * 1024):
                bytes_written += len(chunk)
                if bytes_written > max_bytes:
                    output.close()
                    temp_path.unlink(missing_ok=True)
                    _raise_file_too_large(max_bytes)
                output.write(chunk)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
    return temp_path


def _raise_file_too_large(max_bytes: int) -> None:
    limit_mb = max_bytes // (1024 * 1024)
    raise HTTPException(
        status_code=413,
        detail=f"File is too large. Limit is {limit_mb} MB.",
    )


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if value:
        return value
    raise HTTPException(
        status_code=500,
        detail=f"Missing environment variable: {name}",
    )


def _r2_endpoint_url() -> str:
    configured = os.getenv("CLOUDFLARE_R2_ENDPOINT_URL", "").strip().rstrip("/")
    if configured:
        return configured
    account_id = _required_env("CLOUDFLARE_R2_ACCOUNT_ID")
    return f"https://{account_id}.r2.cloudflarestorage.com"
