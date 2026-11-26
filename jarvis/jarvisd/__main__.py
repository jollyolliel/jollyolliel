"""Command line: python -m jarvisd <command>"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys

from .config import Config


def cmd_serve(cfg: Config, args) -> int:
    from .server import serve
    serve(cfg)
    return 0


def _app(cfg: Config):
    from .server import App
    return App(cfg)


def cmd_ask(cfg: Config, args) -> int:
    out = _app(cfg).ask(" ".join(args.text), channel="text", budget=3600)
    print(out["reply"])
    if out.get("links"):
        print("\nlinks:", *out["links"], sep="\n  ")
    return 0 if out["ok"] else 1


def cmd_chat(cfg: Config, args) -> int:
    app = _app(cfg)
    print("Jarvis console - Ctrl-D to quit")
    while True:
        try:
            line = input("you> ").strip()
        except EOFError:
            print()
            return 0
        if line:
            out = app.ask(line, channel="text", budget=3600)
            print("jarvis>", out["reply"], "\n")


def cmd_plugins(cfg: Config, args) -> int:
    from . import selfmod
    from .memory import Memory
    mem = Memory(cfg)
    if args.action == "list":
        print(json.dumps({**selfmod.list_plugins(cfg), "waiting_for_approval": mem.pending_approvals()}, indent=2, default=str))
    elif args.action == "approve":
        print(selfmod.approve(cfg, mem, args.id))
    elif args.action == "decline":
        print(selfmod.decline(cfg, mem, args.id))
    elif args.action == "disable":
        print(selfmod.disable(cfg, args.name))
    elif args.action == "rollback":
        print(selfmod.rollback(cfg, args.name))
    return 0


def cmd_memory(cfg: Config, args) -> int:
    from .memory import Memory
    m = Memory(cfg)
    print("core memory:\n" + (m.core_get() or "(empty)") + f"\n\n{m.count()} long-term memories")
    for r in (m.recall(args.query, 20, touch=False) if args.query else m.recent(20)):
        print(f"#{r['id']:<4} [{r['kind']}] {r['text']}")
    return 0


def cmd_home(cfg: Config, args) -> int:
    from . import home
    if args.action == "discover":
        print("sonos:", home.sonos_discover(cfg) or "none found")
        print("hue bridges:", home.hue_discover() or "none found")
    elif args.action == "pair-hue":
        bridge = args.bridge or (home.hue_discover() or [None])[0]
        if not bridge:
            print("no bridge found; pass --bridge IP")
            return 1
        print("Press the round button on the Hue bridge, then hit Enter within 30s...")
        input()
        home.hue_pair(cfg, bridge)
        print("paired with", bridge)
    return 0


def cmd_token(cfg: Config, args) -> int:
    print(cfg.ensure_token())
    return 0


def cmd_doctor(cfg: Config, args) -> int:
    ok = True

    def line(good: bool, msg: str) -> None:
        nonlocal ok
        ok &= good
        print(("  ok   " if good else "  FAIL ") + msg)

    exe = shutil.which(cfg.claude_bin)
    line(bool(exe), f"claude CLI: {exe or 'not found - install Claude Code'}")
    if exe:
        p = subprocess.run([exe, "auth", "status"], capture_output=True, text=True)
        line(p.returncode == 0, "claude auth status: " + (p.stdout.strip().replace("\n", " ")[:120] or p.stderr.strip()[:120]
                                                         or "signed out - run `claude auth login` or `claude setup-token`"))
    line(cfg.workspace.parent.exists() or True, f"data dir: {cfg.home}")
    line(bool(shutil.which("ffmpeg")) or cfg.tts != "cmd", "ffmpeg (only needed for JARVIS_TTS=cmd)")
    print(f"  info model={cfg.model} self_mod={cfg.self_mod} stt={cfg.stt or 'off'} tts={cfg.tts or 'off'} "
          f"claude_home={cfg.claude_home}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jarvisd")
    ap.add_argument("--home", help="data directory (default: ./data or $JARVIS_HOME)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the HTTP API for the ESP32").set_defaults(fn=cmd_serve)
    a = sub.add_parser("ask", help="ask one question from the shell"); a.add_argument("text", nargs="+"); a.set_defaults(fn=cmd_ask)
    sub.add_parser("chat", help="interactive console").set_defaults(fn=cmd_chat)
    p = sub.add_parser("plugins", help="list / approve / disable self-written plugins")
    p.add_argument("action", choices=["list", "approve", "decline", "disable", "rollback"])
    p.add_argument("name", nargs="?"); p.add_argument("--id", type=int, help="approval request id (default: newest)")
    p.set_defaults(fn=cmd_plugins)
    m = sub.add_parser("memory", help="inspect memory"); m.add_argument("query", nargs="?", default=""); m.set_defaults(fn=cmd_memory)
    h = sub.add_parser("home", help="smart home setup"); h.add_argument("action", choices=["discover", "pair-hue"])
    h.add_argument("--bridge"); h.set_defaults(fn=cmd_home)
    sub.add_parser("token", help="print the device token").set_defaults(fn=cmd_token)
    sub.add_parser("doctor", help="check the setup").set_defaults(fn=cmd_doctor)
    args = ap.parse_args(argv)
    cfg = Config.load(args.home)
    cfg.ensure_dirs()
    if args.cmd in ("disable", "rollback") or (args.cmd == "plugins" and args.action in ("disable", "rollback") and not args.name):
        ap.error("plugin name required")
    return args.fn(cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
