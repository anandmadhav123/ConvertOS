"""Housekeeping that keeps ConvertOS's privacy promise when the normal per-row TTL purge can't see a file.

* WorkArea      -- per-process scratch directory under <data>/work, guarded by an exclusive flock that the kernel
                   releases even on SIGKILL. Any work dir whose lock can be acquired belongs to a dead process and
                   is reclaimed; loose entries from pre-WorkArea versions are reclaimed too.
* Maintenance   -- periodic sweep (startup + every SWEEP_INTERVAL_SECONDS) that removes
                     - files in the legacy pre-storage-adapter layout (<data>/uploads, <data>/outputs) older than
                       the retention period (no current code reads or writes them),
                     - stored objects and chunk sets that no database row references (e.g. left behind by a crash
                       between writing a file and recording it), once older than ORPHAN_GRACE_SECONDS,
                     - work dirs of crashed processes.
"""

import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Dict, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows: fall back to PID liveness checks
    fcntl = None  # type: ignore[assignment]

LEGACY_DIRS = ("uploads", "outputs")  # pre-migration layout directly under the data root
STALE_OWN_WORK_SECONDS = 6 * 3600  # a request scratch dir this old in our own work dir was abandoned


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


class WorkArea:
    PREFIX = "proc-"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.dir = self.root / f"{self.PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.dir.mkdir()
        self._lock_fh = open(self.dir / ".lock", "w")
        if fcntl is not None:
            fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        self._lock_fh.write(str(os.getpid()))
        self._lock_fh.flush()

    def _owner_alive(self, d: Path) -> bool:
        lock = d / ".lock"
        if not lock.exists():
            # mkdir happens just before the lock file is created: treat very young dirs as alive
            try:
                return time.time() - d.stat().st_mtime < 60
            except OSError:
                return False
        if fcntl is not None:
            try:
                fh = open(lock, "r")
            except OSError:
                return True
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True  # someone holds it -> owner process is running
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                return False
            finally:
                fh.close()
        try:  # no flock available: best-effort PID check from "proc-<pid>-<rand>"
            os.kill(int(d.name[len(self.PREFIX):].split("-", 1)[0]), 0)
            return True
        except (ValueError, ProcessLookupError):
            return False
        except PermissionError:
            return True

    def sweep(self) -> int:
        removed = 0
        now = time.time()
        for entry in list(self.root.iterdir()):
            if entry == self.dir:
                continue
            if entry.is_dir() and entry.name.startswith(self.PREFIX) and self._owner_alive(entry):
                continue
            # dead owner's dir, or a loose entry written by a pre-WorkArea version (no live process creates those)
            _remove(entry)
            removed += 1
        for entry in list(self.dir.iterdir()):
            if entry.name == ".lock":
                continue
            try:
                if now - entry.stat().st_mtime > STALE_OWN_WORK_SECONDS:
                    _remove(entry)
                    removed += 1
            except OSError:
                pass
        return removed


class Maintenance:
    def __init__(
        self,
        data_root: Path,
        storage,
        state,
        work_area: Optional[WorkArea],
        retention_seconds: int,
        orphan_grace_seconds: int,
    ) -> None:
        self.data_root = data_root
        self.storage = storage
        self.state = state
        self.work_area = work_area
        self.retention_seconds = retention_seconds
        self.orphan_grace_seconds = orphan_grace_seconds

    def purge_legacy_dirs(self, now: float) -> int:
        cutoff = now - self.retention_seconds
        removed = 0
        for name in LEGACY_DIRS:
            root = self.data_root / name
            if not root.is_dir() or root.is_symlink():
                continue
            for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
                for fn in filenames:
                    p = Path(dirpath) / fn
                    try:
                        if p.lstat().st_mtime <= cutoff:
                            p.unlink()
                            removed += 1
                    except OSError:
                        pass
                for dn in dirnames:
                    try:
                        (Path(dirpath) / dn).rmdir()  # only succeeds when empty
                    except OSError:
                        pass
            try:
                root.rmdir()
            except OSError:
                pass
        return removed

    def reconcile_orphans(self, now: float) -> Dict[str, int]:
        cutoff = now - self.orphan_grace_seconds
        keys, conversion_ids, upload_ids = self.state.referenced_resources()
        objects = chunk_sets = 0
        removed_outputs = set()
        for key, mtime in self.storage.iter_objects():
            if mtime > cutoff or key in keys:
                continue
            parts = key.split("/")
            if parts[0] == "outputs" and len(parts) > 2:
                if parts[1] in conversion_ids or parts[1] in removed_outputs:
                    continue
                self.storage.delete_prefix(f"outputs/{parts[1]}")
                removed_outputs.add(parts[1])
            else:
                self.storage.delete_object(key)
            objects += 1
        for upload_id, mtime in self.storage.iter_chunk_sets():
            if mtime > cutoff or upload_id in upload_ids:
                continue
            try:
                self.storage.delete_chunks(upload_id)
                chunk_sets += 1
            except ValueError:
                pass
        self.storage.prune_empty_dirs(older_than=cutoff)
        return {"orphanObjects": objects, "orphanChunkSets": chunk_sets}

    def run(self) -> Dict[str, int]:
        now = time.time()
        stats: Dict[str, int] = {}
        for label, task in (
            ("legacyFiles", lambda: self.purge_legacy_dirs(now)),
            ("orphans", lambda: self.reconcile_orphans(now)),
            ("workEntries", lambda: self.work_area.sweep() if self.work_area else 0),
        ):
            try:
                res = task()
                if isinstance(res, dict):
                    stats.update(res)
                else:
                    stats[label] = int(res)
            except Exception as exc:  # never let one task stop the others / kill the sweeper thread
                sys.stderr.write(f"[ConvertOS] maintenance task {label} failed: {exc!r}\n")
        if any(stats.values()):
            sys.stdout.write(f"[ConvertOS] maintenance removed {stats}\n")
            sys.stdout.flush()
        return stats


