"""Live end-to-end check against the real `claude` CLI (costs a few cents of subscription use).

    JARVIS_MODEL=haiku python scripts/live_check.py
"""
import os, sys, tempfile, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("JARVIS_HOME", tempfile.mkdtemp(prefix="jarvis-live-"))
from jarvisd.config import Config
from jarvisd.memory import Memory
from jarvisd.runner import ClaudeRunner

cfg = Config.load(); cfg.ensure_dirs(); mem = Memory(cfg); run = ClaudeRunner(cfg, mem)
print("home:", cfg.home, "| model:", cfg.model)

def turn(text, channel="voice"):
    r = run.ask(text, "live", channel)
    print(f"\n> {text}\n  ok={r.ok} mcp_ok={r.mcp_ok} ms={r.ms} tools={r.tools}\n  reply: {r.text!r}\n  err: {r.error!r}")
    return r

r1 = turn("Please remember that I'm allergic to peanuts and that my daughter is called Mira.")
print("  memories now:", [m["text"] for m in mem.recent(10)])
r2 = turn("What am I allergic to, and what's my daughter's name?")
print("  same session reused:", r1.session_id == r2.session_id)
r3 = turn("Set a reminder in 2 minutes to stretch.")
import sqlite3
rows = sqlite3.connect(cfg.db_path).execute("select kind,text,due-strftime('%s','now') from events").fetchall()
print("  events queued:", rows)
