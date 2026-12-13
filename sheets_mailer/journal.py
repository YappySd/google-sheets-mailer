"""Локальный журнал отправок в SQLite.

Нужен для двух вещей:
1. лимит в день считается по факту отправок, даже если запусков было несколько;
2. если письмо ушло, а записать статус в таблицу не вышло (сеть, квота),
   при следующем запуске письмо не уйдёт второй раз.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sends (
    id INTEGER PRIMARY KEY,
    campaign TEXT NOT NULL,
    sender TEXT NOT NULL,
    email TEXT NOT NULL,
    message_id TEXT NOT NULL,
    day TEXT NOT NULL,
    sent_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS sends_once ON sends(campaign, email);
CREATE INDEX IF NOT EXISTS sends_day ON sends(sender, day);
"""


class Journal:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)

    def sent_today(self, sender: str, day: date) -> int:
        cur = self.db.execute(
            "SELECT COUNT(*) FROM sends WHERE sender = ? AND day = ?",
            (sender.lower(), day.isoformat()),
        )
        return cur.fetchone()[0]

    def find(self, campaign: str, email: str) -> tuple[str, str] | None:
        cur = self.db.execute(
            "SELECT message_id, sent_at FROM sends WHERE campaign = ? AND email = ?",
            (campaign, email.lower()),
        )
        row = cur.fetchone()
        return (row[0], row[1]) if row else None

    def record(self, campaign: str, sender: str, email: str, message_id: str, when: datetime):
        self.db.execute(
            "INSERT OR IGNORE INTO sends(campaign, sender, email, message_id, day, sent_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                campaign,
                sender.lower(),
                email.lower(),
                message_id,
                when.date().isoformat(),
                when.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        self.db.commit()

    def close(self):
        self.db.close()
