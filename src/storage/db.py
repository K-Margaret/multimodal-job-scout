import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional


class StateDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    external_post_id TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    is_acting_offer INTEGER NOT NULL DEFAULT 0,
                    is_relevant INTEGER NOT NULL DEFAULT 0,
                    relevance_score INTEGER NOT NULL DEFAULT 0,
                    decision_reason TEXT,
                    processed_at TEXT NOT NULL,
                    UNIQUE(platform, external_post_id)
                );

                CREATE TABLE IF NOT EXISTS deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    external_post_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    sent_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    posts_seen INTEGER NOT NULL DEFAULT 0,
                    alerts_sent INTEGER NOT NULL DEFAULT 0,
                    notes TEXT
                );
                """
            )

    def has_seen_post(self, platform: str, external_post_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM posts WHERE platform = ? AND external_post_id = ? LIMIT 1",
                (platform, external_post_id),
            ).fetchone()
            return row is not None

    def record_post(
        self,
        platform: str,
        external_post_id: str,
        group_name: str,
        post_url: str,
        is_acting_offer: bool,
        is_relevant: bool,
        relevance_score: int,
        decision_reason: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO posts (
                    platform, external_post_id, group_name, post_url,
                    is_acting_offer, is_relevant, relevance_score, decision_reason, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    platform,
                    external_post_id,
                    group_name,
                    post_url,
                    int(is_acting_offer),
                    int(is_relevant),
                    relevance_score,
                    decision_reason,
                    now,
                ),
            )

    def record_delivery(
        self,
        platform: str,
        external_post_id: str,
        channel: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO deliveries (
                    platform, external_post_id, channel, status, error_message, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (platform, external_post_id, channel, status, error_message, now),
            )

    def start_run(self) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (started_at, status) VALUES (?, ?)",
                (now, "running"),
            )
            return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        status: str,
        posts_seen: int = 0,
        alerts_sent: int = 0,
        notes: Optional[str] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE runs
                SET finished_at = ?, status = ?, posts_seen = ?, alerts_sent = ?, notes = ?
                WHERE id = ?
                """,
                (now, status, posts_seen, alerts_sent, notes, run_id),
            )

    def is_within_cooldown(self, cooldown_hours: float = 20.0) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT finished_at FROM runs
                WHERE status = 'success' AND finished_at IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        if not row or not row["finished_at"]:
            return False

        last_finished = datetime.fromisoformat(row["finished_at"])
        if last_finished.tzinfo is None:
            last_finished = last_finished.replace(tzinfo=timezone.utc)

        elapsed = datetime.now(timezone.utc) - last_finished
        return elapsed < timedelta(hours=cooldown_hours)

    def cleanup_older_than(self, days: int = 60) -> dict[str, int]:
        """Remove historical database rows older than `days` days."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            cur_runs = conn.execute("DELETE FROM runs WHERE started_at < ?", (cutoff,))
            cur_deliveries = conn.execute("DELETE FROM deliveries WHERE sent_at < ?", (cutoff,))
            cur_posts = conn.execute("DELETE FROM posts WHERE processed_at < ?", (cutoff,))
        return {
            "runs_deleted": cur_runs.rowcount or 0,
            "deliveries_deleted": cur_deliveries.rowcount or 0,
            "posts_deleted": cur_posts.rowcount or 0,
        }