"""Persistent memory for Jarvis.

Four layers, all in one SQLite file plus one text file:

* core memory   - a small hand-curated text file that is always put in front of
                  the model (who the user is, standing preferences).
* archival      - individual facts / preferences / episodes with full-text search.
* conversation  - every exchange is logged and searchable.
* events        - a queue of announcements / reminders the ESP32 polls for.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import Config

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'fact',
    text TEXT NOT NULL UNIQUE,
    tags TEXT NOT NULL DEFAULT '',
    importance INTEGER NOT NULL DEFAULT 3,
    uses INTEGER NOT NULL DEFAULT 0,
    last_used REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    text, tags, content='memories', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text, tags)
    VALUES ('delete', old.id, old.text, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text, tags)
    VALUES ('delete', old.id, old.text, old.tags);
    INSERT INTO memories_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
END;

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    thread TEXT NOT NULL,
    channel TEXT NOT NULL,
    user_text TEXT NOT NULL,
    reply TEXT NOT NULL,
    session_id TEXT,
    cost REAL,
    ms INTEGER,
    ok INTEGER NOT NULL DEFAULT 1
);
CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
    user_text, reply, content='turns', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS turns_ai AFTER INSERT ON turns BEGIN
    INSERT INTO turns_fts(rowid, user_text, reply) VALUES (new.id, new.user_text, new.reply);
END;

CREATE TABLE IF NOT EXISTS threads (
    thread TEXT PRIMARY KEY,
    session_id TEXT,
    turns INTEGER NOT NULL DEFAULT 0,
    core_hash TEXT,
    updated REAL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    due REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    delivered INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS clients (
    client TEXT PRIMARY KEY,
    since REAL NOT NULL
);
"""

_STOP = set(
    "a an the and or but if of to in on at for with is are was were be been am do does did "
    "i me my you your it its this that these those what when where who how why can could "
    "would should will shall please jarvis tell about from by as so then than not no yes".split()
)


def fts_query(text: str, limit: int = 12) -> str:
    """Turn free text into a safe FTS5 OR-query (empty string if nothing usable)."""
    words = re.findall(r"[\w']+", text.lower(), re.UNICODE)
    seen: list[str] = []
    for w in words:
        w = w.strip("'")
        if len(w) > 1 and w not in _STOP and w not in seen:
            seen.append(w)
    return " OR ".join('"%s"' % w.replace('"', "") for w in seen[:limit])


