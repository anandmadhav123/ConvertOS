"""Privacy-First User, Section & Operation Analytics Engine for ConvertOS.

Tracks without PII (no raw IPs, no filenames, no image contents):
  - Unique Visitors (DAU / WAU / MAU / Active 15m) via HMAC-hashed session IDs
  - Portal & Section Views (converter, studio, studio tabs, passport, compare_modal)
  - Operations & Outcomes (upload, convert by format/KB, passport by country/spec,
    studio tools, batch compose, download start/pause/resume/complete, batch zip)

Stores durably in PostgreSQL when ANALYTICS_DATABASE_URL (or DATABASE_URL) is
configured so analytics survive ephemeral container restarts/sleeps on Render Free Tier,
or falls back cleanly to SQLite (WAL) alongside state_store. Optionally mirrors events
non-blockingly to PostHog Cloud (POSTHOG_API_KEY) using stdlib urllib.
"""

import csv
import hashlib
import hmac
import io
import json
import os
import queue
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]

ALLOWED_EVENT_TYPES = frozenset(
    {
        "portal_visit",
        "section_view",
        "upload_start",
        "upload_pause",
        "upload_resume",
        "upload_complete",
        "upload_error",
        "convert",
        "passport_process",
        "studio_process",
        "batch_compose",
        "batch_zip",
        "verify_photo",
        "download_start",
        "download_pause",
        "download_resume",
        "download_complete",
        "compare_open",
        "sample_load",
    }
)

ALLOWED_SECTIONS = frozenset(
    {
        "converter",
        "studio",
        "studio:crop",
        "studio:style",
        "studio:privacy",
        "studio:info",
        "passport",
        "verify",
        "compare_modal",
        "portal",
    }
)


def _clean_str(val: Any, max_len: int = 64) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    return s[:max_len]


def _resolve_pg_dsn(explicit_dsn: Optional[str] = None) -> str:
    """Return normalized postgresql:// DSN if configured, else empty string."""
    raw = (
        explicit_dsn
        if explicit_dsn is not None
        else (os.environ.get("ANALYTICS_DATABASE_URL") or os.environ.get("DATABASE_URL") or "")
    ).strip()
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    return raw if raw.startswith("postgresql://") else ""


