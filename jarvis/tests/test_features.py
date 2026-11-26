import http.server, json, os, shutil, subprocess, sys, threading, time, unittest
from unittest import mock
from helpers import HomeCase, HERE, ROOT
from test_server import ServerCase
from jarvisd import home, schedule, worker
from jarvisd.memory import Memory
from jarvisd.work import Work
from jarvisd.toolkit import REGISTRY, call_tool, set_context
from jarvisd import builtin  # noqa: F401


def wait_for(fn, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    return None


class ScheduleParsing(unittest.TestCase):
    def test_specs(self):
        import datetime as dt
        from zoneinfo import ZoneInfo
        z = ZoneInfo("Europe/London")
        a = dt.datetime(2026, 11, 26, 9, 0, tzinfo=z).timestamp()   # Thursday
        f = lambda s: dt.datetime.fromtimestamp(schedule.next_run(s, a, "Europe/London"), z).strftime("%a %H:%M")  # noqa: E731
        self.assertEqual(f("daily 07:30"), "Fri 07:30")
        self.assertEqual(f("weekdays 08:00"), "Fri 08:00")
        self.assertEqual(f("weekends 09:30"), "Sat 09:30")
        self.assertEqual(f("weekly sun 18:00"), "Sun 18:00")
        self.assertEqual(f("*/15 * * * *"), "Thu 09:15")
        self.assertEqual(schedule.next_run("every 2 hours", a, "UTC", last_run=a), a + 7200)
        self.assertIsNone(schedule.next_run("once 2020-01-01 10:00", a, "UTC"))
        for bad in ("every 10 seconds", "99 * * * *", "sometimes", "1 2 3"):
            with self.assertRaises(ValueError):
                schedule.normalize(bad)


class ToolTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.mem = Memory(self.cfg)
        set_context(self.cfg, self.mem)
        self.work = Work(self.mem)
        self.addCleanup(set_context, None, None)

    def test_todos_and_due_reminder(self):
        self.assertIn("#1", call_tool("todo_add", {"text": "buy oat milk", "priority": 3, "list": "shopping"}))
        call_tool("todo_add", {"text": "call the plumber", "due": "2999-01-01 09:00"})
        rows = json.loads(call_tool("todo_list", {}))
        self.assertEqual([r["text"] for r in rows], ["buy oat milk", "call the plumber"])    # high priority first
        self.assertEqual(call_tool("todo_done", {"id": 1}), "done")
        self.assertEqual(len(json.loads(call_tool("todo_list", {}))), 1)
        self.assertEqual(len(json.loads(call_tool("todo_list", {"status": "all"}))), 2)
        ev = self.mem.get_event(1)
        self.assertEqual(ev["kind"], "reminder")                                              # the due to-do queued a reminder
        self.assertGreater(ev["due"], time.time() + 1e6)

    def test_notes_mailbox(self):
        call_tool("notes_post", {"to": "Worker", "text": "check sources", "from": "jarvis"})
        call_tool("notes_post", {"to": "any", "text": "hello all", "from": "laptop"})
        got = json.loads(call_tool("notes_read", {"for": "worker"}))
        self.assertEqual([n["text"] for n in got], ["check sources", "hello all"])
        self.assertEqual(call_tool("notes_read", {"for": "worker"}), "no notes")                # already read
        self.assertEqual(len(json.loads(call_tool("notes_read", {"for": "worker", "all": True}))), 2)
        self.assertEqual(self.work.note_count("worker"), 0)                                   # reading marks as read

    def test_schedule_tools(self):
        self.assertIn("scheduled", call_tool("schedule_add", {"name": "Morning", "spec": "daily 07:30", "text": "brief me"}))
        self.assertEqual(json.loads(call_tool("schedule_list", {}))[0]["name"], "morning")
        call_tool("schedule_pause", {"name": "morning"})
        self.assertFalse(json.loads(call_tool("schedule_list", {}))[0]["enabled"])
        with self.assertRaises(ValueError):
            call_tool("schedule_add", {"name": "x", "spec": "once 2001-01-01 00:00", "text": "t"})
        self.assertEqual(call_tool("schedule_remove", {"name": "morning"}), "removed")

    def test_external_toolset_is_small(self):
        from jarvisd.mcp_server import visible_tools
        ext = set(visible_tools("external"))
        self.assertIn("notes_post", ext)
        for forbidden in ("local_session_send", "plugin_request_activation", "lights_set", "task_start", "say", "forget"):
            self.assertNotIn(forbidden, ext)


class FakeDevices:
    """Tiny fake Sonos (UPnP SOAP) + Hue (CLIP v2) servers on localhost."""
    def __init__(self):
        self.sonos = {"vol": 20, "state": "PAUSED_PLAYBACK", "calls": []}
        self.hue_puts, self.hue_keys = [], []
        outer = self

        class Sonos(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                act = self.headers["SOAPACTION"].strip('"').split("#")[1]
                outer.sonos["calls"].append(act)
                if act == "SetVolume":
                    outer.sonos["vol"] = int(body.split("<DesiredVolume>")[1].split("<")[0])
                if act == "Play": outer.sonos["state"] = "PLAYING"
                if act == "Pause": outer.sonos["state"] = "PAUSED_PLAYBACK"
                inner = {"GetVolume": f"<CurrentVolume>{outer.sonos['vol']}</CurrentVolume>",
                         "GetTransportInfo": f"<CurrentTransportState>{outer.sonos['state']}</CurrentTransportState>",
                         "GetPositionInfo": "<TrackMetaData>&lt;DIDL&gt;&lt;dc:title&gt;Song &amp;amp; Dance&lt;/dc:title&gt;&lt;dc:creator&gt;The Band&lt;/dc:creator&gt;&lt;/DIDL&gt;</TrackMetaData>"}.get(act, "")
                out = f"<s:Envelope><s:Body><u:{act}Response>{inner}</u:{act}Response></s:Body></s:Envelope>".encode()
                self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

        class Hue(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _send(self, obj):
                out = json.dumps(obj).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
            def do_GET(self):
                outer.hue_keys.append(self.headers.get("hue-application-key"))
                data = {"/clip/v2/resource/light": [{"id": "L1", "metadata": {"name": "Desk lamp"}, "on": {"on": False}, "dimming": {"brightness": 40}}],
                        "/clip/v2/resource/room": [{"id": "R1", "metadata": {"name": "Living room"}, "services": [{"rtype": "grouped_light", "rid": "G1"}]}],
                        "/clip/v2/resource/zone": [],
                        "/clip/v2/resource/scene": [{"id": "S1", "metadata": {"name": "Relax"}, "group": {"rid": "R1"}}]}.get(self.path, [])
                self._send({"errors": [], "data": data})
            def do_PUT(self):
                outer.hue_puts.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self._send({"errors": [], "data": [{}]})

        self.servers = []
        for h in (Sonos, Hue):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.servers.append(srv)
        self.sonos_port, self.hue_port = (s.server_address[1] for s in self.servers)

    def close(self):
        for s in self.servers:
            s.shutdown(); s.server_close()


class HomeTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.dev = FakeDevices()
        self.addCleanup(self.dev.close)
        home.save_home(self.cfg, {"sonos": {"Living Room": f"127.0.0.1:{self.dev.sonos_port}"},
                                  "hue": {"bridge": f"http://127.0.0.1:{self.dev.hue_port}", "key": "k3y"}})

    def test_sonos(self):
        c = self.cfg
        self.assertIn("paused playback", home.sonos_control(c, None, "status"))
        home.sonos_control(c, "living", "play")
        self.assertEqual(self.dev.sonos["state"], "PLAYING")
        self.assertIn("'Song & Dance' by The Band", home.sonos_control(c, "Living Room", "now_playing"))
        home.sonos_control(c, None, "volume_set", 35)
        home.sonos_control(c, None, "volume_up")
        self.assertEqual(self.dev.sonos["vol"], 45)
        home.sonos_control(c, None, "volume_set", 500)
        self.assertEqual(self.dev.sonos["vol"], 100)                                           # clamped
        with self.assertRaises(home.HomeError):
            home.sonos_control(c, "garage", "play")                                            # unknown room names the known ones
        with self.assertRaises(home.HomeError):
            home.sonos_control(c, None, "explode")

    def test_hue(self):
        h = home.Hue(self.cfg)
        self.assertEqual(h.lights()[0]["metadata"]["name"], "Desk lamp")
        h.set("living room", on=True, brightness=30, warmth_kelvin=2700)                       # a room -> grouped_light
        path, body = self.dev.hue_puts[-1]
        self.assertEqual(path, "/clip/v2/resource/grouped_light/G1")
        self.assertEqual((body["on"], body["dimming"]), ({"on": True}, {"brightness": 30.0}))
        self.assertEqual(body["color_temperature"]["mirek"], 370)
        h.set("desk", color="blue")                                                            # partial light name
        self.assertEqual(self.dev.hue_puts[-1][0], "/clip/v2/resource/light/L1")
        h.set(None, on=False)                                                                  # no name = all lights
        h.activate_scene("relax")
        self.assertEqual(self.dev.hue_puts[-1], ("/clip/v2/resource/scene/S1", {"recall": {"action": "active"}}))
        self.assertEqual(set(self.dev.hue_keys), {"k3y"})
        for bad in (lambda: h.set("garage", on=True), lambda: h.set("desk", color="beige"), lambda: h.set("desk")):
            with self.assertRaises(home.HomeError):
                bad()

    def test_unconfigured(self):
        (self.cfg.home / "home.json").unlink()
        with self.assertRaises(home.HomeError):
            home.Hue(self.cfg)
        with self.assertRaises(home.HomeError):
            home.sonos_control(self.cfg, None, "play")


class FeatureServerTests(ServerCase):
    env_extra = {"JARVIS_STT": "cmd", "JARVIS_TTS": "cmd",
                 "JARVIS_STT_CMD": f"python3 {HERE / 'fake_stt.py'} {{wav}}",
                 "JARVIS_TTS_CMD": f"python3 {HERE / 'fake_tts.py'} {{out}}"}

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg needed")
    def test_voice_streams_say_before_final_answer(self):
        log = self.tmp / "tts.log"
        with mock.patch.dict(os.environ, {"TTS_LOG": str(log)}):
            # the fake STT says "heard N frames"; make the transcript trigger the fake claude's say()
            with mock.patch("jarvisd.speech.Speech.transcribe", return_value="SAYTEST please"):
                s, audio, h = self.req("/v1/voice", b"\x01\x00" * 16000, raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(h["Connection"].lower(), "close")
        self.assertNotIn("Content-Length", h)                                                  # streamed, ends on close
        spoken = log.read_text().strip().splitlines()
        self.assertEqual(spoken[0], "Okay, looking into that.")                                # the acknowledgement came first
        self.assertIn("ECHO", spoken[1])
        self.assertGreater(len(audio), 20000)

    def test_ask_reports_what_it_said(self):
        out = self.req("/v1/ask", {"text": "SAYTEST go"})[1]
        self.assertEqual(out["said"], ["Okay, looking into that."])

    def test_say_after_hangup_becomes_event(self):
        self.cfg.sync_budget = 0.1
        self.req("/v1/events?client=esp")
        out = self.req("/v1/ask", {"text": "SAYTEST SLOW go"})[1]
        self.assertEqual(out["status"], "pending")
        evs = wait_for(lambda: [e for e in self.req("/v1/events?client=esp")[1]["events"] if e["kind"] == "say"])
        self.assertTrue(evs)

    def test_scheduler(self):
        w = self.app.work
        now = time.time()
        w.sched_add("say-one", "every 1 hours", "Stretch time", "say", now - 5)
        w.sched_add("ask-one", "daily 07:30", "SCHEDASK give the briefing", "ask", now - 5)
        w.sched_add("stale", "daily 07:30", "should be skipped", "say", now - 7200)
        w.sched_add("once-one", "once 2999-01-01 10:00", "future", "say", now - 5)
        self.req("/v1/events?client=esp")
        self.assertEqual(self.app.tick_schedules(now), 3)                                      # stale one skipped, not fired
        self.assertEqual(self.app.tick_schedules(now), 0)                                      # no double fire
        got = []
        end = time.time() + 15
        while time.time() < end and len(got) < 3:
            got += [e["text"] for e in self.req("/v1/events?client=esp")[1]["events"]]
            time.sleep(0.3)
        self.assertIn("Stretch time", got)
        self.assertTrue(any("SCHEDASK" in t for t in got))
        rows = {s["name"]: s for s in w.sched_list()}
        self.assertGreater(rows["say-one"]["next_run"], now + 3000)
        self.assertGreater(rows["stale"]["next_run"], now)                                     # rescheduled without firing

    def test_external_mcp_notes(self):
        rpc = lambda m, p=None: self.req("/mcp", {"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}})[1]  # noqa: E731
        names = {t["name"] for t in rpc("tools/list")["result"]["tools"]}
        self.assertIn("notes_post", names)
        self.assertNotIn("local_session_send", names)
        r = rpc("tools/call", {"name": "notes_post", "arguments": {"to": "jarvis", "text": "CMS build is green", "from": "laptop-claude"}})
        self.assertFalse(r["result"]["isError"])
        self.assertEqual(self.app.work.note_read("jarvis")[0]["frm"], "laptop-claude")
        self.assertTrue(rpc("tools/call", {"name": "lights_set", "arguments": {"on": True}})["result"]["isError"])
        self.assertEqual(self.req("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})[0], 202)
        self.assertEqual(self.req("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token="bad")[0], 401)

    def test_server_worker_job(self):
        r = worker.start(self.cfg, self.app.mem, self.app.work, "research", "Heat pumps", "compare heat pumps", "auto")
        self.assertEqual(r["where"], "server")                                                 # laptop offline -> server
        job = wait_for(lambda: (j := self.app.work.job_get(r["id"]))["status"] in ("done", "failed") and j)
        self.assertEqual(job["status"], "done")
        self.assertIn("compare heat pumps", job["prompt"])
        self.assertIn("research/heat-pumps.md", job["prompt"])
        self.req("/v1/events?client=x")                                                         # register, then look at notes
        self.assertIn("Heat pumps", self.app.work.note_read("user")[0]["text"])
        with self.assertRaises(RuntimeError):
            worker.start(self.cfg, self.app.mem, self.app.work, "build", "x", "y", "laptop")   # laptop offline
        with self.assertRaises(RuntimeError):
            worker.start(self.cfg, self.app.mem, self.app.work, "build", "x", "y", "cloud")    # no cloud worker configured

    def test_laptop_companion_end_to_end(self):
        env = dict(os.environ, JARVIS_URL=self.base, JARVIS_TOKEN="t0k")
        proc = subprocess.Popen([sys.executable, str(ROOT / "companion" / "jarvis_companion.py"), "--workdir", str(self.tmp / "lw"),
                                 "--claude", str(HERE / "fake_claude.py"), "--name", "testbox"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))
        self.assertTrue(wait_for(lambda: self.app.work.companion_online(), 15))                 # heartbeat shows the laptop on
        r = worker.start(self.cfg, self.app.mem, self.app.work, "general", "Laptop job", "do a thing on the laptop", "auto")
        self.assertEqual(r["where"], "laptop")
        job = wait_for(lambda: (j := self.app.work.job_get(r["id"]))["status"] in ("done", "failed") and j, 30)
        self.assertEqual((job["status"], job["where_"]), ("done", "laptop"))
        self.assertIn("JSON-DONE", job["result"])
        self.assertIn("Laptop job", self.app.work.note_read("user")[0]["text"])


if __name__ == "__main__":
    unittest.main()
