"""Tools: say, to-dos, notes, background tasks, research docs, schedules."""
from __future__ import annotations

import time
from typing import Any

from . import schedule as sched
from . import worker
from .builtin import _parse_when
from .memory import fmt_ts
from .toolkit import ctx, tool


def _when(ts: float | None) -> str | None:
    return fmt_ts(ts, ctx().cfg.tz) if ts else None


# -- say -------------------------------------------------------------------------
@tool("say",
      "Speak to the user RIGHT NOW, while you keep working. Use it to acknowledge a request that will take a "
      "moment ('Okay, I'll look into that.') or to give a short progress update. One short sentence, plain speech. "
      "Your final reply is spoken automatically when you finish - do not say() it again.",
      {"text": {"type": "string"}}, ["text"])
def say(text: str) -> str:
    return "spoken"   # the server speaks it the moment this call is made (see runner.py)


# -- to-dos ----------------------------------------------------------------------
@tool("todo_add", "Add a to-do. due is optional ('YYYY-MM-DD HH:MM' local); with a due time a spoken reminder is scheduled.",
      {"text": {"type": "string"}, "due": {"type": "string"}, "priority": {"type": "integer", "description": "1 low, 2 normal, 3 high"},
       "list": {"type": "string", "description": "e.g. shopping, work. Default main."}}, ["text"])
def todo_add(text: str, due: str | None = None, priority: int = 2, list: str = "main") -> str:  # noqa: A002
    c = ctx()
    due_ts = _parse_when(due, c.cfg.tz) if due else None
    tid = c.work.todo_add(text, due_ts, priority, list)
    if due_ts and due_ts > time.time():
        c.mem.add_event("reminder", f"Reminder: {text}", due=due_ts, meta={"todo": tid})
    return f"to-do #{tid} added" + (f", due {_when(due_ts)}" if due_ts else "")


@tool("todo_list", "List to-dos (default: open ones).",
      {"status": {"type": "string", "enum": ["open", "done", "all"]}, "list": {"type": "string"}})
def todo_list(status: str = "open", list: str | None = None) -> Any:  # noqa: A002
    rows = ctx().work.todo_list(status, list)
    return [{"id": r["id"], "text": r["text"], "list": r["list"], "priority": r["priority"], "due": _when(r["due"]),
             "status": r["status"]} for r in rows] or "nothing on the list"


@tool("todo_done", "Mark a to-do done.", {"id": {"type": "integer"}}, ["id"])
def todo_done(id: int) -> str:  # noqa: A002
    return "done" if ctx().work.todo_set(id, status="done") else f"no to-do #{id}"


@tool("todo_update", "Change a to-do's text, priority, list or due time.",
      {"id": {"type": "integer"}, "text": {"type": "string"}, "priority": {"type": "integer"}, "list": {"type": "string"},
       "due": {"type": "string"}}, ["id"])
def todo_update(id: int, text: str | None = None, priority: int | None = None, list: str | None = None,  # noqa: A002
                due: str | None = None) -> str:
    c = ctx()
    ok = c.work.todo_set(id, text=text, priority=priority, list=list, due=_parse_when(due, c.cfg.tz) if due else None)
    return "updated" if ok else f"no to-do #{id}"


@tool("todo_delete", "Delete a to-do.", {"id": {"type": "integer"}}, ["id"])
def todo_delete(id: int) -> str:  # noqa: A002
    return "deleted" if ctx().work.todo_delete(id) else f"no to-do #{id}"


# -- notes (the shared mailbox) --------------------------------------------------------
@tool("notes_post",
      "Leave a note for another agent or for the user. 'to' is a name such as jarvis, worker, laptop, user, or the "
      "name of another Claude session; 'any' is readable by everyone. Use it to hand over context, findings, or "
      "things to check later. 'from' is who you are.",
      {"to": {"type": "string"}, "text": {"type": "string"}, "from": {"type": "string", "description": "Your name. Default jarvis."}},
      ["to", "text"])
def notes_post(to: str, text: str, **kw: Any) -> str:
    return f"note #{ctx().work.note_post(kw.get('from') or 'jarvis', to, text)} left for {to}"


@tool("notes_read", "Read notes addressed to you (plus notes to 'any'). Unread ones by default.",
      {"for": {"type": "string", "description": "Your name. Default jarvis."}, "all": {"type": "boolean"}})
def notes_read(**kw: Any) -> Any:
    who = kw.get("for") or "jarvis"
    rows = ctx().work.note_read(who, unread_only=not kw.get("all"))
    return [{"id": r["id"], "from": r["frm"], "to": r["to_"], "when": _when(r["ts"]), "text": r["text"]} for r in rows] or "no notes"


# -- background tasks (workers) ----------------------------------------------------------
@tool("task_start",
      "Hand a longer job to a worker session (a stronger model working in the background) and carry on talking. "
      "kind: research (web research -> a saved document), build (make something, possibly an artifact), general. "
      "where: auto (laptop if it is on, else the server), laptop, server or cloud. The user is told when it finishes. "
      "Call say() first so the user knows you've started.",
      {"title": {"type": "string", "description": "Short name, e.g. 'heat pump research'."},
       "task": {"type": "string", "description": "A complete brief: goal, constraints, what to produce."},
       "kind": {"type": "string", "enum": ["research", "build", "general"]},
       "where": {"type": "string", "enum": ["auto", "laptop", "server", "cloud"]}}, ["title", "task"])
