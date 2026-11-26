"""Tool registry shared by built-in tools and plugins.

A tool is a plain Python function registered with @tool(...). The MCP server
(`mcp_server.py`) exposes every registered tool to Claude Code. Plugins are
just .py files that use the same decorator:

    from jarvisd.toolkit import tool, ctx

    @tool("coin_flip", "Flip a coin.")
    def coin_flip():
        import random
        return random.choice(["heads", "tails"])

A plugin may also define SELFTEST = [{"tool": "coin_flip", "args": {},
"expect": ["heads", "tails"]}] ("expect" = the output must contain ONE of them).
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .memory import Memory

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
MAX_OUTPUT = 8000


@dataclass
class Tool:
    name: str
    description: str
    properties: dict[str, Any]
    required: list[str]
    handler: Callable[..., Any]
    source: str = "builtin"  # "builtin" or "plugin:<name>"

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": {"type": "object", "properties": self.properties, "required": self.required},
        }


class Context:
    """Lazily-built shared state for tool handlers."""

    def __init__(self) -> None:
        self._cfg: Config | None = None
        self._mem: Memory | None = None
        self._work = None

    @property
    def cfg(self) -> Config:
        if self._cfg is None:
            self._cfg = Config.load()
            self._cfg.ensure_dirs()
        return self._cfg

    @property
    def mem(self) -> Memory:
        if self._mem is None:
            self._mem = Memory(self.cfg)
        return self._mem

    @property
    def work(self):
        if self._work is None:
            from .work import Work
            self._work = Work(self.mem)
        return self._work


_ctx = Context()


def ctx() -> Context:
    return _ctx


def set_context(cfg: Config, mem: Memory | None = None) -> None:
    _ctx._cfg = cfg
    _ctx._mem = mem
    _ctx._work = None


REGISTRY: dict[str, Tool] = {}
_current_source = "builtin"


def tool(name: str, description: str, properties: dict[str, Any] | None = None,
         required: list[str] | tuple[str, ...] = ()):
    """Decorator registering a function as a Jarvis tool.

    `properties` is a JSON-schema "properties" dict, e.g.
    {"city": {"type": "string", "description": "City name"}}.
    """
    if not NAME_RE.match(name):
        raise ValueError(f"bad tool name {name!r}: use lowercase letters, digits, underscores")

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        existing = REGISTRY.get(name)
        if existing and existing.source != _current_source:
            raise ValueError(f"tool name {name!r} is already taken by {existing.source}")
        REGISTRY[name] = Tool(name, description, properties or {}, list(required), fn, _current_source)
        return fn

    return deco


def call_tool(name: str, arguments: dict[str, Any] | None) -> str:
    t = REGISTRY.get(name)
    if not t:
        raise KeyError(f"unknown tool {name!r}")
    result = t.handler(**(arguments or {}))
    if isinstance(result, str):
        text = result
    else:
        text = json.dumps(result, indent=2, default=str, ensure_ascii=False)
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + f"\n...[truncated, {len(text) - MAX_OUTPUT} more chars]"
    return text


# -- plugin loading -----------------------------------------------------------

def load_plugin_file(path: Path) -> list[str]:
    """Import one plugin file, registering its tools. Returns the tool names it added."""
    global _current_source
    sys.dont_write_bytecode = True  # keep draft folders free of __pycache__
    name = path.stem
    before = set(REGISTRY)
    prev = _current_source
    _current_source = f"plugin:{name}"
    try:
        spec = importlib.util.spec_from_file_location(f"jarvis_plugin_{name}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        added = sorted(set(REGISTRY) - before)
        mod_selftest = getattr(mod, "SELFTEST", None)
        if mod_selftest is not None:
            SELFTESTS[name] = mod_selftest
        return added
    except Exception:
        for k in set(REGISTRY) - before:  # roll back half-registered tools
            REGISTRY.pop(k, None)
        raise
    finally:
        _current_source = prev


SELFTESTS: dict[str, list[dict[str, Any]]] = {}


def load_active_plugins(cfg: Config) -> dict[str, str]:
    """Load every active plugin; a broken plugin is skipped, never fatal.
    Returns {plugin_name: error_message} for the ones that failed."""
    errors: dict[str, str] = {}
    for f in sorted(cfg.plugins_dir.glob("*.py")):
        try:
            load_plugin_file(f)
        except Exception as exc:  # noqa: BLE001 - isolate plugin failures
            errors[f.stem] = f"{type(exc).__name__}: {exc}"
    return errors


def check_plugin_file(path: Path) -> dict[str, Any]:
    """Import a plugin and run its SELFTEST. Meant to run in a throwaway process."""
    report: dict[str, Any] = {"ok": False, "tools": [], "errors": [], "tests": []}
    try:
        report["tools"] = load_plugin_file(path)
        if not report["tools"]:
            report["errors"].append("plugin registers no tools (use @tool)")
    except Exception:
        report["errors"].append(traceback.format_exc(limit=4))
        return report
    for case in SELFTESTS.get(path.stem, []):
        try:
            out = call_tool(case["tool"], case.get("args", {}))
            expects = case.get("expect")
            if expects is None:
                passed = True
            else:
                if isinstance(expects, str):
                    expects = [expects]
                passed = any(e in out for e in expects)
            report["tests"].append({"tool": case["tool"], "passed": passed, "output": out[:200]})
            if not passed:
                report["errors"].append(f"selftest failed for {case['tool']}: got {out[:120]!r}")
        except Exception as exc:  # noqa: BLE001
            report["tests"].append({"tool": case.get("tool"), "passed": False, "output": str(exc)})
            report["errors"].append(f"selftest raised for {case.get('tool')}: {exc}")
    report["ok"] = not report["errors"]
    return report
