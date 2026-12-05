"""Persistent SQLite Metadata Store + Automatic Privacy TTL Sweeper for ConvertOS.

Replaces volatile in-memory dictionaries so resumable uploads (Pause/Resume) and
converted outputs survive server restarts, and automatically purges expired user
photos after RETENTION_SECONDS (default: 3600s = 1 hour).
"""

import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from storage_adapter import StorageBackend

DEFAULT_RETENTION_SECONDS = int(os.environ.get("RETENTION_SECONDS", "3600"))  # 1 hour


def _safe_delete_chunks(storage: StorageBackend, upload_id: str) -> None:
    try:
        storage.delete_chunks(upload_id)
    except ValueError:
        pass  # invalid id: storage refused to build a path for it


class StateStore:
    def __init__(self, db_path: Path, retention_seconds: int = DEFAULT_RETENTION_SECONDS) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.retention_seconds = max(30, int(retention_seconds))
        self.lock = threading.RLock()

        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

        # Observability counters
        self.stats = {
            "startedAt": time.time(),
            "purgedUploads": 0,
            "purgedConversions": 0,
            "totalConversions": 0,
            "rateLimitRejections": 0,
            "magicByteRejections": 0,
            "authRejections": 0,
        }
        self._stop_event = threading.Event()
        self._sweeper_thread: Optional[threading.Thread] = None

    def _init_schema(self) -> None:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS uploads (
                    upload_id TEXT PRIMARY KEY,
                    owner_sid TEXT NOT NULL,
                    original_name TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    chunk_size INTEGER NOT NULL,
                    total_chunks INTEGER NOT NULL,
                    bytes_received INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'uploading',
                    storage_key TEXT,
                    preview_key TEXT,
                    width INTEGER,
                    height INTEGER,
                    format TEXT,
                    has_alpha INTEGER DEFAULT 0,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS upload_chunks (
                    upload_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    PRIMARY KEY (upload_id, chunk_index),
                    FOREIGN KEY (upload_id) REFERENCES uploads(upload_id) ON DELETE CASCADE
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS conversions (
                    conversion_id TEXT PRIMARY KEY,
                    upload_id TEXT NOT NULL,
                    owner_sid TEXT NOT NULL,
                    output_name TEXT NOT NULL,
                    storage_key TEXT NOT NULL,
                    preview_key TEXT NOT NULL,
                    format TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_uploads_expires ON uploads(expires_at);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_conversions_expires ON conversions(expires_at);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_conversions_upload ON conversions(upload_id);")
            self.conn.commit()

    # ------------------------------------------------------------------
    # Upload Sessions
    # ------------------------------------------------------------------
    def create_upload(
        self,
        upload_id: str,
        owner_sid: str,
        original_name: str,
        mime_type: str,
        file_size: int,
        chunk_size: int,
        total_chunks: int,
    ) -> Dict[str, Any]:
        now = time.time()
        exp = now + self.retention_seconds
        with self.lock:
            self.conn.execute(
                """
                INSERT INTO uploads (
                    upload_id, owner_sid, original_name, mime_type,
                    file_size, chunk_size, total_chunks, bytes_received,
                    status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'uploading', ?, ?)
                """,
                (upload_id, owner_sid, original_name, mime_type, file_size, chunk_size, total_chunks, now, exp),
            )
            self.conn.commit()
        return self.get_upload(upload_id)  # type: ignore

    def get_upload(self, upload_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            row = self.conn.execute("SELECT * FROM uploads WHERE upload_id = ?", (upload_id,)).fetchone()
            if not row:
                return None
            chunk_rows = self.conn.execute(
                "SELECT chunk_index FROM upload_chunks WHERE upload_id = ? ORDER BY chunk_index ASC",
                (upload_id,),
            ).fetchall()
            received: List[int] = [int(r["chunk_index"]) for r in chunk_rows]
            return {
                "uploadId": row["upload_id"],
                "ownerSid": row["owner_sid"],
                "originalName": row["original_name"],
                "mimeType": row["mime_type"],
                "fileSize": int(row["file_size"]),
                "chunkSize": int(row["chunk_size"]),
                "totalChunks": int(row["total_chunks"]),
                "bytesReceived": int(row["bytes_received"]),
                "status": row["status"],
                "storageKey": row["storage_key"],
                "previewKey": row["preview_key"],
                "width": row["width"],
                "height": row["height"],
                "format": row["format"],
                "hasAlpha": bool(row["has_alpha"]),
                "createdAt": float(row["created_at"]),
                "expiresAt": float(row["expires_at"]),
                "receivedChunks": set(received),
                "uploadedChunksList": received,
            }

    def record_chunk(self, upload_id: str, chunk_index: int, size_bytes: int) -> Dict[str, int]:
        now = time.time()
        new_exp = now + self.retention_seconds
        with self.lock:
            existing = self.conn.execute(
                "SELECT size_bytes FROM upload_chunks WHERE upload_id = ? AND chunk_index = ?",
                (upload_id, chunk_index),
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    "INSERT INTO upload_chunks (upload_id, chunk_index, size_bytes) VALUES (?, ?, ?)",
                    (upload_id, chunk_index, size_bytes),
                )
                self.conn.execute(
                    "UPDATE uploads SET bytes_received = bytes_received + ?, expires_at = ? WHERE upload_id = ?",
                    (size_bytes, new_exp, upload_id),
                )
            else:
                delta = size_bytes - int(existing["size_bytes"])
                self.conn.execute(
                    "UPDATE upload_chunks SET size_bytes = ? WHERE upload_id = ? AND chunk_index = ?",
                    (size_bytes, upload_id, chunk_index),
                )
                self.conn.execute(
                    "UPDATE uploads SET bytes_received = bytes_received + ?, expires_at = ? WHERE upload_id = ?",
                    (delta, new_exp, upload_id),
                )
            self.conn.commit()
            cnt = self.conn.execute(
                "SELECT COUNT(*) AS c FROM upload_chunks WHERE upload_id = ?", (upload_id,)
            ).fetchone()["c"]
            bytes_rec = self.conn.execute(
                "SELECT bytes_received FROM uploads WHERE upload_id = ?", (upload_id,)
            ).fetchone()["bytes_received"]
            return {"receivedCount": int(cnt), "bytesReceived": int(bytes_rec)}

    def mark_upload_completed(
        self,
        upload_id: str,
        storage_key: str,
        preview_key: str,
        width: int,
        height: int,
        fmt: str,
        has_alpha: bool,
        actual_size: int,
    ) -> None:
        now = time.time()
        new_exp = now + self.retention_seconds
        with self.lock:
            self.conn.execute(
                """
                UPDATE uploads
                SET status = 'completed',
                    storage_key = ?,
                    preview_key = ?,
                    width = ?,
                    height = ?,
                    format = ?,
                    has_alpha = ?,
                    file_size = ?,
                    expires_at = ?
                WHERE upload_id = ?
                """,
                (storage_key, preview_key, width, height, fmt, 1 if has_alpha else 0, actual_size, new_exp, upload_id),
            )
            self.conn.execute("DELETE FROM upload_chunks WHERE upload_id = ?", (upload_id,))
            self.conn.commit()

    def delete_upload(self, upload_id: str, storage: StorageBackend) -> None:
        with self.lock:
            u_row = self.conn.execute(
                "SELECT storage_key, preview_key FROM uploads WHERE upload_id = ?", (upload_id,)
            ).fetchone()
            c_rows = self.conn.execute(
                "SELECT conversion_id, storage_key, preview_key FROM conversions WHERE upload_id = ?",
                (upload_id,),
            ).fetchall()
            self.conn.execute("DELETE FROM conversions WHERE upload_id = ?", (upload_id,))
            self.conn.execute("DELETE FROM uploads WHERE upload_id = ?", (upload_id,))
            self.conn.commit()

        if u_row is None and not c_rows:
            return  # nothing recorded under this id -> never touch storage with an unvalidated id
        _safe_delete_chunks(storage, upload_id)
        if u_row:
            if u_row["storage_key"]:
                storage.delete_object(u_row["storage_key"])
            if u_row["preview_key"] and u_row["preview_key"] != u_row["storage_key"]:
                storage.delete_object(u_row["preview_key"])
        for c in c_rows:
            storage.delete_object(c["storage_key"])
            if c["preview_key"] != c["storage_key"]:
                storage.delete_object(c["preview_key"])
            storage.delete_prefix(f"outputs/{c['conversion_id']}")

    # ------------------------------------------------------------------
    # Conversion Records
    # ------------------------------------------------------------------
    def save_conversion(
        self,
        conversion_id: str,
        upload_id: str,
        owner_sid: str,
        output_name: str,
        storage_key: str,
        preview_key: str,
        fmt: str,
        mime_type: str,
        size: int,
        width: int,
        height: int,
        duration_ms: int,
    ) -> None:
        now = time.time()
        exp = now + self.retention_seconds
        with self.lock:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO conversions (
                    conversion_id, upload_id, owner_sid, output_name,
                    storage_key, preview_key, format, mime_type,
                    size, width, height, duration_ms, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversion_id,
                    upload_id,
                    owner_sid,
                    output_name,
                    storage_key,
                    preview_key,
                    fmt,
                    mime_type,
                    size,
                    width,
                    height,
                    duration_ms,
                    now,
                    exp,
                ),
            )
            self.stats["totalConversions"] += 1
            self.conn.commit()

    def get_conversion(self, conversion_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM conversions WHERE conversion_id = ?", (conversion_id,)
            ).fetchone()
            if not row:
                return None
            return {
                "conversionId": row["conversion_id"],
                "uploadId": row["upload_id"],
                "ownerSid": row["owner_sid"],
                "outputName": row["output_name"],
                "storageKey": row["storage_key"],
                "previewKey": row["preview_key"],
                "format": row["format"],
                "mimeType": row["mime_type"],
                "size": int(row["size"]),
                "width": int(row["width"]),
                "height": int(row["height"]),
                "durationMs": int(row["duration_ms"]),
                "createdAt": float(row["created_at"]),
                "expiresAt": float(row["expires_at"]),
            }

    # ------------------------------------------------------------------
    # Privacy TTL Sweeper & Metrics
    # ------------------------------------------------------------------
    def purge_expired(self, storage: StorageBackend, now: Optional[float] = None) -> Dict[str, int]:
        ts = now if now is not None else time.time()
        with self.lock:
            exp_uploads = self.conn.execute(
                "SELECT upload_id, storage_key, preview_key FROM uploads WHERE expires_at <= ?", (ts,)
            ).fetchall()
            exp_convs = self.conn.execute(
                "SELECT conversion_id, storage_key, preview_key FROM conversions WHERE expires_at <= ?",
                (ts,),
            ).fetchall()

            if exp_convs:
                self.conn.executemany(
                    "DELETE FROM conversions WHERE conversion_id = ?",
                    [(r["conversion_id"],) for r in exp_convs],
                )
            if exp_uploads:
                self.conn.executemany(
                    "DELETE FROM uploads WHERE upload_id = ?",
                    [(r["upload_id"],) for r in exp_uploads],
                )
            if exp_convs or exp_uploads:
                self.conn.commit()
                self.stats["purgedUploads"] += len(exp_uploads)
                self.stats["purgedConversions"] += len(exp_convs)

        for u in exp_uploads:
            _safe_delete_chunks(storage, u["upload_id"])
            if u["storage_key"]:
                storage.delete_object(u["storage_key"])
            if u["preview_key"] and u["preview_key"] != u["storage_key"]:
                storage.delete_object(u["preview_key"])

        for c in exp_convs:
            storage.delete_object(c["storage_key"])
            if c["preview_key"] != c["storage_key"]:
                storage.delete_object(c["preview_key"])
            storage.delete_prefix(f"outputs/{c['conversion_id']}")

        return {"purgedUploads": len(exp_uploads), "purgedConversions": len(exp_convs)}

    def start_sweeper(
        self,
        storage: StorageBackend,
        interval_sec: int = 60,
        extra_tasks: Optional[List[Callable[[], Any]]] = None,
    ) -> None:
        if self._sweeper_thread and self._sweeper_thread.is_alive():
            return

        def _loop() -> None:
            while not self._stop_event.wait(max(5, interval_sec)):
                for task in [lambda: self.purge_expired(storage), *(extra_tasks or [])]:
                    try:
                        task()
                    except Exception as exc:  # keep sweeping, but don't hide failures
                        sys.stderr.write(f"[ConvertOS] sweeper task failed: {exc!r}\n")

        self._sweeper_thread = threading.Thread(target=_loop, name="ConvertOS-TTL-Sweeper", daemon=True)
        self._sweeper_thread.start()

    def referenced_resources(self) -> Tuple[Set[str], Set[str], Set[str]]:
        """Snapshot of what the database still points to: (object keys, conversion ids, upload ids).
        Keys are normalised the same way LocalDiskStorage maps them to paths."""
        keys: Set[str] = set()
        conversions: Set[str] = set()
        uploads: Set[str] = set()
        with self.lock:
            for r in self.conn.execute("SELECT upload_id, storage_key, preview_key FROM uploads"):
                uploads.add(r["upload_id"])
                keys.update(k.lstrip("/").replace("..", "") for k in (r["storage_key"], r["preview_key"]) if k)
            for r in self.conn.execute("SELECT conversion_id, storage_key, preview_key FROM conversions"):
                conversions.add(r["conversion_id"])
                keys.update(k.lstrip("/").replace("..", "") for k in (r["storage_key"], r["preview_key"]) if k)
        return keys, conversions, uploads

    def stop_sweeper(self) -> None:
        self._stop_event.set()

    def get_metrics(self) -> Dict[str, Any]:
        with self.lock:
            active_uploads = self.conn.execute("SELECT COUNT(*) AS c FROM uploads").fetchone()["c"]
            active_convs = self.conn.execute("SELECT COUNT(*) AS c FROM conversions").fetchone()["c"]
            return {
                "uptimeSeconds": int(time.time() - self.stats["startedAt"]),
                "retentionSeconds": self.retention_seconds,
                "activeUploads": int(active_uploads),
                "activeConversions": int(active_convs),
                "totalConversions": self.stats["totalConversions"],
                "purgedUploads": self.stats["purgedUploads"],
                "purgedConversions": self.stats["purgedConversions"],
                "rateLimitRejections": self.stats["rateLimitRejections"],
                "magicByteRejections": self.stats["magicByteRejections"],
                "authRejections": self.stats["authRejections"],
            }
