"""HTTP API for the ESP32 (and the web console). Standard library only."""
from __future__ import annotations

import hmac
import json
import queue
import re
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__, builtin, selfmod, worker  # noqa: F401
from . import schedule as sched
from .mcp_server import handle as mcp_handle
from .audit import audit
from .config import Config
from .memory import Memory
from .runner import ClaudeRunner
from .speech import RATE, Speech, SpeechError
from .textutil import clean_for_speech, extract_links
from .toolkit import set_context
from .web import PAGE

MAX_BODY = 4 * 1024 * 1024   # ~2 minutes of 16 kHz audio


@dataclass
class Job:
    id: str
    done: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    result: dict[str, Any] | None = None
    announce: bool = False
    said: list = field(default_factory=list)
    on_say: Any = None


class App:
    def __init__(self, cfg: Config):
        cfg.ensure_dirs()
        cfg.ensure_token()
        self.cfg = cfg
        self.mem = Memory(cfg)
        set_context(cfg, self.mem)
        self.runner = ClaudeRunner(cfg, self.mem)
        self.speech = Speech(cfg)
        self.jobs: dict[str, Job] = {}
        from .toolkit import ctx
        self.work = ctx().work
        self._stop = threading.Event()

    # -- conversation -------------------------------------------------------
    def _shape(self, res) -> dict[str, Any]:
        if res.ok:
            reply = res.text or "Done."
            return {"status": "done", "ok": True, "reply": reply, "speech": clean_for_speech(reply),
                    "links": extract_links(reply), "ms": res.ms, "cost": res.cost, "tools": res.tools}
        err = res.error or res.text or "unknown error"
        return {"status": "error", "ok": False, "reply": "Sorry, I hit a problem and couldn't finish that.",
                "speech": "Sorry, I hit a problem and couldn't finish that.", "error": err[:400],
                "links": [], "ms": res.ms, "tools": res.tools}

    def _say(self, job: Job, text: str) -> None:
        if not text:
            return
        with job.lock:
            job.said.append(text)
            if job.announce:                      # the caller already hung up: queue it for the device
                self.mem.add_event("say", text)
            elif job.on_say:
                job.on_say(text)

    def _run_job(self, job: Job, text: str, thread: str, channel: str) -> None:
        try:
            out = self._shape(self.runner.ask(text, thread, channel, on_say=lambda t: self._say(job, t)))
            out["said"] = list(job.said)
        except Exception as exc:  # noqa: BLE001 - never let a worker thread die silently
            out = {"status": "error", "ok": False, "reply": "Sorry, something broke.", "speech": "Sorry, something broke.",
                   "error": f"{type(exc).__name__}: {exc}", "links": []}
        with job.lock:
            job.result = out
            job.done.set()
            if job.announce:
                self.mem.add_event("result", out["speech"], meta={"job": job.id, "links": out.get("links", [])})

    def ask(self, text: str, thread: str = "main", channel: str = "text", budget: float | None = None,
            on_say=None) -> dict[str, Any]:
        job = Job(uuid.uuid4().hex[:8])
        job.on_say = on_say
        self.jobs[job.id] = job
        for old in [k for k, j in self.jobs.items() if j.done.is_set() and k != job.id][:-20]:
            self.jobs.pop(old, None)
        threading.Thread(target=self._run_job, args=(job, text, thread, channel), daemon=True).start()
        if job.done.wait(self.cfg.sync_budget if budget is None else budget):
            return {**job.result, "job_id": job.id}
        with job.lock:
            if job.done.is_set():
                return {**job.result, "job_id": job.id}
            job.announce = True
        msg = "Working on it. I'll tell you when I'm done."
        return {"status": "pending", "ok": True, "reply": msg, "speech": msg, "links": [], "job_id": job.id,
                "said": list(job.said)}

    # -- scheduler ----------------------------------------------------------------
    def tick_schedules(self, now: float | None = None) -> int:
        now = now or time.time()
        fired = 0
        for sc in self.work.sched_due(now):
            kind, _ = sched.normalize(sc["spec"])
            overdue = now - (sc["next_run"] or now)
            try:
                nxt = sched.next_run(sc["spec"], now, self.cfg.tz, last_run=now)
            except Exception:  # noqa: BLE001
                nxt = None
            self.work.sched_mark(sc["id"], now, nxt)           # mark first so a crash can never double-fire
            if overdue > 3600 and kind != "once":
                continue                                        # server was off for ages: skip the stale run
            fired += 1
            audit(self.cfg, "schedule_fire", name=sc["name"], mode=sc["mode"])
            if sc["mode"] == "say":
                self.mem.add_event("scheduled", sc["prompt"])
            elif sc["mode"] == "task":
                try:
                    worker.start(self.cfg, self.mem, self.work, "general", sc["name"], sc["prompt"])
                except Exception as exc:  # noqa: BLE001
                    self.mem.add_event("scheduled", f"I couldn't start the scheduled task {sc['name']}: {exc}")
            else:
                threading.Thread(target=self._scheduled_ask, args=(sc,), daemon=True).start()
        return fired

    def _scheduled_ask(self, sc: dict) -> None:
        out = self.ask(f"[Scheduled job '{sc['name']}' - the user is not speaking to you; "
                       f"run it and speak the result] {sc['prompt']}", "sched", "voice", budget=3600)
        self.mem.add_event("scheduled", out["speech"])

    def start_background(self) -> None:
        def loop() -> None:
            while not self._stop.wait(15):
                try:
                    self.tick_schedules()
                except Exception as exc:  # noqa: BLE001
                    print("[scheduler]", exc)
        threading.Thread(target=loop, daemon=True, name="scheduler").start()


