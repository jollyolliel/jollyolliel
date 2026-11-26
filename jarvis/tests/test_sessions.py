import json, os, time
from helpers import HomeCase
from jarvisd import sessions


def write_session(cfg, sid, cwd, prompt, reply, title=None, age_s=3600):
    d = cfg.claude_home / "projects" / cwd.strip("/").replace("/", "-")
    d.mkdir(parents=True, exist_ok=True)
    recs = [
        {"type": "queue-operation", "operation": "enqueue", "sessionId": sid},
        {"type": "user", "cwd": cwd, "gitBranch": "main", "sessionId": sid, "message": {"role": "user", "content": prompt}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<system-reminder>skip me</system-reminder>"}},
        {"type": "assistant", "cwd": cwd, "sessionId": sid, "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": reply},
            {"type": "tool_use", "name": "Bash", "input": {}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}},
    ]
    if title:
        recs.append({"type": "ai-title", "sessionId": sid, "aiTitle": title})
    p = d / f"{sid}.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


class SessionTests(HomeCase):
    def test_list_read_and_filtering(self):
        write_session(self.cfg, "aaaa1111-0000", "/work/api", "Fix the login bug", "Found it in auth.py", title="Login bug fix", age_s=600)
        write_session(self.cfg, "bbbb2222-0000", "/work/web", "Add dark mode", "Done, see PR", age_s=7200)
        write_session(self.cfg, "cccc3333-0000", str(self.cfg.workspace), "I am jarvis", "yes", age_s=60)
        rows = sessions.list_sessions(self.cfg)
        self.assertEqual([r["id"][:4] for r in rows], ["aaaa", "bbbb"])          # newest first, Jarvis's own hidden
        self.assertEqual(rows[0]["title"], "Login bug fix")
        self.assertEqual(rows[1]["title"], "Add dark mode")                       # falls back to first prompt
        self.assertEqual([r["id"][:4] for r in sessions.list_sessions(self.cfg, query="dark")], ["bbbb"])
        self.assertEqual(len(sessions.list_sessions(self.cfg, include_self=True)), 3)
        text = sessions.read_session(self.cfg, "aaaa")
        self.assertIn("UNTRUSTED", text)
        self.assertIn("[user] Fix the login bug", text)
        self.assertIn("[assistant] Found it in auth.py", text)
        self.assertNotIn("skip me", text)
        self.assertNotIn("hmm", text)                                              # thinking is never exposed

    def test_lookup_errors(self):
        write_session(self.cfg, "dead0001", "/w", "p", "r")
        write_session(self.cfg, "dead0002", "/w", "p", "r")
        with self.assertRaises(ValueError):
            sessions.find_session(self.cfg, "dead")                                # ambiguous
        with self.assertRaises(FileNotFoundError):
            sessions.find_session(self.cfg, "zzzz")
        with self.assertRaises(ValueError):
            sessions.find_session(self.cfg, "../../etc/passwd")

    def test_send_guards(self):
        write_session(self.cfg, "live0001", "/w", "p", "r", age_s=5)
        with self.assertRaisesRegex(RuntimeError, "active"):
            sessions.queue_message(self.cfg, "live0001", "hi")                      # busy -> needs force
        write_session(self.cfg, "gone0001", "/definitely/not/here", "p", "r")
        with self.assertRaisesRegex(RuntimeError, "does not exist"):
            sessions.queue_message(self.cfg, "gone0001", "hi")
        write_session(self.cfg, "self0001", str(self.cfg.workspace), "p", "r")
        with self.assertRaisesRegex(ValueError, "own session"):
            sessions.queue_message(self.cfg, "self0001", "hi")
