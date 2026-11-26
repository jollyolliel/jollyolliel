"""Self-extension: how Jarvis adds features to itself, safely.

Two mechanisms:

1. PLUGINS (code). Jarvis drafts <workspace>/plugins_pending/<name>.py with its
   normal file tools. The ACTIVE plugin directory lives OUTSIDE the agent's
   sandbox, so the only way a draft goes live is through activate(), which
   validates it in a separate process and keeps a version history. In the default
   mode ("approve") a human must confirm (device double-press / web UI / CLI).
   Set JARVIS_SELF_MOD=auto to let Jarvis activate its own plugins, or off to
   disable the mechanism.

2. PLAYBOOKS (instructions, no code). Markdown notes Jarvis writes for itself
   ("how I brief the user in the morning") that are listed in every prompt.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .audit import audit
from .config import ROOT, Config
from .memory import Memory
from .toolkit import NAME_RE

MAX_PLUGIN_BYTES = 60_000


def _check_name(name: str) -> str:
    name = name.strip().removesuffix(".py")
    if not NAME_RE.match(name):
        raise ValueError(f"bad plugin name {name!r}: lowercase letters, digits, underscores; 2-41 chars")
    return name


def validate_file(path: Path, timeout: int = 20) -> dict[str, Any]:
    if not path.is_file():
        return {"ok": False, "errors": [f"{path.name} does not exist"], "tools": [], "tests": []}
    if path.stat().st_size > MAX_PLUGIN_BYTES:
        return {"ok": False, "errors": ["plugin file too large"], "tools": [], "tests": []}
    try:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    except SyntaxError as exc:
        return {"ok": False, "errors": [f"SyntaxError: {exc}"], "tools": [], "tests": []}
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT),
           "JARVIS_HOME": os.environ.get("JARVIS_HOME", ""), "HOME": os.environ.get("HOME", "")}
    try:
        proc = subprocess.run([sys.executable, "-m", "jarvisd.plugincheck", str(path)],
                              capture_output=True, text=True, timeout=timeout, env=env, cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return {"ok": False, "errors": [f"plugin hung for more than {timeout}s on import/selftest"],
                "tools": [], "tests": []}
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "errors": [f"checker crashed: {proc.stderr.strip()[-400:]}"], "tools": [], "tests": []}


def list_plugins(cfg: Config) -> dict[str, list[str]]:
    return {
        "active": sorted(p.stem for p in cfg.plugins_dir.glob("*.py")),
        "pending": sorted(p.stem for p in cfg.pending_dir.glob("*.py")),
        "disabled": sorted({p.name.rsplit("-", 1)[0] for p in (cfg.plugins_dir / "_disabled").glob("*.py")})
        if (cfg.plugins_dir / "_disabled").is_dir() else [],
    }


def read_active(cfg: Config, name: str) -> str:
    return (cfg.plugins_dir / f"{_check_name(name)}.py").read_text(encoding="utf-8")


def activate(cfg: Config, name: str, by: str = "human") -> dict[str, Any]:
    name = _check_name(name)
    if cfg.self_mod == "off":
        raise PermissionError("self-modification is switched off (JARVIS_SELF_MOD=off)")
    src = cfg.pending_dir / f"{name}.py"
    report = validate_file(src)
    if not report["ok"]:
        raise ValueError("validation failed: " + "; ".join(report["errors"])[:600])
    dst = cfg.plugins_dir / f"{name}.py"
    hist = cfg.plugins_dir / ".history"
    hist.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    if dst.exists():
        shutil.copy2(dst, hist / f"{name}-{stamp}-prev.py")
    shutil.copy2(src, dst)
    shutil.copy2(src, hist / f"{name}-{stamp}.py")
    src.unlink()
    audit(cfg, "plugin_activate", plugin=name, by=by, tools=report["tools"])
    return {"plugin": name, "tools": report["tools"], "note": "available from the next conversation turn"}


def disable(cfg: Config, name: str) -> str:
    name = _check_name(name)
    src = cfg.plugins_dir / f"{name}.py"
    if not src.exists():
        raise FileNotFoundError(f"no active plugin {name!r}")
    d = cfg.plugins_dir / "_disabled"
    d.mkdir(exist_ok=True)
    shutil.move(str(src), d / f"{name}-{time.strftime('%Y%m%dT%H%M%S')}.py")
    audit(cfg, "plugin_disable", plugin=name)
    return f"plugin {name} disabled"


def rollback(cfg: Config, name: str) -> str:
    """Restore the previous version of a plugin (the copy saved just before the last activation)."""
    name = _check_name(name)
    prevs = sorted((cfg.plugins_dir / ".history").glob(f"{name}-*-prev.py"))
    if not prevs:
        raise FileNotFoundError(f"no earlier version of {name!r} to roll back to")
    shutil.copy2(prevs[-1], cfg.plugins_dir / f"{name}.py")
    prevs[-1].unlink()
    audit(cfg, "plugin_rollback", plugin=name)
    return f"plugin {name} restored to its previous version"


def request_activation(cfg: Config, mem: Memory, name: str, summary: str) -> str:
    """Called by Jarvis (via MCP). Validates, then either activates (auto mode) or asks the human."""
    name = _check_name(name)
    if cfg.self_mod == "off":
        raise PermissionError("self-modification is switched off (JARVIS_SELF_MOD=off)")
    report = validate_file(cfg.pending_dir / f"{name}.py")
    if not report["ok"]:
        return "NOT READY - fix these and call again:\n" + "\n".join(report["errors"])
    if cfg.self_mod == "auto":
        res = activate(cfg, name, by="jarvis(auto)")
        return f"Activated {res['plugin']} with tools {res['tools']}. {res['note']}."
    eid = mem.add_event("approval", f"I've written a new feature called {name}: {summary[:200].rstrip(' .')}. "
                        "Double-press the button to approve it.",
                        meta={"plugin": name, "summary": summary[:400], "tools": report["tools"]})
    audit(cfg, "plugin_requested", plugin=name, event=eid)
    return (f"Validated OK (tools: {report['tools']}). Approval request #{eid} sent to the user. "
            "The plugin goes live only when they approve; tell them what it does.")


def approve(cfg: Config, mem: Memory, event_id: int | None = None) -> dict[str, Any]:
    pend = mem.pending_approvals()
    if event_id is not None:
        pend = [p for p in pend if p["id"] == event_id]
    if not pend:
        raise LookupError("nothing waiting for approval")
    p = pend[0]  # newest first
    res = activate(cfg, p["meta"]["plugin"], by="human")
    mem.resolve_approval(p["id"], "approved")
    return res


def decline(cfg: Config, mem: Memory, event_id: int | None = None) -> dict[str, Any]:
    pend = mem.pending_approvals()
    if event_id is not None:
        pend = [p for p in pend if p["id"] == event_id]
    if not pend:
        raise LookupError("nothing waiting for approval")
    mem.resolve_approval(pend[0]["id"], "declined")
    audit(cfg, "plugin_declined", plugin=pend[0]["meta"].get("plugin"))
    return {"declined": pend[0]["meta"].get("plugin")}


# -- playbooks ---------------------------------------------------------------

def _pb_dir(cfg: Config) -> Path:
    d = cfg.home / "playbooks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def playbook_names(cfg: Config) -> list[tuple[str, str]]:
    out = []
    for p in sorted(_pb_dir(cfg).glob("*.md")):
        first = next((ln.strip("# ").strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()), "")
        out.append((p.stem, first[:100]))
    return out


def playbook_save(cfg: Config, name: str, content: str) -> str:
    name = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")[:40]
    if not name:
        raise ValueError("bad playbook name")
    if len(content) > 6000:
        raise ValueError("playbook too long (max 6000 chars)")
    (_pb_dir(cfg) / f"{name}.md").write_text(content.strip() + "\n", encoding="utf-8")
    audit(cfg, "playbook_save", name=name)
    return f"saved playbook {name}"


def playbook_read(cfg: Config, name: str) -> str:
    p = _pb_dir(cfg) / (re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-") + ".md")
    return p.read_text(encoding="utf-8")


def playbook_delete(cfg: Config, name: str) -> str:
    p = _pb_dir(cfg) / (re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-") + ".md")
    p.unlink()
    return f"deleted playbook {name}"
