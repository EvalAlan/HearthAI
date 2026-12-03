"""Match history in SQLite (~/.local/share/hearthai/hearthai.db): games, the decks you queued with, and
reviews. Personal data stays on this machine."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from . import modes
from .paths import DATA

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE,              -- session folder + game start time
    started REAL, ended REAL,
    game_type TEXT, format TEXT,
    my_class TEXT, my_hero TEXT, opp_class TEXT, opp_hero TEXT, opp_name TEXT, opp_ai INTEGER,
    deck_name TEXT, deck_code TEXT, deck_id INTEGER,
    first INTEGER,                -- 1 if I went first
    result TEXT,                  -- WON, LOST, TIED
    turns INTEGER,
    mulligan TEXT,                -- json {offered: [...], kept: [...]}
    my_played TEXT, opp_played TEXT,   -- json [{turn, name, card_id}]
    rank TEXT
);
CREATE TABLE IF NOT EXISTS decks (
    deck_id INTEGER PRIMARY KEY, name TEXT, code TEXT, updated REAL
);
CREATE TABLE IF NOT EXISTS reports (
    key TEXT PRIMARY KEY, kind TEXT, created REAL, text TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else DATA / "hearthai.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(games)")}
        for col, typ in (("timeline", "TEXT"), ("health", "TEXT"), ("opp_archetype", "TEXT"), ("duration", "INTEGER"),
                         ("advice", "TEXT"), ("conceded", "TEXT"), ("session", "TEXT"), ("final", "TEXT")):
            if col not in have:
                self.db.execute(f"ALTER TABLE games ADD COLUMN {col} {typ}")
        self.db.commit()

    def save_game(self, row: dict) -> None:
        cols = ["key", "started", "ended", "game_type", "format", "my_class", "my_hero", "opp_class", "opp_hero",
                "opp_name", "opp_ai", "deck_name", "deck_code", "deck_id", "first", "result", "turns", "mulligan",
                "my_played", "opp_played", "rank", "timeline", "health", "opp_archetype", "duration", "advice",
                "conceded", "session", "final"]
        vals = [json.dumps(row[c]) if isinstance(row.get(c), (list, dict)) else row.get(c) for c in cols]
        with self.lock:
            self.db.execute(f"INSERT INTO games ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
                            f"ON CONFLICT(key) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols[1:])}", vals)
            self.db.commit()

    def delete_game(self, key: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM games WHERE key=?", (key,))
            self.db.commit()

    def save_deck(self, deck_id: int, name: str, code: str) -> None:
        with self.lock:
            self.db.execute("INSERT INTO decks VALUES (?,?,?,?) ON CONFLICT(deck_id) DO UPDATE SET "
                            "name=excluded.name, code=excluded.code, updated=excluded.updated",
                            (deck_id, name, code, time.time()))
            self.db.commit()

    def decks(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM decks ORDER BY updated DESC, name")]

    def games(self, limit: int = 500) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM games ORDER BY started DESC LIMIT ?", (limit,))]
        for r in rows:
            r["mode"] = modes.label(r.get("game_type"), r.get("format"))
            for c in ("mulligan", "my_played", "opp_played", "timeline", "health", "advice", "final"):
                try:
                    r[c] = json.loads(r[c]) if r.get(c) else None
                except ValueError:
                    pass
        return rows

    def game(self, key: str) -> dict | None:
        return next((g for g in self.games(5000) if g["key"] == key), None)

    def report(self, key: str) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT text FROM reports WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def save_report(self, key: str, kind: str, text: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?,?)", (key, kind, time.time(), text))
            self.db.commit()

    def get(self, k: str, default=None):
        with self.lock:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def put(self, k: str, v) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v)))
            self.db.commit()

    def stats(self) -> dict:
        g = [x for x in self.games(5000) if x.get("result") in ("WON", "LOST", "TIED")]
        def rec(rows):
            w = sum(1 for r in rows if r["result"] == "WON")
            l = sum(1 for r in rows if r["result"] == "LOST")
            return {"won": w, "lost": l, "games": len(rows), "pct": round(100 * w / (w + l)) if w + l else None}
        by = lambda key: {k: rec([r for r in g if (r.get(key) or "?") == k]) for k in sorted({r.get(key) or "?" for r in g})}
        return {"overall": rec(g), "last10": rec(g[:10]), "by_deck": by("deck_name"), "by_opp_class": by("opp_class"),
                "by_my_class": by("my_class"), "first": rec([r for r in g if r.get("first") == 1]),
                "second": rec([r for r in g if r.get("first") == 0])}
