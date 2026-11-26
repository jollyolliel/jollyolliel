"""Drive headless Claude Code (`claude -p`) - this is how Jarvis uses your subscription."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import ROOT, Config
from .memory import Memory
from .procutil import group_popen_kwargs, kill_tree
from .prompt import PLUGIN_README, SYSTEM_PROMPT, build_context

BASE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch",
              "Artifact", "Skill", "ListAgents", "SendMessage"]


@dataclass
class RunResult:
    ok: bool
    text: str
    session_id: str | None = None
    cost: float | None = None
    ms: int = 0
    tools: list[str] = field(default_factory=list)
    error: str = ""
    mcp_ok: bool = True


class ClaudeRunner:
    def __init__(self, cfg: Config, mem: Memory):
        self.cfg = cfg
        self.mem = mem
        self._thread_locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        readme = cfg.pending_dir / "README.md"
        if not readme.exists():
            cfg.pending_dir.mkdir(parents=True, exist_ok=True)
            readme.write_text(PLUGIN_README, encoding="utf-8")

    # -- command construction ---------------------------------------------
    def mcp_config(self) -> str:
        return json.dumps({"mcpServers": {"jarvis": {
            "command": sys.executable,
            "args": ["-m", "jarvisd.mcp_server"],
            "env": {"JARVIS_HOME": str(self.cfg.home), "PYTHONPATH": str(ROOT),
                    "JARVIS_SELF_MOD": self.cfg.self_mod, "JARVIS_TZ": self.cfg.tz,
                    "JARVIS_CLAUDE_BIN": self.cfg.claude_bin, "JARVIS_TOOLSET": "full",
                    "CLAUDE_CONFIG_DIR": str(self.cfg.claude_home)},
        }}})

    def build_cmd(self, session_id: str | None) -> list[str]:
        tools = list(BASE_TOOLS) + (["Bash"] if self.cfg.allow_bash else [])
        cmd = [self.cfg.claude_bin, "-p", "--output-format", "stream-json", "--verbose",
               "--model", self.cfg.model, "--max-turns", str(self.cfg.max_turns),
               "--permission-mode", "acceptEdits", "--permission-prompts", "none",
               "--restricted", "--strict-mcp-config",
               "--mcp-config", self.mcp_config(),
               "--tools", ",".join(tools),
               "--allowedTools", ",".join(tools + ["mcp__jarvis"]),
               "--append-system-prompt", SYSTEM_PROMPT]
        if self.cfg.effort:
            cmd += ["--effort", self.cfg.effort]
        if session_id:
            cmd += ["--resume", session_id]
        return cmd

    # -- one run -------------------------------------------------------------
    def _run_once(self, prompt: str, session_id: str | None, on_say=None) -> RunResult:
        cmd = self.build_cmd(session_id)
        t0 = time.time()
        env = dict(os.environ, JARVIS_HOME=str(self.cfg.home))
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", cwd=self.cfg.workspace, env=env,
                                    **group_popen_kwargs())
        except FileNotFoundError:
            return RunResult(False, "", error=f"cannot find the claude CLI ({self.cfg.claude_bin!r}). "
                                              "Install Claude Code and run `claude setup-token`.")
        timed_out = threading.Event()

        def _kill() -> None:
            timed_out.set()
            kill_tree(proc)

        timer = threading.Timer(self.cfg.turn_timeout, _kill)
        timer.start()
        err_lines: list[str] = []
        def _drain() -> None:
            try:
                err_lines.extend(proc.stderr)
            except (ValueError, OSError):
                pass

        drain = threading.Thread(target=_drain, daemon=True)
        drain.start()
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except BrokenPipeError:
            pass

        said: set = set()
        sid = None
        final: dict | None = None
        last_text = ""
        tools: list[str] = []
        mcp_ok = True
        for line in proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("type")
            if t == "system" and ev.get("subtype") == "init":
                sid = ev.get("session_id") or sid
                for m in ev.get("mcp_servers", []):
                    if m.get("name") == "jarvis" and m.get("status") != "connected":
                        mcp_ok = False
            elif t == "assistant":
                blocks = (ev.get("message") or {}).get("content") or []
                texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
                if texts:
                    last_text = "\n".join(texts).strip() or last_text
                for b in blocks:
                    if b.get("type") != "tool_use":
                        continue
                    tools.append(b.get("name", "?"))
                    if b.get("name", "").endswith("__say") and on_say and b.get("id") not in said:
                        said.add(b.get("id"))
                        try:
                            on_say(str((b.get("input") or {}).get("text", "")).strip())
                        except Exception:  # noqa: BLE001 - a broken listener must not kill the turn
                            pass
            elif t == "result":
                final = ev
        proc.wait()
        timer.cancel()
        drain.join(timeout=2)
        for pipe in (proc.stdout, proc.stderr):   # a long-running daemon must not leak file descriptors
            try:
                pipe.close()
            except OSError:
                pass
        ms = int((time.time() - t0) * 1000)
        if timed_out.is_set():
            return RunResult(False, "", sid, ms=ms, tools=tools, error=f"timed out after {self.cfg.turn_timeout}s")
        if final is None:
            return RunResult(False, last_text, sid, ms=ms, tools=tools, mcp_ok=mcp_ok,
                             error="claude produced no result: " + "".join(err_lines)[-400:])
        text = (final.get("result") or last_text or "").strip()
        sid = final.get("session_id") or sid
        if final.get("is_error"):
            return RunResult(False, text, sid, final.get("total_cost_usd"), ms, tools, error=text or final.get("subtype", "error"),
                             mcp_ok=mcp_ok)
        return RunResult(True, text, sid, final.get("total_cost_usd"), ms, tools, mcp_ok=mcp_ok)

    # -- a conversation turn ------------------------------------------------
    def lock_for(self, thread: str) -> threading.Lock:
        with self._guard:
            return self._thread_locks.setdefault(thread, threading.Lock())

    def ask(self, text: str, thread: str = "main", channel: str = "text", on_say=None) -> RunResult:
        """Run one turn in `thread`, keeping a persistent Claude session per thread."""
        with self.lock_for(thread):
            st = self.mem.thread_get(thread)
            sid = st["session_id"]
            rotated = False
            if sid and st["turns"] >= self.cfg.rotate_turns:
                self._consolidate_async(sid)
                sid, st["turns"], st["core_hash"], rotated = None, 0, None, True
            core_now = self.mem.core_hash()
            include_core = (sid is None) or st["core_hash"] != core_now
            prompt = build_context(self.cfg, self.mem, text, channel, include_core) + text
            res = self._run_once(prompt, sid, on_say)
            if sid and not res.ok and ("No conversation found" in (res.error + res.text) or not res.session_id):
                # The old session is gone (or unusable): start fresh once, with core memory re-injected.
                prompt = build_context(self.cfg, self.mem, text, channel, True) + text
                res = self._run_once(prompt, None, on_say)
                st["turns"] = 0
            if res.ok or res.session_id:
                self.mem.thread_update(thread, session_id=res.session_id or sid,
                                       turns=st["turns"] + 1, core_hash=core_now if res.ok else st["core_hash"])
            self.mem.log_turn(thread, channel, text, res.text if res.ok else (res.error or res.text),
                              res.session_id, res.cost, res.ms, res.ok)
            return res

    def _consolidate_async(self, old_session: str) -> None:
        """Before dropping a long session, let it save anything durable it hasn't stored yet."""
        def work() -> None:
            self._run_once(
                "<jarvis_context>\nmaintenance: this conversation is about to be archived.\n</jarvis_context>\n\n"
                "Before it is archived: use remember() for any durable facts, preferences, people, projects or "
                "promises from this conversation that you have NOT already stored, and update core memory if "
                "needed. Reply with just 'ok'.", old_session)
        threading.Thread(target=work, daemon=True).start()