class PostHogForwarder:
    """Optional zero-dependency non-blocking PostHog Cloud event forwarder."""

    def __init__(self, api_key: str, host: str = "https://us.i.posthog.com") -> None:
        self.api_key = api_key.strip()
        self.host = host.rstrip("/")
        self._q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=2000)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        if self.api_key:
            self._thread = threading.Thread(target=self._worker, name="ConvertOS-PostHog", daemon=True)
            self._thread.start()

    def enqueue(self, visitor_id: str, event_name: str, props: Dict[str, Any]) -> None:
        if not self.api_key:
            return
        try:
            self._q.put_nowait(
                {
                    "api_key": self.api_key,
                    "event": f"convertos_{event_name}",
                    "distinct_id": visitor_id,
                    "properties": props,
                }
            )
        except queue.Full:
            pass

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=2.0)
            except queue.Empty:
                continue
            try:
                req = urllib.request.Request(
                    f"{self.host}/capture/",
                    data=json.dumps(item).encode("utf-8"),
                    headers={"Content-Type": "application/json", "User-Agent": "ConvertOS-Analytics/1.0"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5):
                    pass
            except Exception:
                pass

    def stop(self) -> None:
        self._stop.set()


class AnalyticsStore:
    """Thread-safe analytics repository backed by PostgreSQL (persistent) or SQLite (local)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        lock: threading.RLock,
        hash_secret: bytes,
        dsn: Optional[str] = None,
    ) -> None:
        self.conn = conn
        self._secret = hash_secret
        self._pg_dsn = _resolve_pg_dsn(dsn)
        self._pg_conn: Any = None
        self._pg_queue: Optional["queue.Queue[Tuple[Any, ...]]"] = None
        self._pg_stop = threading.Event()
        self._pg_thread: Optional[threading.Thread] = None
        self._pg_idle_cond = threading.Condition()
        if self._pg_dsn:
            if psycopg is None:
                raise RuntimeError("PostgreSQL analytics URL is set, but psycopg[binary] is not installed.")
            self.backend = "postgresql"
            self.lock = threading.RLock()
        else:
            self.backend = "sqlite"
            self.lock = lock

        self._init_schema()
        if self.backend == "postgresql":
            self._pg_queue = queue.Queue(maxsize=4000)
            self._pg_thread = threading.Thread(
                target=self._pg_writer_loop, name="ConvertOS-PgAnalytics", daemon=True
            )
            self._pg_thread.start()
        self.posthog = PostHogForwarder(
            api_key=os.environ.get("POSTHOG_API_KEY", ""),
            host=os.environ.get("POSTHOG_HOST", "https://us.i.posthog.com"),
        )

    def _ensure_pg_conn(self) -> Any:
        if self._pg_conn is not None and not getattr(self._pg_conn, "closed", False):
            return self._pg_conn
        assert psycopg is not None
        self._pg_conn = psycopg.connect(
            self._pg_dsn,
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=6,
        )
        return self._pg_conn

    def _reset_pg_conn(self) -> None:
        if self._pg_conn is not None:
            try:
                self._pg_conn.close()
            except Exception:
                pass
            self._pg_conn = None

    _INSERT_SQL = """
        INSERT INTO analytics_events (
            visitor_id, event_type, section, operation,
            target_format, country_code, status, duration_ms,
            meta_json, day_utc, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    def _pg_writer_loop(self) -> None:
        """Drain queued analytics events to PostgreSQL in batches without blocking HTTP threads."""
        assert self._pg_queue is not None
        while not self._pg_stop.is_set() or not self._pg_queue.empty():
            try:
                first = self._pg_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            batch = [first]
            while len(batch) < 32:
                try:
                    batch.append(self._pg_queue.get_nowait())
                except queue.Empty:
                    break
            try:
                self._execute_batch_pg(batch)
            except Exception:
                pass
            finally:
                for _ in batch:
                    self._pg_queue.task_done()
                if self._pg_queue.empty():
                    with self._pg_idle_cond:
                        self._pg_idle_cond.notify_all()

    def _execute_batch_pg(self, rows: List[Tuple[Any, ...]]) -> None:
        adapted = self._INSERT_SQL.replace("?", "%s")
        pg_errors = (psycopg.OperationalError, psycopg.InterfaceError)  # type: ignore[union-attr]
        with self.lock:
            for attempt in range(2):
                try:
                    pg = self._ensure_pg_conn()
                    with pg.cursor() as cur:
                        for row in rows:
                            cur.execute(adapted, row)
                    return
                except pg_errors:
                    self._reset_pg_conn()
                    if attempt == 1:
                        raise

    def _flush_pg(self, timeout: float = 2.5) -> None:
        if self._pg_queue is None:
            return
        deadline = time.monotonic() + timeout
        with self._pg_idle_cond:
            while self._pg_queue.unfinished_tasks > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._pg_idle_cond.wait(timeout=min(0.05, rem))

    def _execute(self, sql: str, params: Tuple[Any, ...] = (), *, fetch: str = "none") -> Any:
        """Run SQL uniformly on SQLite or PostgreSQL, reconnecting once if serverless Postgres drops idle TCP."""
        with self.lock:
            if self.backend == "sqlite":
                cur = self.conn.execute(sql, params)
                if fetch == "one":
                    return cur.fetchone()
                if fetch == "all":
                    return cur.fetchall()
                self.conn.commit()
                return None

            adapted = sql.replace("?", "%s")
            pg_errors = (psycopg.OperationalError, psycopg.InterfaceError)  # type: ignore[union-attr]
            for attempt in range(2):
                try:
                    pg = self._ensure_pg_conn()
                    with pg.cursor() as cur:
                        cur.execute(adapted, params)
                        if fetch == "one":
                            return cur.fetchone()
                        if fetch == "all":
                            return cur.fetchall()
                        return None
                except pg_errors:
                    self._reset_pg_conn()
                    if attempt == 1:
                        raise
        return None

    def _scalar(self, sql: str, params: Tuple[Any, ...] = ()) -> Any:
        row = self._execute(sql, params, fetch="one")
        return row["val"] if row is not None else 0

    def _init_schema(self) -> None:
        id_col = "BIGSERIAL PRIMARY KEY" if self.backend == "postgresql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
        ts_type = "DOUBLE PRECISION" if self.backend == "postgresql" else "REAL"
        self._execute(
            f"""
            CREATE TABLE IF NOT EXISTS analytics_events (
                id {id_col},
                visitor_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                section TEXT NOT NULL DEFAULT 'portal',
                operation TEXT NOT NULL DEFAULT '',
                target_format TEXT NOT NULL DEFAULT '',
                country_code TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ok',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                meta_json TEXT NOT NULL DEFAULT '{{}}',
                day_utc TEXT NOT NULL,
                created_at {ts_type} NOT NULL
            );
            """
        )
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_ae_created ON analytics_events(created_at);",
            "CREATE INDEX IF NOT EXISTS idx_ae_day ON analytics_events(day_utc);",
            "CREATE INDEX IF NOT EXISTS idx_ae_visitor ON analytics_events(visitor_id);",
            "CREATE INDEX IF NOT EXISTS idx_ae_event ON analytics_events(event_type);",
        ):
            self._execute(idx_sql)

    def hash_visitor(self, sid: Optional[str], fallback_ip: str = "unknown") -> str:
        raw = sid if sid else f"ip:{fallback_ip}"
        return hmac.new(self._secret, raw.encode("utf-8"), hashlib.sha256).hexdigest()[:16]

    def record_event(
        self,
        visitor_id: str,
        event_type: str,
        section: str = "portal",
        operation: str = "",
        target_format: str = "",
        country_code: str = "",
        status: str = "ok",
        duration_ms: int = 0,
        meta: Optional[Dict[str, Any]] = None,
        now: Optional[float] = None,
    ) -> bool:
        ev = _clean_str(event_type, 40)
        if ev not in ALLOWED_EVENT_TYPES:
            return False

        sec = _clean_str(section, 40) or "portal"
        if sec not in ALLOWED_SECTIONS:
            sec = "portal"

        op = _clean_str(operation, 64)
        fmt = _clean_str(target_format, 24).lower()
        cc = _clean_str(country_code, 16).upper()
        st = "error" if status == "error" else "ok"
        dur = max(0, min(600_000, int(duration_ms or 0)))

        safe_meta: Dict[str, Any] = {}
        if isinstance(meta, dict):
            for k, v in list(meta.items())[:12]:
                ks = _clean_str(k, 32)
                if ks and isinstance(v, (str, int, float, bool)):
                    safe_meta[ks] = _clean_str(v, 80) if isinstance(v, str) else v

        ts = now if now is not None else time.time()
        day_utc = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        meta_str = json.dumps(safe_meta, separators=(",", ":"))

        row_params = (visitor_id, ev, sec, op, fmt, cc, st, dur, meta_str, day_utc, ts)
        if self._pg_queue is not None:
            try:
                self._pg_queue.put_nowait(row_params)
            except queue.Full:
                pass
        else:
            self._execute(self._INSERT_SQL, row_params)

        self.posthog.enqueue(
            visitor_id,
            ev,
            {
                "section": sec,
                "operation": op,
                "target_format": fmt,
                "country_code": cc,
                "status": st,
                "duration_ms": dur,
                **safe_meta,
            },
        )
        return True

    def get_summary(self, days: int = 30, now: Optional[float] = None) -> Dict[str, Any]:
        self._flush_pg()
        days = max(1, min(365, int(days)))
        ts = now if now is not None else time.time()
        since_ts = ts - days * 86400
        today_utc = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        week_since = ts - 7 * 86400
        active_since = ts - 15 * 60

        with self.lock:
            unique_users_window = self._scalar(
                "SELECT COUNT(DISTINCT visitor_id) AS val FROM analytics_events WHERE created_at >= ?",
                (since_ts,),
            )
            unique_users_all = self._scalar(
                "SELECT COUNT(DISTINCT visitor_id) AS val FROM analytics_events"
            )
            dau_today = self._scalar(
                "SELECT COUNT(DISTINCT visitor_id) AS val FROM analytics_events WHERE day_utc = ?",
                (today_utc,),
            )
            wau_7d = self._scalar(
                "SELECT COUNT(DISTINCT visitor_id) AS val FROM analytics_events WHERE created_at >= ?",
                (week_since,),
            )
            active_now_15m = self._scalar(
                "SELECT COUNT(DISTINCT visitor_id) AS val FROM analytics_events WHERE created_at >= ?",
                (active_since,),
            )
            total_visits = self._scalar(
                "SELECT COUNT(*) AS val FROM analytics_events WHERE event_type = 'portal_visit' AND created_at >= ?",
                (since_ts,),
            )
            total_events = self._scalar(
                "SELECT COUNT(*) AS val FROM analytics_events WHERE created_at >= ?",
                (since_ts,),
            )
            returning_users = self._scalar(
                """
                SELECT COUNT(*) AS val FROM (
                    SELECT visitor_id FROM analytics_events
                    WHERE created_at >= ?
                    GROUP BY visitor_id
                    HAVING COUNT(DISTINCT day_utc) > 1
                ) AS ret_sub
                """,
                (since_ts,),
            )

            op_rows = self._execute(
                """
                SELECT event_type,
                       COUNT(*) AS total_count,
                       COUNT(DISTINCT visitor_id) AS unique_users,
                       SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_count,
                       AVG(CASE WHEN duration_ms > 0 THEN duration_ms END) AS avg_ms
                FROM analytics_events
                WHERE created_at >= ?
                  AND event_type NOT IN ('portal_visit', 'section_view')
                GROUP BY event_type
                ORDER BY total_count DESC
                """,
                (since_ts,),
                fetch="all",
            )
            operations = [
                {
                    "eventType": r["event_type"],
                    "count": int(r["total_count"]),
                    "uniqueUsers": int(r["unique_users"]),
                    "errors": int(r["error_count"] or 0),
                    "avgMs": round(float(r["avg_ms"] or 0.0), 1),
                }
                for r in op_rows
            ]

            named_op_rows = self._execute(
                """
                SELECT operation, event_type,
                       COUNT(*) AS total_count,
                       COUNT(DISTINCT visitor_id) AS unique_users
                FROM analytics_events
                WHERE created_at >= ? AND operation != ''
                GROUP BY operation, event_type
                ORDER BY total_count DESC
                LIMIT 25
                """,
                (since_ts,),
                fetch="all",
            )
            top_operations = [
                {
                    "operation": r["operation"],
                    "eventType": r["event_type"],
                    "count": int(r["total_count"]),
                    "uniqueUsers": int(r["unique_users"]),
                }
                for r in named_op_rows
            ]

            sec_rows = self._execute(
                """
                SELECT section,
                       COUNT(*) AS views,
                       COUNT(DISTINCT visitor_id) AS unique_users
                FROM analytics_events
                WHERE created_at >= ? AND event_type = 'section_view'
                GROUP BY section
                ORDER BY unique_users DESC, views DESC
                """,
                (since_ts,),
                fetch="all",
            )
            sections = [
                {
                    "section": r["section"],
                    "views": int(r["views"]),
                    "uniqueUsers": int(r["unique_users"]),
                }
                for r in sec_rows
            ]

            fmt_rows = self._execute(
                """
                SELECT target_format,
                       COUNT(*) AS total_count,
                       COUNT(DISTINCT visitor_id) AS unique_users
                FROM analytics_events
                WHERE created_at >= ? AND target_format != ''
                GROUP BY target_format
                ORDER BY total_count DESC
                """,
                (since_ts,),
                fetch="all",
            )
            formats = [
                {
                    "format": r["target_format"],
                    "count": int(r["total_count"]),
                    "uniqueUsers": int(r["unique_users"]),
                }
                for r in fmt_rows
            ]

            country_rows = self._execute(
                """
                SELECT country_code,
                       COUNT(*) AS total_count,
                       COUNT(DISTINCT visitor_id) AS unique_users
                FROM analytics_events
                WHERE created_at >= ? AND country_code != ''
                GROUP BY country_code
                ORDER BY total_count DESC
                """,
                (since_ts,),
                fetch="all",
            )
            passport_countries = [
                {
                    "country": r["country_code"],
                    "count": int(r["total_count"]),
                    "uniqueUsers": int(r["unique_users"]),
                }
                for r in country_rows
            ]

            funnel_stages = [
                ("Visited Portal", "event_type = 'portal_visit'"),
                ("Uploaded Image", "event_type IN ('upload_start', 'upload_complete')"),
                ("Upload Completed", "event_type = 'upload_complete'"),
                ("Ran Processing", "event_type IN ('convert', 'passport_process', 'studio_process', 'batch_compose')"),
                ("Downloaded Output", "event_type IN ('download_start', 'download_complete', 'batch_zip')"),
            ]
            funnel = []
            for label, cond in funnel_stages:
                u_cnt = self._scalar(
                    f"SELECT COUNT(DISTINCT visitor_id) AS val FROM analytics_events WHERE created_at >= ? AND {cond}",
                    (since_ts,),
                )
                funnel.append({"stage": label, "uniqueUsers": int(u_cnt)})

            day_rows = self._execute(
                """
                SELECT day_utc,
                       COUNT(DISTINCT visitor_id) AS dau,
                       SUM(CASE WHEN event_type = 'portal_visit' THEN 1 ELSE 0 END) AS visits,
                       SUM(CASE WHEN event_type IN ('convert', 'passport_process', 'studio_process', 'batch_compose') THEN 1 ELSE 0 END) AS jobs,
                       SUM(CASE WHEN event_type IN ('download_complete', 'download_start', 'batch_zip') THEN 1 ELSE 0 END) AS downloads
                FROM analytics_events
                WHERE created_at >= ?
                GROUP BY day_utc
                ORDER BY day_utc ASC
                """,
                (since_ts,),
                fetch="all",
            )
            daily_trend = [
                {
                    "date": r["day_utc"],
                    "uniqueUsers": int(r["dau"]),
                    "visits": int(r["visits"] or 0),
                    "operations": int(r["jobs"] or 0),
                    "downloads": int(r["downloads"] or 0),
                }
                for r in day_rows
            ]

            recent_rows = self._execute(
                """
                SELECT visitor_id, event_type, section, operation, target_format, country_code, status, duration_ms, created_at
                FROM analytics_events
                ORDER BY id DESC
                LIMIT 20
                """,
                fetch="all",
            )
            recent_events = [
                {
                    "visitor": r["visitor_id"][:8],
                    "eventType": r["event_type"],
                    "section": r["section"],
                    "operation": r["operation"],
                    "format": r["target_format"],
                    "country": r["country_code"],
                    "status": r["status"],
                    "durationMs": int(r["duration_ms"]),
                    "timestamp": float(r["created_at"]),
                }
                for r in recent_rows
            ]

            q_rows = self._execute(
                """
                SELECT event_type, meta_json
                FROM analytics_events
                WHERE created_at >= ?
                  AND event_type IN ('convert', 'passport_process', 'studio_process', 'batch_compose', 'verify_photo')
                """,
                (since_ts,),
                fetch="all",
            )
            total_verified_outputs = 0
            passed_outputs = 0
            advisory_outputs = 0
            verify_checks = 0
            verify_passed = 0
            for qr in q_rows:
                try:
                    m = json.loads(qr["meta_json"] or "{}")
                except Exception:
                    m = {}
                if qr["event_type"] == "verify_photo":
                    verify_checks += 1
                    if m.get("verifiedOk"):
                        verify_passed += 1
                elif "verifiedOk" in m:
                    total_verified_outputs += 1
                    if m.get("verifiedOk"):
                        passed_outputs += 1
                    if int(m.get("advisoryCount") or 0) > 0:
                        advisory_outputs += 1

        return {
            "windowDays": days,
            "analyticsBackend": self.backend,
            "analyticsPersistent": (self.backend == "postgresql") or (not os.environ.get("RENDER")),
            "posthogEnabled": bool(self.posthog.api_key),
            "users": {
                "uniqueWindow": int(unique_users_window),
                "uniqueAllTime": int(unique_users_all),
                "dauToday": int(dau_today),
                "wau7d": int(wau_7d),
                "activeNow15m": int(active_now_15m),
                "returningUsers": int(returning_users),
                "newUsers": max(0, int(unique_users_window) - int(returning_users)),
                "totalVisits": int(total_visits),
                "totalEvents": int(total_events),
            },
            "quality": {
                "totalVerifiedOutputs": total_verified_outputs,
                "passedOutputs": passed_outputs,
                "passRatePct": round((passed_outputs / total_verified_outputs) * 100, 1) if total_verified_outputs else 100.0,
                "advisoryOutputs": advisory_outputs,
                "verifyToolChecks": verify_checks,
                "verifyToolPassed": verify_passed,
            },
            "funnel": funnel,
            "sections": sections,
            "operations": operations,
            "topOperations": top_operations,
            "formats": formats,
            "passportCountries": passport_countries,
            "dailyTrend": daily_trend,
            "recentEvents": recent_events,
        }

    def export_csv(self, days: int = 30) -> str:
        self._flush_pg()
        since_ts = time.time() - max(1, min(365, int(days))) * 86400
        rows = self._execute(
            """
            SELECT id, visitor_id, event_type, section, operation, target_format,
                   country_code, status, duration_ms, day_utc, created_at
            FROM analytics_events
            WHERE created_at >= ?
            ORDER BY id DESC
            """,
            (since_ts,),
            fetch="all",
        )

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "visitor_hash",
                "event_type",
                "section",
                "operation",
                "target_format",
                "country_code",
                "status",
                "duration_ms",
                "day_utc",
                "created_at_iso",
            ]
        )
        for r in rows:
            iso = datetime.fromtimestamp(float(r["created_at"]), tz=timezone.utc).isoformat()
            writer.writerow(
                [
                    r["id"],
                    r["visitor_id"],
                    r["event_type"],
                    r["section"],
                    r["operation"],
                    r["target_format"],
                    r["country_code"],
                    r["status"],
                    r["duration_ms"],
                    r["day_utc"],
                    iso,
                ]
            )
        return buf.getvalue()

    def close(self) -> None:
        self.posthog.stop()
        self._pg_stop.set()
        self._flush_pg(timeout=2.0)
        if self._pg_thread is not None and self._pg_thread.is_alive():
            self._pg_thread.join(timeout=1.5)
        with self.lock:
            self._reset_pg_conn()