class Handler(BaseHTTPRequestHandler):
    server_version = "jarvisd/" + __version__
    protocol_version = "HTTP/1.1"
    app: App

    def log_message(self, fmt, *args):  # quieter, no secrets in query strings
        print("[http]", self.address_string(), (fmt % args).split("?")[0])

    # -- helpers --------------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: Any) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _authed(self) -> bool:
        got = self.headers.get("Authorization", "")
        if got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip(), self.app.cfg.token):
            return True
        time.sleep(0.4)  # blunt brute-force speed bump
        self._json(401, {"error": "unauthorized"})
        return False

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("body too large")
        return self.rfile.read(n) if n else b""

    def _body_json(self) -> dict[str, Any]:
        raw = self._body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _audio(self, pcm: bytes, text: str, status: str, extra: dict[str, str] | None = None) -> None:
        hdr = {"X-Jarvis-Status": status, "X-Jarvis-Text": urllib.parse.quote(text[:600])}
        hdr.update(extra or {})
        self._send(200, pcm, f"audio/L16;rate={RATE}", hdr)

    def _speak_stream(self, text: str) -> bool:
        """Synthesize `text` a sentence at a time and write it to the open response. False if the client left."""
        parts = [p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p]
        merged: list[str] = []
        for p in parts:
            if merged and len(merged[-1]) < 40:
                merged[-1] += " " + p
            else:
                merged.append(p)
        try:
            for chunk in merged:
                pcm = self.app.speech.synthesize(chunk)
                self.wfile.write(pcm)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return False
        except SpeechError as exc:
            print("[tts]", exc)
        return True

    def _voice_stream(self, transcript: str) -> None:
        """Respond with audio as it becomes available: say() acknowledgements first, then the answer.
        No Content-Length: the body ends when the connection closes (simple for the ESP32 to play)."""
        q: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: q.put(("final", self.app.ask(
            transcript, "main", "voice", on_say=lambda t: q.put(("say", t))))), daemon=True).start()
        self.send_response(200)
        self.send_header("Content-Type", f"audio/L16;rate={RATE}")
        self.send_header("X-Jarvis-Transcript", urllib.parse.quote(transcript[:300]))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        spoke = False
        while True:
            kind, val = q.get()
            if kind == "say":
                spoke = True
                if not self._speak_stream(clean_for_speech(val, 300)):
                    return
                continue
            if val["status"] == "pending" and spoke:
                return                                           # already acknowledged; the result arrives as an event
            self._speak_stream(val["speech"])
            return

    # -- routing ----------------------------------------------------------------
    def do_GET(self) -> None:
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if u.path == "/healthz":
                return self._json(200, {"ok": True, "version": __version__})
            if not self._authed():
                return
            if u.path == "/v1/companion/poll":
                name = q.get("name", ["laptop"])[0][:40]
                end = time.time() + min(float(q.get("wait", ["20"])[0]), 30)
                while True:
                    self.app.work.companion_seen(name)
                    job = self.app.work.claim_job("laptop")
                    if job or time.time() >= end:
                        break
                    time.sleep(1)
                return self._json(200, {"job": {k: job[k] for k in ("id", "kind", "title", "prompt", "cwd")} if job else None})
            if u.path == "/v1/events":
                client = q.get("client", ["default"])[0]
                end = time.time() + min(float(q.get("wait", ["0"])[0]), 25)
                while True:
                    evs = self.app.mem.due_events(client)
                    if evs or time.time() >= end:
                        break
                    time.sleep(0.5)
                return self._json(200, {"events": [{"id": e["id"], "kind": e["kind"], "text": e["text"],
                                                    "links": e["meta"].get("links", [])} for e in evs],
                                        "approvals": len(self.app.mem.pending_approvals())})
            if u.path.startswith("/v1/events/") and u.path.endswith("/audio"):
                ev = self.app.mem.get_event(int(u.path.split("/")[3]))
                if not ev:
                    return self._json(404, {"error": "no such event"})
                return self._audio(self.app.speech.synthesize(clean_for_speech(ev["text"])), ev["text"], "ok")
            if u.path == "/v1/jobs":
                j = self.app.jobs.get(q.get("id", [""])[0])
                return self._json(200, {"done": bool(j and j.done.is_set()), "result": j.result if j else None})
            if u.path == "/v1/plugins":
                return self._json(200, {**selfmod.list_plugins(self.app.cfg), "mode": self.app.cfg.self_mod,
                                        "approvals": self.app.mem.pending_approvals()})
            if u.path == "/v1/tasks":
                return self._json(200, {"tasks": self.app.work.jobs_list(20), "companions": self.app.work.companion_online(),
                                        "todos": self.app.work.todo_list("open"), "schedules": self.app.work.sched_list()})
            if u.path == "/v1/memory":
                m = self.app.mem
                query = q.get("q", [""])[0]
                return self._json(200, {"core": m.core_get(), "count": m.count(),
                                        "memories": m.recall(query, 20, touch=False) if query else m.recent(20)})
            return self._json(404, {"error": "not found"})
        except SpeechError as exc:
            return self._json(502, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if not self._authed():
            return
        app = self.app
        try:
            if u.path == "/v1/ask":
                body = self._body_json()
                text = str(body.get("text", "")).strip()
                if not text:
                    return self._json(400, {"error": "text required"})
                return self._json(200, app.ask(text[:4000], str(body.get("thread", "main"))[:40],
                                               "voice" if body.get("channel") == "voice" else "text"))
            if u.path == "/v1/voice":
                if not (app.speech.stt_enabled and app.speech.tts_enabled):
                    return self._json(501, {"error": "voice needs JARVIS_STT and JARVIS_TTS (see README)"})
                audio = self._body()
                if len(audio) < 3200:  # < 0.1 s
                    return self._audio(b"", "", "empty")
                transcript = app.speech.transcribe(audio)
                if not transcript.strip():
                    return self._audio(b"", "", "empty")
                return self._voice_stream(transcript)
            if u.path == "/mcp":     # lets other Claude sessions (anywhere) use notes / to-dos / memory
                resp = mcp_handle(self._body_json(), "external")
                if resp is None:
                    return self._send(202, b"", "application/json")
                return self._json(200, resp)
            if u.path == "/v1/companion/result":
                body = self._body_json()
                job = app.work.job_get(str(body.get("id", "")))
                if not job or job["where_"] != "laptop":
                    return self._json(404, {"error": "no such laptop job"})
                worker.finish(app.cfg, app.mem, app.work, job, bool(body.get("ok")), str(body.get("result", ""))[:20000])
                return self._json(200, {"ok": True})
            if u.path == "/v1/speak":
                body = self._body_json()
                return self._audio(app.speech.synthesize(str(body.get("text", ""))[:1000]), str(body.get("text", "")), "ok")
            if u.path in ("/v1/approvals/accept", "/v1/approvals/decline"):
                body = self._body_json()
                eid = int(body["id"]) if body.get("id") is not None else None
                try:
                    if u.path.endswith("accept"):
                        r = selfmod.approve(app.cfg, app.mem, eid)
                        text = f"Approved. {r['plugin']} is now live."
                    else:
                        r = selfmod.decline(app.cfg, app.mem, eid)
                        text = f"Declined {r['declined']}."
                except (LookupError, ValueError, PermissionError) as exc:
                    text = str(exc) if not isinstance(exc, LookupError) else "Nothing is waiting for approval."
                    if q.get("audio") == ["1"] and app.speech.tts_enabled:
                        return self._audio(app.speech.synthesize(text), text, "error")
                    return self._json(409, {"ok": False, "error": text, "text": text})
                if q.get("audio") == ["1"] and app.speech.tts_enabled:
                    return self._audio(app.speech.synthesize(text), text, "ok")
                return self._json(200, {"ok": True, "text": text, **r})
            if u.path == "/v1/plugins/disable":
                return self._json(200, {"text": selfmod.disable(app.cfg, str(self._body_json().get("name", "")))})
            return self._json(404, {"error": "not found"})
        except SpeechError as exc:
            return self._json(502, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            return self._json(400, {"error": f"{type(exc).__name__}: {exc}"})
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})


def make_server(cfg: Config) -> tuple[ThreadingHTTPServer, App]:
    app = App(cfg)
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = ThreadingHTTPServer((cfg.host, cfg.port), handler)
    srv.daemon_threads = True
    return srv, app


def serve(cfg: Config) -> None:
    srv, app = make_server(cfg)
    audit(cfg, "server_start", port=cfg.port, model=cfg.model, self_mod=cfg.self_mod)
    print(f"jarvisd {__version__} listening on http://{cfg.host}:{cfg.port}  (model={cfg.model}, self_mod={cfg.self_mod})")
    print(f"device token is stored at {cfg.home / 'token'}" if not __import__('os').environ.get("JARVIS_TOKEN") else "device token from JARVIS_TOKEN")
    print(f"voice: stt={cfg.stt or 'off'} tts={cfg.tts or 'off'}")
    app.start_background()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
