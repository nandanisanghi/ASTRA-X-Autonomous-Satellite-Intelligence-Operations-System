"""Mission history: persistent event log (SQLite)."""
from __future__ import annotations

import os
import sqlite3


class History:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS events (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   session TEXT, wall TEXT, sim_t REAL, kind TEXT, level TEXT,
                   subsystem TEXT, message TEXT)"""
        )
        self.db.commit()

    def add(self, session: str, ev: dict) -> None:
        self.db.execute(
            "INSERT INTO events (session, wall, sim_t, kind, level, subsystem, message) VALUES (?,?,?,?,?,?,?)",
            (session, ev["wall"], ev["t"], ev["kind"], ev["level"], ev.get("subsystem"), ev["message"]),
        )
        self.db.commit()

    def query(self, limit: int = 500, session: str | None = None, kind: str | None = None) -> list[dict]:
        sql, args = "SELECT id, session, wall, sim_t, kind, level, subsystem, message FROM events", []
        cond = []
        if session:
            cond.append("session = ?"); args.append(session)
        if kind:
            cond.append("kind = ?"); args.append(kind)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        cols = ["id", "session", "wall", "t", "kind", "level", "subsystem", "message"]
        return [dict(zip(cols, r)) for r in self.db.execute(sql, args).fetchall()]

    def sessions(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT session, MIN(wall), MAX(wall), COUNT(*) FROM events GROUP BY session ORDER BY MIN(id) DESC LIMIT 20"
        ).fetchall()
        return [{"session": r[0], "start": r[1], "end": r[2], "events": r[3]} for r in rows]
