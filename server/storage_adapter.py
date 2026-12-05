"""Pluggable Storage Adapter for ConvertOS.

Supports:
  - STORAGE_BACKEND=local (default): Local disk storage under .convertos-data/
  - STORAGE_BACKEND=s3: AWS S3, Cloudflare R2, or MinIO via S3 API (boto3)

Switching between Local Disk, AWS S3, and Cloudflare R2 requires zero code changes —
only environment variables:
  STORAGE_BACKEND=s3
  S3_BUCKET=my-convertos-bucket
  S3_ENDPOINT_URL=https://<account_id>.r2.cloudflarestorage.com   # omit for AWS S3
  AWS_REGION=auto                                               # e.g. us-east-1 for AWS
  AWS_ACCESS_KEY_ID=...
  AWS_SECRET_ACCESS_KEY=...
"""

import os
import re
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

# Upload ids are server-generated UUIDs; anything else (".", "..", "", "a/b", "%2e%2e") must never reach a path.
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def require_safe_id(value: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise ValueError("Invalid resource id.")
    return value


def _contained(base: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``base`` and guarantee the result is strictly INSIDE base (never base itself)."""
    target = (base / relative.lstrip("/")).resolve()
    if target == base or base not in target.parents:
        raise ValueError("Invalid storage key path.")
    return target


class StorageBackend(ABC):
    name: str = "unknown"

    @abstractmethod
    def save_chunk(self, upload_id: str, index: int, data: bytes) -> None:
        ...

    @abstractmethod
    def assemble_chunks(self, upload_id: str, total_chunks: int, dest_local: Path) -> None:
        ...

    @abstractmethod
    def delete_chunks(self, upload_id: str) -> None:
        ...

    @abstractmethod
    def put_object(self, key: str, local_path: Path, content_type: str = "application/octet-stream") -> None:
        ...

    @abstractmethod
    def ensure_local(self, key: str, cache_path: Path) -> Path:
        ...

    @abstractmethod
    def get_size(self, key: str) -> Optional[int]:
        ...

    @abstractmethod
    def iter_range(self, key: str, start: int, end: int, chunk_size: int = 65536) -> Iterator[bytes]:
        ...

    @abstractmethod
    def delete_object(self, key: str) -> None:
        ...

    @abstractmethod
    def delete_prefix(self, prefix: str) -> None:
        ...

    # --- Reconciliation hooks (used by maintenance.Maintenance); safe no-op defaults for custom backends ---
    def iter_objects(self) -> Iterator[Tuple[str, float]]:
        """Yield (object key, last-modified epoch seconds) for every stored object (chunks excluded)."""
        return iter(())

    def iter_chunk_sets(self) -> Iterator[Tuple[str, float]]:
        """Yield (upload id, newest chunk mtime) for every upload that has chunks stored."""
        return iter(())

    def prune_empty_dirs(self, older_than: float) -> None:
        """Remove empty container directories last modified before ``older_than`` (filesystem backends)."""
        return None


class LocalDiskStorage(StorageBackend):
    """Zero-dependency local filesystem storage with atomic chunk writes & byte-range streaming."""

    name = "local-disk"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.chunks_root = self.root / "chunks"
        self.objects_root = self.root / "objects"
        self.chunks_root.mkdir(parents=True, exist_ok=True)
        self.objects_root.mkdir(parents=True, exist_ok=True)
        self.chunks_root = self.chunks_root.resolve()
        self.objects_root = self.objects_root.resolve()

    def _chunk_dir(self, upload_id: str) -> Path:
        cdir = (self.chunks_root / require_safe_id(upload_id)).resolve()
        if cdir.parent != self.chunks_root:
            raise ValueError("Invalid upload id.")
        return cdir

    def _chunk_path(self, upload_id: str, index: int) -> Path:
        return self._chunk_dir(upload_id) / f"{int(index):06d}.part"

    def _obj_path(self, key: str) -> Path:
        # ".." stripping kept so keys stored by earlier versions resolve identically; containment is the real guard
        return _contained(self.objects_root, key.replace("..", ""))

    def save_chunk(self, upload_id: str, index: int, data: bytes) -> None:
        cdir = self._chunk_dir(upload_id)
        cdir.mkdir(parents=True, exist_ok=True)
        dest = self._chunk_path(upload_id, index)
        tmp = dest.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        tmp.replace(dest)

    def assemble_chunks(self, upload_id: str, total_chunks: int, dest_local: Path) -> None:
        dest_local.parent.mkdir(parents=True, exist_ok=True)
        with open(dest_local, "wb") as out_f:
            for i in range(total_chunks):
                part = self._chunk_path(upload_id, i)
                with open(part, "rb") as in_f:
                    shutil.copyfileobj(in_f, out_f, length=131072)

    def delete_chunks(self, upload_id: str) -> None:
        shutil.rmtree(self._chunk_dir(upload_id), ignore_errors=True)

    def put_object(self, key: str, local_path: Path, content_type: str = "application/octet-stream") -> None:
        dest = self._obj_path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if local_path.resolve() != dest:
            # copyfile (not copy2): the stored object's mtime must be its storage time -- orphan reconciliation
            # uses it as a grace period and must never see a just-written object as "old".
            shutil.copyfile(local_path, dest)

    def ensure_local(self, key: str, cache_path: Path) -> Path:
        src = self._obj_path(key)
        if not src.is_file():
            raise FileNotFoundError(f"Stored object not found: {key}")
        return src

    def get_size(self, key: str) -> Optional[int]:
        p = self._obj_path(key)
        return p.stat().st_size if p.is_file() else None

    def iter_range(self, key: str, start: int, end: int, chunk_size: int = 65536) -> Iterator[bytes]:
        p = self._obj_path(key)
        remaining = max(0, end - start + 1)
        with open(p, "rb") as f:
            f.seek(start)
            while remaining > 0:
                buf = f.read(min(chunk_size, remaining))
                if not buf:
                    break
                yield buf
                remaining -= len(buf)

    def delete_object(self, key: str) -> None:
        try:
            self._obj_path(key).unlink(missing_ok=True)
        except OSError:
            pass

    def delete_prefix(self, prefix: str) -> None:
        try:
            target = _contained(self.objects_root, prefix.replace("..", ""))
        except ValueError:
            return  # never rmtree the objects root itself or anything outside it
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.is_file():
            target.unlink(missing_ok=True)

    def iter_objects(self) -> Iterator[Tuple[str, float]]:
        for dirpath, _dirnames, filenames in os.walk(self.objects_root, followlinks=False):
            for fn in filenames:
                p = Path(dirpath) / fn
                try:
                    mtime = p.lstat().st_mtime
                except OSError:
                    continue
                yield p.relative_to(self.objects_root).as_posix(), mtime

    def iter_chunk_sets(self) -> Iterator[Tuple[str, float]]:
        for d in list(self.chunks_root.iterdir()):
            if not d.is_dir() or d.is_symlink():
                continue
            try:
                newest = max([d.stat().st_mtime] + [f.lstat().st_mtime for f in d.iterdir()])
            except OSError:
                continue
            yield d.name, newest

    def prune_empty_dirs(self, older_than: float) -> None:
        for dirpath, _dirnames, _filenames in os.walk(self.objects_root, topdown=False, followlinks=False):
            p = Path(dirpath)
            if p == self.objects_root:
                continue
            try:
                if p.stat().st_mtime <= older_than:
                    p.rmdir()  # only succeeds when empty; mtime gate avoids racing a fresh put_object mkdir
            except OSError:
                pass


class S3CompatibleStorage(StorageBackend):
    """Production AWS S3 / Cloudflare R2 / MinIO storage adapter via boto3."""

    def __init__(
        self,
        bucket: str,
        endpoint_url: Optional[str] = None,
        region: str = "auto",
        prefix: str = "convertos",
    ) -> None:
        try:
            import boto3  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "STORAGE_BACKEND=s3 requires boto3 (`pip install boto3`)."
            ) from exc

        if not bucket:
            raise ValueError("S3_BUCKET environment variable is required when STORAGE_BACKEND=s3.")

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.endpoint_url = endpoint_url
        self.name = "cloudflare-r2" if (endpoint_url and "r2.cloudflarestorage.com" in endpoint_url) else "aws-s3"

        kwargs = {"region_name": region}
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        self.client = boto3.client("s3", **kwargs)

    def _full_key(self, key: str) -> str:
        clean = key.lstrip("/")
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def _chunk_key(self, upload_id: str, index: int) -> str:
        return self._full_key(f"chunks/{require_safe_id(upload_id)}/{int(index):06d}.part")

    def save_chunk(self, upload_id: str, index: int, data: bytes) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=self._chunk_key(upload_id, index),
            Body=data,
            ContentType="application/octet-stream",
        )

    def assemble_chunks(self, upload_id: str, total_chunks: int, dest_local: Path) -> None:
        dest_local.parent.mkdir(parents=True, exist_ok=True)
        with open(dest_local, "wb") as out_f:
            for i in range(total_chunks):
                resp = self.client.get_object(Bucket=self.bucket, Key=self._chunk_key(upload_id, i))
                body = resp["Body"]
                while True:
                    buf = body.read(131072)
                    if not buf:
                        break
                    out_f.write(buf)
                body.close()

    def delete_chunks(self, upload_id: str) -> None:
        # An empty/invalid id would turn this into "delete every user's chunks" -- refuse it.
        self.delete_prefix(f"chunks/{require_safe_id(upload_id)}/")

    def put_object(self, key: str, local_path: Path, content_type: str = "application/octet-stream") -> None:
        with open(local_path, "rb") as f:
            self.client.put_object(
                Bucket=self.bucket,
                Key=self._full_key(key),
                Body=f,
                ContentType=content_type,
            )

    def ensure_local(self, key: str, cache_path: Path) -> Path:
        if cache_path.is_file():
            return cache_path
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket, self._full_key(key), str(cache_path))
        return cache_path

    def get_size(self, key: str) -> Optional[int]:
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=self._full_key(key))
            return int(head.get("ContentLength", 0))
        except Exception:
            return None

    def iter_range(self, key: str, start: int, end: int, chunk_size: int = 65536) -> Iterator[bytes]:
        resp = self.client.get_object(
            Bucket=self.bucket,
            Key=self._full_key(key),
            Range=f"bytes={start}-{end}",
        )
        body = resp["Body"]
        try:
            while True:
                buf = body.read(chunk_size)
                if not buf:
                    break
                yield buf
        finally:
            body.close()

    def delete_object(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._full_key(key))
        except Exception:
            pass

    def delete_prefix(self, prefix: str) -> None:
        if not prefix.strip("/") or ".." in prefix.split("/"):
            return  # an empty prefix would list (and delete) the whole bucket namespace
        full_prefix = self._full_key(prefix)
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
                objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
                if objs:
                    self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})
        except Exception:
            pass

    def _iter_listing(self) -> Iterator[Tuple[str, float]]:
        base = f"{self.prefix}/" if self.prefix else ""
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=base):
            for o in page.get("Contents", []):
                yield o["Key"][len(base):], o["LastModified"].timestamp()

    def iter_objects(self) -> Iterator[Tuple[str, float]]:
        for key, mtime in self._iter_listing():
            if not key.startswith("chunks/"):
                yield key, mtime

    def iter_chunk_sets(self) -> Iterator[Tuple[str, float]]:
        newest: dict = {}
        for key, mtime in self._iter_listing():
            parts = key.split("/")
            if parts[0] == "chunks" and len(parts) >= 3 and parts[1]:
                newest[parts[1]] = max(mtime, newest.get(parts[1], 0.0))
        yield from newest.items()


def create_storage_backend(data_root: Path) -> StorageBackend:
    backend_mode = os.environ.get("STORAGE_BACKEND", "local").strip().lower()
    if backend_mode in ("s3", "r2", "minio"):
        return S3CompatibleStorage(
            bucket=os.environ.get("S3_BUCKET", ""),
            endpoint_url=os.environ.get("S3_ENDPOINT_URL") or None,
            region=os.environ.get("AWS_REGION", "auto"),
            prefix=os.environ.get("S3_PREFIX", "convertos"),
        )
    return LocalDiskStorage(data_root)
