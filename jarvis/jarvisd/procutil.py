"""Small cross-platform helpers (the laptop is Windows; the brain may be Linux, macOS or Windows)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys


def detached_popen(cmd: list[str], **kw) -> subprocess.Popen:
    """Start a process that outlives its parent."""
    kw.setdefault("stdin", subprocess.DEVNULL)
    kw.setdefault("stdout", subprocess.DEVNULL)
    kw.setdefault("stderr", subprocess.DEVNULL)
    if os.name == "nt":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


def group_popen_kwargs() -> dict:
    return {} if os.name == "nt" else {"start_new_session": True}


def kill_tree(proc_or_pid) -> None:
    pid = proc_or_pid.pid if hasattr(proc_or_pid, "pid") else int(proc_or_pid)
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        else:
            os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def pythonpath_env(root: str, base: dict | None = None) -> dict:
    env = dict(base if base is not None else os.environ)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env
