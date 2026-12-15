"""Feldolgozott levelek nyilvántartása (duplikáció-szűrés) SQLite-ban."""
import sqlite3
import threading
from datetime import datetime
from pathlib import Path


class StateStore:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS processed (
                message_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,          -- ok | error
                attempts INTEGER NOT NULL DEFAULT 0,
                subject TEXT,
                last_error TEXT,
                updated_at TEXT
            )"""
        )
        self.conn.commit()

    def should_process(self, message_id: str, max_attempts: int) -> bool:
        row = self.conn.execute(
            "SELECT status, attempts FROM processed WHERE message_id=?", (message_id,)
        ).fetchone()
        if row is None:
            return True
        status, attempts = row
        return status != "ok" and attempts < max_attempts

    def _upsert(self, message_id, status, subject, error):
        with self._lock:
            self.conn.execute(
                """INSERT INTO processed(message_id, status, attempts, subject, last_error, updated_at)
                   VALUES(?,?,1,?,?,?)
                   ON CONFLICT(message_id) DO UPDATE SET
                     status=excluded.status, attempts=attempts+1,
                     last_error=excluded.last_error, updated_at=excluded.updated_at""",
                (message_id, status, subject, error, datetime.now().isoformat(timespec="seconds")),
            )
            self.conn.commit()

    def mark_ok(self, message_id, subject=""):
        self._upsert(message_id, "ok", subject, None)

    def mark_error(self, message_id, subject, error):
        self._upsert(message_id, "error", subject, str(error)[:2000])

    def attempts(self, message_id) -> int:
        row = self.conn.execute("SELECT attempts FROM processed WHERE message_id=?", (message_id,)).fetchone()
        return row[0] if row else 0

    def recent_error(self, message_id, minutes: float) -> bool:
        """Nemrég (N percen belül) hibázott-e: ilyenkor egy ideig nem próbáljuk újra (pl. még nincs kész a felvétel)."""
        row = self.conn.execute("SELECT status, updated_at FROM processed WHERE message_id=?",
                                (message_id,)).fetchone()
        if not row or row[0] != "error" or not row[1]:
            return False
        try:
            return (datetime.now() - datetime.fromisoformat(row[1])).total_seconds() < minutes * 60
        except ValueError:
            return False