def task_start(title: str, task: str, kind: str = "general", where: str = "auto") -> str:
    c = ctx()
    r = worker.start(c.cfg, c.mem, c.work, kind, title, task, where)
    return f"started task {r['id']} on the {r['where']}; the user will be told when it is done"


@tool("task_list", "List recent background tasks and their status.", {"active_only": {"type": "boolean"}})
def task_list(active_only: bool = False) -> Any:
    return [{"id": j["id"], "title": j["title"], "kind": j["kind"], "status": j["status"], "where": j["where_"]}
            for j in ctx().work.jobs_list(10, active_only)] or "no tasks"


@tool("task_status", "Get a task's status and (when finished) its result.", {"id": {"type": "string"}}, ["id"])
def task_status(id: str) -> Any:  # noqa: A002
    j = ctx().work.job_get(id)
    return {"id": j["id"], "title": j["title"], "status": j["status"], "where": j["where_"], "result": j["result"]} if j else "no such task"


@tool("task_cancel", "Cancel a queued or running task.", {"id": {"type": "string"}}, ["id"])
def task_cancel(id: str) -> str:  # noqa: A002
    from .procutil import kill_tree
    w = ctx().work
    j = w.job_get(id)
    if not j or j["status"] not in ("queued", "running"):
        return "nothing to cancel"
    w.job_update(id, status="cancelled", finished=time.time())
    if j["pid"]:
        kill_tree(j["pid"])
    return "cancelled"


@tool("companion_status", "Is the user's laptop companion online (so tasks can run there)?")
def companion_status() -> str:
    on = ctx().work.companion_online()
    return f"laptop online: {', '.join(on)}" if on else "laptop companion is offline"


# -- research documents ---------------------------------------------------------------------
@tool("research_list", "List saved research/notes documents (markdown files).")
def research_list() -> Any:
    d = ctx().cfg.workspace / "research"
    return [{"name": p.stem, "modified": fmt_ts(p.stat().st_mtime, ctx().cfg.tz), "chars": p.stat().st_size}
            for p in sorted(d.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]] or "no research documents yet"


@tool("research_read", "Read a research document by name (from research_list).",
      {"name": {"type": "string"}, "max_chars": {"type": "integer"}}, ["name"])
def research_read(name: str, max_chars: int = 6000) -> str:
    p = ctx().cfg.workspace / "research" / (worker.slugify(name) + ".md")
    if not p.is_file():
        cands = [q for q in (ctx().cfg.workspace / "research").glob("*.md") if worker.slugify(name) in q.stem]
        if len(cands) != 1:
            raise FileNotFoundError(f"no unique research document matching {name!r}")
        p = cands[0]
    return p.read_text(encoding="utf-8")[: max(500, min(max_chars, 8000))]


# -- schedules ---------------------------------------------------------------------------------
@tool("schedule_add",
      "Run something on a schedule. spec: 'daily 07:30', 'weekdays 08:00', 'weekly mon 18:00', 'every 2 hours', "
      "'once 2026-12-25 08:00', or a 5-field cron. mode: 'say' = just speak the text; 'ask' = at that time, run the "
      "text as a request to you and speak the answer (use for briefings, checks); 'task' = start a background task "
      "with the text. Same name replaces the old schedule.",
      {"name": {"type": "string"}, "spec": {"type": "string"}, "text": {"type": "string"},
       "mode": {"type": "string", "enum": ["say", "ask", "task"]}}, ["name", "spec", "text"])
def schedule_add(name: str, spec: str, text: str, mode: str = "ask") -> str:
    c = ctx()
    nxt = sched.next_run(spec, time.time(), c.cfg.tz)
    if nxt is None:
        raise ValueError("that schedule never fires (is a one-off time in the past?)")
    c.work.sched_add(name.strip().lower()[:40], spec, text, mode, nxt)
    return f"scheduled '{name}', next run {_when(nxt)}"


@tool("schedule_list", "List schedules and when they next run.")
def schedule_list() -> Any:
    return [{"name": s["name"], "spec": s["spec"], "mode": s["mode"], "text": s["prompt"][:80], "enabled": bool(s["enabled"]),
             "next": _when(s["next_run"])} for s in ctx().work.sched_list()] or "nothing scheduled"


@tool("schedule_remove", "Delete a schedule by name.", {"name": {"type": "string"}}, ["name"])
def schedule_remove(name: str) -> str:
    return "removed" if ctx().work.sched_remove(name.strip().lower()) else "no such schedule"


@tool("schedule_pause", "Pause or resume a schedule.", {"name": {"type": "string"}, "paused": {"type": "boolean"}}, ["name"])
def schedule_pause(name: str, paused: bool = True) -> str:
    c = ctx()
    s = next((x for x in c.work.sched_list() if x["name"] == name.strip().lower()), None)
    if not s:
        return "no such schedule"
    c.work.sched_enable(s["name"], not paused, None if paused else sched.next_run(s["spec"], time.time(), c.cfg.tz))
    return "paused" if paused else "resumed"