class Memory:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.ensure_dirs()
        self._lock = threading.Lock()
        with self._db() as db:
            db.executescript(SCHEMA)

    # -- plumbing ---------------------------------------------------------
    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.cfg.db_path, timeout=15)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL")
            yield con
            con.commit()
        finally:
            con.close()

    # -- core memory ------------------------------------------------------
    def core_get(self) -> str:
        p = self.cfg.core_path
        return p.read_text(encoding="utf-8").strip() if p.is_file() else ""

    def core_set(self, text: str) -> str:
        text = text.strip()
        if len(text) > self.cfg.core_max_chars:
            raise ValueError(
                f"core memory is limited to {self.cfg.core_max_chars} characters "
                f"(got {len(text)}). Condense it, and move detail into remember()."
            )
        self.cfg.core_path.write_text(text + "\n", encoding="utf-8")
        return text

    def core_append(self, line: str) -> str:
        cur = self.core_get()
        return self.core_set((cur + "\n" + line.strip()).strip())

    def core_hash(self) -> str:
        return hashlib.sha1(self.core_get().encode()).hexdigest()[:12]

    # -- archival memory --------------------------------------------------
    def remember(self, text: str, kind: str = "fact", tags: str = "", importance: int = 3) -> dict[str, Any]:
        text = " ".join(text.split())
        if not text:
            raise ValueError("nothing to remember")
        if len(text) > 1000:
            raise ValueError("memory too long (max 1000 chars) - store one idea per memory")
        importance = max(1, min(5, int(importance)))
        with self._lock, self._db() as db:
            row = db.execute("SELECT id FROM memories WHERE text=?", (text,)).fetchone()
            if row:
                db.execute("UPDATE memories SET importance=MAX(importance,?), ts=? WHERE id=?",
                           (importance, time.time(), row["id"]))
                return {"id": row["id"], "duplicate": True}
            cur = db.execute(
                "INSERT INTO memories(ts, kind, text, tags, importance) VALUES (?,?,?,?,?)",
                (time.time(), kind, text, tags, importance),
            )
            return {"id": cur.lastrowid, "duplicate": False}

    def recall(self, query: str, limit: int = 5, touch: bool = True) -> list[dict[str, Any]]:
        q = fts_query(query)
        if not q:
            return []
        with self._lock, self._db() as db:
            rows = db.execute(
                """SELECT m.id, m.ts, m.kind, m.text, m.tags, m.importance
                   FROM memories_fts f JOIN memories m ON m.id = f.rowid
                   WHERE memories_fts MATCH ?
                   ORDER BY bm25(memories_fts) - m.importance * 0.3 LIMIT ?""",
                (q, limit),
            ).fetchall()
            if touch and rows:
                db.executemany("UPDATE memories SET uses=uses+1, last_used=? WHERE id=?",
                               [(time.time(), r["id"]) for r in rows])
            return [dict(r) for r in rows]

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id, ts, kind, text, tags, importance FROM memories ORDER BY ts DESC LIMIT ?",
                (limit,))]

    def forget(self, memory_id: int) -> bool:
        with self._lock, self._db() as db:
            return db.execute("DELETE FROM memories WHERE id=?", (int(memory_id),)).rowcount > 0

    def count(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]

    # -- conversation log -------------------------------------------------
    def log_turn(self, thread: str, channel: str, user_text: str, reply: str,
                 session_id: str | None, cost: float | None, ms: int, ok: bool) -> None:
        with self._lock, self._db() as db:
            db.execute(
                "INSERT INTO turns(ts, thread, channel, user_text, reply, session_id, cost, ms, ok)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (time.time(), thread, channel, user_text, reply, session_id, cost, ms, int(ok)),
            )

    def search_turns(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q = fts_query(query)
        if not q:
            return []
        with self._db() as db:
            rows = db.execute(
                """SELECT t.id, t.ts, t.thread, t.user_text, t.reply
                   FROM turns_fts f JOIN turns t ON t.id = f.rowid
                   WHERE turns_fts MATCH ? ORDER BY bm25(turns_fts) LIMIT ?""",
                (q, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # -- threads (one Claude session per conversation thread) -------------
    def thread_get(self, thread: str) -> dict[str, Any]:
        with self._db() as db:
            row = db.execute("SELECT * FROM threads WHERE thread=?", (thread,)).fetchone()
            return dict(row) if row else {"thread": thread, "session_id": None, "turns": 0, "core_hash": None}

    def thread_update(self, thread: str, **fields: Any) -> None:
        cur = self.thread_get(thread)
        cur.update(fields)
        with self._lock, self._db() as db:
            db.execute(
                "INSERT INTO threads(thread, session_id, turns, core_hash, updated) VALUES (?,?,?,?,?)"
                " ON CONFLICT(thread) DO UPDATE SET session_id=excluded.session_id,"
                " turns=excluded.turns, core_hash=excluded.core_hash, updated=excluded.updated",
                (thread, cur["session_id"], cur["turns"], cur["core_hash"], time.time()),
            )

    # -- events (announcements the device polls for) ----------------------
    def add_event(self, kind: str, text: str, due: float | None = None, meta: dict | None = None) -> int:
        with self._lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # `now` is read inside the write lock so pollers never miss an event
            now = time.time()
            cur = db.execute(
                "INSERT INTO events(ts, due, kind, text, meta) VALUES (?,?,?,?,?)",
                (now, max(due, now) if due is not None else now, kind, text, json.dumps(meta or {})),
            )
            return cur.lastrowid

    def due_events(self, client: str = "default", limit: int = 20) -> list[dict[str, Any]]:
        """Events that became due since this client last asked. Each client has its own cursor,
        so the ESP32 and the web UI never steal announcements from each other. A client's first
        poll starts "from now" (no replay of history)."""
        with self._lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = db.execute("SELECT since FROM clients WHERE client=?", (client,)).fetchone()
            since = row["since"] if row else now
            rows = db.execute(
                "SELECT id, ts, due, kind, text, meta FROM events"
                " WHERE due > ? AND due <= ? ORDER BY due, id LIMIT ?", (since, now, limit)).fetchall()
            new_since = rows[-1]["due"] if len(rows) == limit else now
            db.execute("INSERT INTO clients(client, since) VALUES (?,?)"
                       " ON CONFLICT(client) DO UPDATE SET since=excluded.since", (client, new_since))
            out = []
            for r in rows:
                d = dict(r)
                d["meta"] = json.loads(d["meta"] or "{}")
                out.append(d)
            return out

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        with self._db() as db:
            r = db.execute("SELECT id, ts, due, kind, text, meta FROM events WHERE id=?", (event_id,)).fetchone()
            if not r:
                return None
            d = dict(r)
            d["meta"] = json.loads(d["meta"] or "{}")
            return d

    def pending_approvals(self) -> list[dict[str, Any]]:
        """Plugin-approval requests that have not been accepted/declined yet."""
        with self._db() as db:
            rows = db.execute(
                "SELECT id, ts, text, meta FROM events WHERE kind='approval' ORDER BY id DESC LIMIT 50"
            ).fetchall()
        out = []
        for r in rows:
            meta = json.loads(r["meta"] or "{}")
            if not meta.get("resolved"):
                out.append({"id": r["id"], "ts": r["ts"], "text": r["text"], "meta": meta})
        return out

    def resolve_approval(self, event_id: int, outcome: str) -> None:
        with self._lock, self._db() as db:
            row = db.execute("SELECT meta FROM events WHERE id=?", (event_id,)).fetchone()
            if not row:
                return
            meta = json.loads(row["meta"] or "{}")
            meta["resolved"] = outcome
            db.execute("UPDATE events SET meta=? WHERE id=?", (json.dumps(meta), event_id))


def fmt_ts(ts: float, tz: str = "UTC") -> str:
    try:
        from zoneinfo import ZoneInfo
        dt = __import__("datetime").datetime.fromtimestamp(ts, ZoneInfo(tz))
    except Exception:
        dt = __import__("datetime").datetime.utcfromtimestamp(ts)
    return dt.strftime("%Y-%m-%d %H:%M")
