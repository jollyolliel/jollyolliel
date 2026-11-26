#!/usr/bin/env python3
"""Jarvis laptop companion. Run it on your laptop (Windows, macOS or Linux) while you want Jarvis to be
able to use it. Standard library only; needs the Claude Code CLI installed and logged in on this machine.

    set JARVIS_URL=http://192.168.1.50:8787      (where jarvisd runs)
    set JARVIS_TOKEN=...                          (python -m jarvisd token)
    python jarvis_companion.py --workdir %USERPROFILE%\\jarvis-work [--allow-dir C:\\Users\\me\\projects ...]

It connects OUTWARD to the server (no inbound ports, works behind home routers), announces "laptop online",
claims tasks Jarvis hands to the laptop, runs each as a headless Claude Code session on YOUR login, and posts
the result back. Tasks run in --workdir unless the task names a directory under one of --allow-dir.
Stop it (Ctrl-C) and Jarvis falls back to the server within ~45 seconds.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TOOLS = "Read,Write,Edit,Glob,Grep,WebSearch,WebFetch,Artifact,Skill"


def call(base: str, token: str, path: str, body: dict | None = None, timeout: float = 60) -> dict:
    req = urllib.request.Request(base.rstrip("/") + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def run_claude(claude: str, prompt: str, cwd: Path, model: str, timeout: int) -> tuple[bool, str]:
    cmd = [claude, "-p", "--output-format", "json", "--model", model, "--max-turns", "60",
           "--permission-mode", "acceptEdits", "--permission-prompts", "none", "--restricted",
           "--tools", TOOLS, "--allowedTools", TOOLS]
    try:
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=str(cwd), timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "the laptop task timed out"
    except FileNotFoundError:
        return False, f"cannot find the claude CLI ({claude!r}) on the laptop"
    try:
        data = json.loads(p.stdout)
        if isinstance(data, list):
            data = next((d for d in reversed(data) if d.get("type") == "result"), {})
        return (not data.get("is_error")) and p.returncode == 0, (data.get("result") or "").strip() or p.stderr[-300:]
    except ValueError:
        return False, (p.stdout or p.stderr)[-400:]


def pick_cwd(requested: str | None, workdir: Path, allow: list[Path]) -> Path:
    if requested:
        rp = Path(requested).expanduser().resolve()
        if rp.is_dir() and any(rp == a or a in rp.parents for a in allow):
            return rp
        print(f"  (directory {requested!r} is not under an --allow-dir; using the work dir)")
    return workdir


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("JARVIS_URL", ""))
    ap.add_argument("--token", default=os.environ.get("JARVIS_TOKEN", ""))
    ap.add_argument("--name", default=os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "laptop")
    ap.add_argument("--workdir", default=str(Path.home() / "jarvis-work"))
    ap.add_argument("--allow-dir", action="append", default=[], help="directories tasks may run in (repeatable)")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--claude", default=shutil.which("claude") or "claude")
    ap.add_argument("--timeout", type=int, default=1800)
    a = ap.parse_args()
    if not a.url or not a.token:
        ap.error("--url and --token (or JARVIS_URL / JARVIS_TOKEN) are required")
    workdir = Path(a.workdir).expanduser()
    workdir.mkdir(parents=True, exist_ok=True)
    allow = [Path(d).expanduser().resolve() for d in a.allow_dir] + [workdir.resolve()]
    print(f"Jarvis companion '{a.name}' -> {a.url}  workdir={workdir}  claude={a.claude}")
    backoff = 2
    while True:
        try:
            job = call(a.url, a.token, f"/v1/companion/poll?name={urllib.request.quote(a.name)}&wait=20", timeout=40).get("job")
            backoff = 2
        except KeyboardInterrupt:
            print("bye"); return 0
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"server unreachable ({exc}); retrying in {backoff}s")
            time.sleep(backoff); backoff = min(backoff * 2, 60)
            continue
        if not job:
            continue
        print(f"[{time.strftime('%H:%M:%S')}] task {job['id']}: {job['title']}")
        ok, text = run_claude(a.claude, job["prompt"], pick_cwd(job.get("cwd"), workdir, allow), a.model, a.timeout)
        for attempt in range(5):
            try:
                call(a.url, a.token, "/v1/companion/result", {"id": job["id"], "ok": ok, "result": text})
                break
            except (urllib.error.URLError, OSError):
                time.sleep(2 ** attempt)
        print(f"  -> {'done' if ok else 'failed'}")


if __name__ == "__main__":
    sys.exit(main())
