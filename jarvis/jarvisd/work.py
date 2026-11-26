"""To-dos, notes between agents, background jobs, schedules, companion presence."""
from __future__ import annotations

import json
import time
from typing import Any

from .memory import Memory

WORK_SCHEMA = """
CREATE TABLE IF NOT EXISTS todos (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', due REAL, priority INTEGER NOT NULL DEFAULT 2,
    list TEXT NOT NULL DEFAULT 'main', done_ts REAL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, frm TEXT NOT NULL, to_ TEXT NOT NULL,
    text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'note', is_read INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS note_reads (note_id INTEGER NOT NULL, reader TEXT NOT NULL, PRIMARY KEY (note_id, reader));
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', where_ TEXT NOT NULL DEFAULT 'server', cwd TEXT,
    result TEXT, pid INTEGER, started REAL, finished REAL
);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, name TEXT NOT NULL UNIQUE, spec TEXT NOT NULL,
    prompt TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'ask', enabled INTEGER NOT NULL DEFAULT 1,
    last_run REAL, next_run REAL
);
CREATE TABLE IF NOT EXISTS companions (name TEXT PRIMARY KEY, last_seen REAL NOT NULL, info TEXT NOT NULL DEFAULT '{}');
"""


class Work:
    def __init__(self, mem: Memory):
        self.mem = mem
        with mem._db() as db:
            db.executescript(WORK_SCHEMA)

    # -- todos ------------------------------------------------------------
    def todo_add(self, text: str, due: float | None = None, priority: int = 2, list_: str = "main") -> int:
        text = " ".join(text.split())
        if not text:
            raise ValueError("empty todo")
        with self.mem._lock, self.mem._db() as db:
            return db.execute("INSERT INTO todos(ts,text,due,priority,list) VALUES (?,?,?,?,?)",
                              (time.time(), text, due, max(1, min(3, int(priority))), list_ or "main")).lastrowid

    def todo_list(self, status: str = "open", list_: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM todos WHERE 1=1", []
        if status != "all":
            q += " AND status=?"; args.append(status)
        if list_:
            q += " AND list=?"; args.append(list_)
        q += " ORDER BY priority DESC, COALESCE(due, 9e12), id LIMIT ?"; args.append(limit)
        with self.mem._db() as db:
            return [dict(r) for r in db.execute(q, args)]

    def todo_set(self, todo_id: int, **fields: Any) -> bool:
        allowed = {k: v for k, v in fields.items() if k in ("text", "status", "due", "priority", "list") and v is not None}
        if allowed.get("status") == "done":
            allowed["done_ts"] = time.time()
        if not allowed:
            return False
        sets = ", ".join(f"{k}=?" for k in allowed)
        with self.mem._lock, self.mem._db() as db:
            return db.execute(f"UPDATE todos SET {sets} WHERE id=?", (*allowed.values(), int(todo_id))).rowcount > 0

    def todo_delete(self, todo_id: int) -> bool:
        with self.mem._lock, self.mem._db() as db:
            return db.execute("DELETE FROM todos WHERE id=?", (int(todo_id),)).rowcount > 0

    # -- notes (a mailbox shared by Jarvis, its workers and your other Claude sessions) -------
    def note_post(self, frm: str, to: str, text: str, kind: str = "note") -> int:
        text = text.strip()
        if not text:
            raise ValueError("empty note")
        with self.mem._lock, self.mem._db() as db:
            return db.execute("INSERT INTO notes(ts,frm,to_,text,kind) VALUES (?,?,?,?,?)",
                              (time.time(), frm.strip()[:40] or "unknown", (to.strip() or "any")[:40].lower(), text[:4000], kind)).lastrowid

    def note_read(self, who: str, unread_only: bool = True, mark: bool = True, limit: int = 20) -> list[dict[str, Any]]:
        who = who.strip().lower()
        q = ("SELECT n.* FROM notes n WHERE (n.to_=? OR n.to_='any')"
             + (" AND NOT EXISTS (SELECT 1 FROM note_reads r WHERE r.note_id=n.id AND r.reader=?)" if unread_only else "")
             + " ORDER BY n.id DESC LIMIT ?")
        args = (who, who, limit) if unread_only else (who, limit)
        with self.mem._lock, self.mem._db() as db:
            rows = [dict(r) for r in db.execute(q, args)]
            if mark and rows:
                db.executemany("INSERT OR IGNORE INTO note_reads(note_id, reader) VALUES (?,?)", [(r["id"], who) for r in rows])
            return rows[::-1]

    def note_count(self, who: str) -> int:
        who = who.strip().lower()
        with self.mem._db() as db:
            return db.execute("SELECT COUNT(*) FROM notes n WHERE (n.to_=? OR n.to_='any') AND NOT EXISTS "
                              "(SELECT 1 FROM note_reads r WHERE r.note_id=n.id AND r.reader=?)", (who, who)).fetchone()[0]

    # -- jobs ----------------------------------------------------------------
    def job_create(self, kind: str, title: str, prompt: str, where: str, cwd: str | None = None) -> str:
        import uuid
        jid = uuid.uuid4().hex[:8]
        with self.mem._lock, self.mem._db() as db:
            db.execute("INSERT INTO jobs(id,ts,kind,title,prompt,where_,cwd) VALUES (?,?,?,?,?,?,?)",
                       (jid, time.time(), kind, title[:80], prompt, where, cwd))
        return jid

    def job_get(self, jid: str) -> dict[str, Any] | None:
        with self.mem._db() as db:
            r = db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            return dict(r) if r else None

    def job_update(self, jid: str, **fields: Any) -> None:
        fields = {("where_" if k == "where" else k): v for k, v in fields.items()}
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.mem._lock, self.mem._db() as db:
            db.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*fields.values(), jid))

    def jobs_list(self, limit: int = 10, active_only: bool = False) -> list[dict[str, Any]]:
        q = "SELECT id,ts,kind,title,status,where_,finished FROM jobs" + (
            " WHERE status IN ('queued','running')" if active_only else "") + " ORDER BY ts DESC LIMIT ?"
        with self.mem._db() as db:
            return [dict(r) for r in db.execute(q, (limit,))]

    def claim_job(self, where: str) -> dict[str, Any] | None:
        with self.mem._lock, self.mem._db() as db:
            db.execute("BEGIN IMMEDIATE")
            r = db.execute("SELECT * FROM jobs WHERE status='queued' AND where_=? ORDER BY ts LIMIT 1", (where,)).fetchone()
            if not r:
                return None
            db.execute("UPDATE jobs SET status='running', started=? WHERE id=?", (time.time(), r["id"]))
            return dict(r)

    # -- schedules -----------------------------------------------------------
    def sched_add(self, name: str, spec: str, prompt: str, mode: str, nxt: float | None) -> int:
        with self.mem._lock, self.mem._db() as db:
            db.execute("DELETE FROM schedules WHERE name=?", (name,))
            return db.execute("INSERT INTO schedules(ts,name,spec,prompt,mode,next_run) VALUES (?,?,?,?,?,?)",
                              (time.time(), name, spec, prompt, mode, nxt)).lastrowid

    def sched_list(self) -> list[dict[str, Any]]:
        with self.mem._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM schedules ORDER BY next_run IS NULL, next_run")]

    def sched_remove(self, name: str) -> bool:
        with self.mem._lock, self.mem._db() as db:
            return db.execute("DELETE FROM schedules WHERE name=?", (name,)).rowcount > 0

    def sched_enable(self, name: str, enabled: bool, nxt: float | None = None) -> bool:
        with self.mem._lock, self.mem._db() as db:
            return db.execute("UPDATE schedules SET enabled=?, next_run=COALESCE(?, next_run) WHERE name=?",
                              (int(enabled), nxt, name)).rowcount > 0

    def sched_due(self, now: float) -> list[dict[str, Any]]:
        with self.mem._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM schedules WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?", (now,))]

    def sched_mark(self, sid: int, last_run: float, nxt: float | None) -> None:
        with self.mem._lock, self.mem._db() as db:
            db.execute("UPDATE schedules SET last_run=?, next_run=?, enabled=? WHERE id=?",
                       (last_run, nxt, 0 if nxt is None else 1, sid))

    # -- companion presence -----------------------------------------------------
    def companion_seen(self, name: str, info: dict | None = None) -> None:
        with self.mem._lock, self.mem._db() as db:
            db.execute("INSERT INTO companions(name,last_seen,info) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET "
                       "last_seen=excluded.last_seen, info=excluded.info", (name, time.time(), json.dumps(info or {})))

    def companion_online(self, max_age: float = 45.0) -> list[str]:
        with self.mem._db() as db:
            return [r["name"] for r in db.execute("SELECT name FROM companions WHERE last_seen>?", (time.time() - max_age,))]
