#!/usr/bin/env python3
"""A stand-in for the `claude` CLI that speaks just enough stream-json for jarvisd's tests."""
import json, sys, time, uuid

args = sys.argv[1:]
prompt = sys.stdin.read()
resume = args[args.index("--resume") + 1] if "--resume" in args else None
user_text = prompt.split("</jarvis_context>")[-1].strip()
sid = resume or str(uuid.uuid4())

def emit(o): print(json.dumps(o), flush=True)

if "CRASH" in user_text:
    sys.exit(3)
if resume == "gone-session":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True,
          "result": "No conversation found with session ID: gone-session", "session_id": sid})
    sys.exit(1)
if "SLOW" in user_text:
    time.sleep(1.5)
if "--output-format" in args and args[args.index("--output-format") + 1] == "json":
    print(json.dumps({"type": "result", "is_error": "FAILJOB" in prompt, "result": f"JSON-DONE: {user_text[-60:]}", "session_id": sid}))
    sys.exit(0)
emit({"type": "system", "subtype": "init", "session_id": sid, "tools": [],
      "mcp_servers": [{"name": "jarvis", "status": "connected"}]})
if "SAYTEST" in user_text:
    emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "mcp__jarvis__say",
                                                         "input": {"text": "Okay, looking into that."}}]}})
    time.sleep(0.3)
reply = f"ECHO resumed={bool(resume)} core={'core memory' in prompt}: {user_text}"
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}})
emit({"type": "result", "subtype": "success", "is_error": False, "result": reply,
      "session_id": sid, "total_cost_usd": 0.001, "num_turns": 1})
