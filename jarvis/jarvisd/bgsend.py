"""Detached worker: resume a local Claude session with one message, then queue an
event with the reply so the ESP32 can announce it.

Usage: python -m jarvisd.bgsend <job.json>
(Runs detached because the MCP server that queued it lives only for one turn.)"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from .config import Config
from .memory import Memory


def main(argv: list[str]) -> int:
    job_path = Path(argv[1])
    job = json.loads(job_path.read_text(encoding="utf-8"))
    cfg = Config.load()
    mem = Memory(cfg)
    label = job.get("label") or job["session_id"][:8]
    try:
        proc = subprocess.run(
            [cfg.claude_bin, "-p", "--resume", job["session_id"], "--output-format", "json",
             "--permission-prompts", "none", "--max-turns", "10"],
            input=job["message"], text=True, capture_output=True, cwd=job["cwd"], timeout=900,
        )
        reply = ""
        try:
            data = json.loads(proc.stdout)
            if isinstance(data, list):
                data = next((d for d in reversed(data) if d.get("type") == "result"), {})
            reply = (data.get("result") or "").strip()
        except ValueError:
            reply = proc.stdout.strip()
        if proc.returncode != 0 and not reply:
            reply = f"failed: {proc.stderr.strip()[:200] or 'exit ' + str(proc.returncode)}"
        mem.add_event("session_reply", f"Session '{label}' replied: {reply[:600] or '(no text)'}",
                      meta={"session": job["session_id"]})
    except subprocess.TimeoutExpired:
        mem.add_event("session_reply", f"Session '{label}' did not answer within 15 minutes.")
    finally:
        job_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
