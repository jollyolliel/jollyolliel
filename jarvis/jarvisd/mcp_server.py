"""Minimal stdio MCP server (JSON-RPC 2.0, newline-delimited) exposing Jarvis's tools.

Claude Code starts one of these per conversation turn (see runner.py), so plugins
activated between turns are picked up automatically. stdout carries ONLY protocol
messages; all diagnostics go to stderr."""
from __future__ import annotations

import json
import sys
import traceback

from . import __version__, builtin  # noqa: F401  (registers built-in tools)
from .toolkit import REGISTRY, call_tool, ctx, load_active_plugins

PROTOCOL = "2024-11-05"

# What each caller may see. 'full' = the Jarvis front agent; 'worker' = background workers;
# 'external' = other Claude sessions that connect over HTTP (/mcp) - deliberately small.
TOOLSETS = {
    "worker": {"notes_post", "notes_read", "todo_add", "todo_list", "todo_done", "remember", "recall", "core_memory_read"},
    "external": {"notes_post", "notes_read", "todo_add", "todo_list", "todo_done", "remember", "recall",
                 "task_list", "task_status"},
}


def visible_tools(toolset: str) -> dict:
    allow = TOOLSETS.get(toolset)
    return {k: v for k, v in REGISTRY.items() if allow is None or k in allow}


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg: dict, toolset: str = "full") -> dict | None:
    mid = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if mid is None:  # notification
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "jarvis", "version": __version__}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [t.schema() for t in visible_tools(toolset).values()]}}
    if method == "tools/call":
        name = params.get("name", "")
        try:
            if name not in visible_tools(toolset):
                raise PermissionError(f"tool {name!r} is not available to this caller")
            text = call_tool(name, params.get("arguments"))
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": False}}
        except Exception as exc:  # noqa: BLE001 - report every tool failure to the model
            print(traceback.format_exc(), file=sys.stderr)
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> int:
    errors = load_active_plugins(ctx().cfg)
    for name, err in errors.items():
        print(f"[jarvis-mcp] plugin {name} skipped: {err}", file=sys.stderr)
    import os
    toolset = os.environ.get("JARVIS_TOOLSET", "full")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            resp = handle(json.loads(line), toolset)
        except Exception:  # noqa: BLE001
            print(traceback.format_exc(), file=sys.stderr)
            continue
        if resp is not None:
            _send(resp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
