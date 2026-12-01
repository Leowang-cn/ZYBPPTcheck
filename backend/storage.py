"""Object storage implementations for local development and Tencent COS."""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import BinaryIO, Protocol

from .config import Settings


class Storage(Protocol):
    provider: str

    def put(self, key: str, data: bytes) -> None: ...

    def read(self, key: str) -> bytes: ...

    def open(self, key: str) -> BinaryIO: ...

    def presigned_url(self, key: str, expires_s: int = 300) -> str: ...

    def local_path(self, key: str) -> Path: ...


def _safe_key(key: str) -> PurePosixPath:
    path = PurePosixPath(key)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("Invalid object key")
    if "\\" in key or "\x00" in key:
        raise ValueError("Invalid object key")
    return path


class LocalStorage:
    provider = "local"

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        relative = _safe_key(key)
        path = (self.root / Path(*relative.parts)).resolve()
        if path != self.root and self.root not in path.parents:
            raise ValueError("Object key escapes local storage")
        return path

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def read(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def open(self, key: str) -> BinaryIO:
        return self._path(key).open("rb")

    def presigned_url(self, key: str, expires_s: int = 300) -> str:
        raise RuntimeError("Local storage does not issue signed URLs")


class CosStorage:
    provider = "cos"

    def __init__(self, settings: Settings) -> None:
        try:
            from qcloud_cos import CosConfig, CosS3Client
        except ModuleNotFoundError as exc:
            if exc.name != "crcmod":
                raise
            # SDK 1.8.3 imports crcmod for its optional resumable-download CRC check.
            # This adapter only uses ordinary PUT/GET and presigning.
            # Those operations do not call the optional CRC check.
            crcmod_import_stub = ModuleType("crcmod")
            sys.modules["crcmod"] = crcmod_import_stub
            try:
                from qcloud_cos import CosConfig, CosS3Client
            finally:
                sys.modules.pop("crcmod", None)

        config = CosConfig(
            Region=settings.cos_region,
            SecretId=settings.cos_secret_id,
            SecretKey=settings.cos_secret_key,
            Scheme="https",
        )
        self.client = CosS3Client(config)
        self.bucket = settings.cos_bucket
        self.prefix = settings.cos_prefix.strip("/")
        if self.prefix:
            _safe_key(self.prefix)

    def _key(self, key: str) -> str:
        safe = _safe_key(key).as_posix()
        return f"{self.prefix}/{safe}" if self.prefix else safe

    def put(self, key: str, data: bytes) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=self._key(key),
            Body=io.BytesIO(data),
            EnableMD5=False,
        )

    def read(self, key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
        return response["Body"].get_raw_stream().read()

    def open(self, key: str) -> BinaryIO:
        return io.BytesIO(self.read(key))

    def presigned_url(self, key: str, expires_s: int = 300) -> str:
        return self.client.get_presigned_url(
            Method="GET",
            Bucket=self.bucket,
            Key=self._key(key),
            Expired=expires_s,
        )

    def local_path(self, key: str) -> Path:
        raise RuntimeError("COS objects do not have local paths")


def create_storage(settings: Settings) -> Storage:
    if settings.storage_provider == "local":
        return LocalStorage(settings.data_dir / "objects")
    if settings.storage_provider == "cos":
        return CosStorage(settings)
    raise ValueError(f"Unsupported STORAGE_PROVIDER: {settings.storage_provider}")


def safe_filename(value: str, fallback: str = "courseware") -> str:
    name = Path(value.replace("\\", "/")).name
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', "_", name).strip(" .")
    return name[:180] or fallback
