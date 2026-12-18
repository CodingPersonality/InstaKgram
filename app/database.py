"""SQLite persistence for queued Reels, settings, and activity logs."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import AppConfig, DB_PATH


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thread-safe lightweight SQLite wrapper."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS videos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT UNIQUE NOT NULL,
                    file_name TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    file_fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    caption TEXT DEFAULT '',
                    hashtags TEXT DEFAULT '',
                    full_caption TEXT DEFAULT '',
                    ig_container_id TEXT DEFAULT '',
                    ig_media_id TEXT DEFAULT '',
                    error_message TEXT DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    published_at TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
                CREATE INDEX IF NOT EXISTS idx_videos_published_at ON videos(published_at);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS activity_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    video_id INTEGER,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(video_id) REFERENCES videos(id) ON DELETE SET NULL
                );
                """
            )

    def load_config(self) -> AppConfig:
        """Load AppConfig merged with persisted SQLite settings."""
        defaults = AppConfig().model_dump()
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for row in rows:
            key = row["key"]
            if key in defaults:
                try:
                    defaults[key] = json.loads(row["value"])
                except json.JSONDecodeError:
                    defaults[key] = row["value"]
        if defaults.get("gemini_model") == "gemini-2.5-flash":
            defaults["gemini_model"] = "gemini-3.5-flash-lite"
        return AppConfig(**defaults)

    def save_config(self, config: AppConfig) -> AppConfig:
        """Persist AppConfig fields into SQLite."""
        data = config.model_dump()
        with self.connect() as conn:
            for key, value in data.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, json.dumps(value)),
                )
        return self.load_config()

    def add_log(self, level: str, message: str, video_id: int | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO activity_logs (level, message, video_id, created_at) VALUES (?, ?, ?, ?)",
                (level.upper(), message, video_id, utc_now_iso()),
            )

    def list_logs(self, limit: int = 80) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, level, message, video_id, created_at FROM activity_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_scanned_video(
        self, file_path: str, file_name: str, file_size: int, file_fingerprint: str
    ) -> tuple[bool, int]:
        """Insert a video if its path or already-published fingerprint is not tracked."""
        now = utc_now_iso()
        with self.connect() as conn:
            existing_path = conn.execute(
                "SELECT id FROM videos WHERE file_path = ?", (file_path,)
            ).fetchone()
            if existing_path:
                return False, int(existing_path["id"])

            already_published = conn.execute(
                "SELECT id FROM videos WHERE file_fingerprint = ? AND status = 'published'",
                (file_fingerprint,),
            ).fetchone()
            if already_published:
                return False, int(already_published["id"])

            cur = conn.execute(
                """
                INSERT INTO videos (
                    file_path, file_name, file_size, file_fingerprint, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (file_path, file_name, file_size, file_fingerprint, now, now),
            )
            return True, int(cur.lastrowid)

    def list_videos(self, status: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM videos WHERE status = ? ORDER BY id ASC", (status,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM videos ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def get_video(self, video_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        return dict(row) if row else None

    def get_next_pending_video(self) -> dict[str, Any] | None:
        """Return the next video ready for captioning or uploading."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM videos
                WHERE status IN ('ready', 'queued')
                ORDER BY CASE status WHEN 'ready' THEN 0 ELSE 1 END, id ASC
                LIMIT 1
                """
            ).fetchone()
        return dict(row) if row else None

    def update_video(self, video_id: int, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_video(video_id)
        fields["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [video_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE videos SET {assignments} WHERE id = ?", values)
        return self.get_video(video_id)

    def delete_video(self, video_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM videos WHERE id = ?", (video_id,))
        return cur.rowcount > 0

    def retry_all_failed(self) -> int:
        """Reset all failed videos back to ready/queued."""
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE videos
                SET status = CASE WHEN full_caption != '' THEN 'ready' ELSE 'queued' END,
                    error_message = '',
                    updated_at = ?
                WHERE status = 'failed'
                """,
                (now,),
            )
        return cur.rowcount

    def reset_stuck_jobs(self) -> int:
        """Reset jobs left in generating/uploading if the server restarted mid-flight."""
        now = utc_now_iso()
        with self.connect() as conn:
            cur1 = conn.execute(
                "UPDATE videos SET status = 'queued', updated_at = ? WHERE status = 'generating'",
                (now,),
            )
            cur2 = conn.execute(
                """
                UPDATE videos
                SET status = CASE WHEN full_caption != '' THEN 'ready' ELSE 'queued' END,
                    updated_at = ?
                WHERE status = 'uploading'
                """,
                (now,),
            )
        return cur1.rowcount + cur2.rowcount

    def count_published_last_24h(self) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM videos WHERE status = 'published' AND published_at >= ?",
                (cutoff,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def last_published_at(self) -> datetime | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT published_at FROM videos WHERE status = 'published' AND published_at != '' ORDER BY published_at DESC LIMIT 1"
            ).fetchone()
        if not row or not row["published_at"]:
            return None
        return datetime.fromisoformat(row["published_at"])

    def status_counts(self) -> dict[str, int]:
        counts = {
            "queued": 0,
            "generating": 0,
            "ready": 0,
            "uploading": 0,
            "published": 0,
            "failed": 0,
            "skipped": 0,
        }
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM videos GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[row["status"]] = int(row["cnt"])
        counts["total"] = sum(counts.values())
        return counts
