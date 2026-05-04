"""SQLite persistence for group chat IDs."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Iterable

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ChatStorage:
    """Stores Telegram group/supergroup chat IDs and metadata."""

    def __init__(self, database_path: str) -> None:
        self._path = database_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT,
                    chat_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()
        logger.info("SQLite database initialized at %s", self._path)

    def add_chat(self, chat_id: int, title: str | None, chat_type: str) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chats (chat_id, title, chat_type, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    chat_type = excluded.chat_type,
                    updated_at = excluded.updated_at
                """,
                (chat_id, title, chat_type, now, now),
            )
            conn.commit()
        logger.info("Stored chat_id=%s type=%s", chat_id, chat_type)

    def remove_chat(self, chat_id: int) -> None:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM chats WHERE chat_id = ?", (chat_id,))
            conn.commit()
            if cur.rowcount:
                logger.info("Removed chat_id=%s from storage", chat_id)

    def list_chats(self) -> list[int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT chat_id FROM chats ORDER BY chat_id").fetchall()
        return [int(r["chat_id"]) for r in rows]

    def count_chats(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM chats").fetchone()
        return int(row["c"]) if row else 0

    def iter_chat_ids(self) -> Iterable[int]:
        return iter(self.list_chats())
