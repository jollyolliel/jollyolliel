import json, shutil, threading, time, unittest, urllib.error, urllib.request
from helpers import HomeCase, HERE
from jarvisd import selfmod
from jarvisd.server import make_server


class ServerCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.cfg.sync_budget = 20
        self.srv, self.app = make_server(self.cfg)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def req(self, path, body=None, token="t0k", method=None, raw=False):
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        r = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data is not None else "GET"))
        if token:
            r.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                b = resp.read()
                return resp.status, (b if raw else json.loads(b)), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers


class ApiTests(ServerCase):
    def test_auth(self):
        self.assertEqual(self.req("/healthz", token=None)[0], 200)
        self.assertEqual(self.req("/v1/memory", token=None)[0], 401)
        self.assertEqual(self.req("/v1/memory", token="wrong")[0], 401)
        self.assertEqual(self.req("/v1/ask", {"text": "x"}, token="wrong")[0], 401)
        self.assertEqual(self.req("/", token=None, raw=True)[0], 200)            # web console shell

    def test_conversation_resumes_and_rotates(self):
        self.cfg.rotate_turns = 3
        s, a, _ = self.req("/v1/ask", {"text": "hello there", "channel": "voice"})
        self.assertEqual((s, a["status"]), (200, "done"))
        self.assertIn("resumed=False core=True", a["reply"])                       # first turn carries core memory
        b = self.req("/v1/ask", {"text": "again"})[1]
        self.assertIn("resumed=True core=False", b["reply"])                       # second turn resumes, no re-injection
        self.app.mem.core_set("Name: Sam")
        c = self.req("/v1/ask", {"text": "third"})[1]
        self.assertIn("resumed=True core=True", c["reply"])                        # core memory changed -> re-sent
        d = self.req("/v1/ask", {"text": "fourth"})[1]
        self.assertIn("resumed=False", d["reply"])                                 # rotated after 3 turns
        self.assertEqual(self.app.mem.thread_get("main")["turns"], 1)
        # separate threads keep separate Claude sessions
        e = self.req("/v1/ask", {"text": "side", "thread": "kitchen"})[1]
        self.assertIn("resumed=False", e["reply"])

    def test_lost_session_recovers(self):
        self.app.mem.thread_update("main", session_id="gone-session", turns=1)
        a = self.req("/v1/ask", {"text": "hi"})[1]
        self.assertTrue(a["ok"])
        self.assertIn("resumed=False", a["reply"])
        self.assertNotEqual(self.app.mem.thread_get("main")["session_id"], "gone-session")

    def test_errors_are_spoken_not_raised(self):
        a = self.req("/v1/ask", {"text": "please CRASH"})[1]
        self.assertEqual((a["status"], a["ok"]), ("error", False))
        self.assertIn("Sorry", a["speech"])
        self.assertEqual(self.req("/v1/ask", {"text": ""})[0], 400)

    def test_slow_job_goes_async_and_announces(self):
        self.cfg.sync_budget = 0.2
        self.req("/v1/events?client=esp")                                           # register client cursor
        a = self.req("/v1/ask", {"text": "SLOW please"})[1]
        self.assertEqual(a["status"], "pending")
        for _ in range(40):
            time.sleep(0.25)
            evs = self.req("/v1/events?client=esp")[1]["events"]
            if evs:
                break
        self.assertEqual(evs[0]["kind"], "result")
        self.assertIn("SLOW please", evs[0]["text"])
        self.assertTrue(self.req("/v1/jobs?id=" + a["job_id"])[1]["done"])

    def test_approvals_over_http(self):
        (self.cfg.pending_dir / "coin.py").write_text(
            'from jarvisd.toolkit import tool\n@tool("coin_flip","c")\ndef f(): return "heads"\n')
        selfmod.request_activation(self.cfg, self.app.mem, "coin", "flips coins")
        self.assertEqual(self.req("/v1/events?client=x")[1]["approvals"], 1)
        s, r, _ = self.req("/v1/approvals/accept", {})
        self.assertEqual((s, r["plugin"]), (200, "coin"))
        self.assertEqual(self.req("/v1/plugins")[1]["active"], ["coin"])
        self.assertEqual(self.req("/v1/approvals/accept", {})[0], 409)             # nothing left

    def test_voice_requires_config(self):
        self.assertEqual(self.req("/v1/voice", b"\0" * 4000)[0], 501)

    def test_memory_endpoint(self):
        self.app.mem.remember("The user keeps bees")
        self.assertEqual(self.req("/v1/memory?q=bees")[1]["memories"][0]["text"], "The user keeps bees")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg needed for the cmd TTS path")
class VoiceTests(ServerCase):
    env_extra = {
        "JARVIS_STT": "cmd", "JARVIS_TTS": "cmd",
        "JARVIS_STT_CMD": f"python3 {HERE / 'fake_stt.py'} {{wav}}",
        "JARVIS_TTS_CMD": f"python3 {HERE / 'fake_tts.py'} {{out}}",
    }

    def test_voice_roundtrip(self):
        pcm = b"\x01\x00" * 16000                                                    # 1 s of audio
        s, audio, h = self.req("/v1/voice", pcm, raw=True)
        self.assertEqual(s, 200)
        self.assertEqual(h["Content-Type"], "audio/L16;rate=16000")
        self.assertEqual(h["X-Jarvis-Status"], "done")
        self.assertIn("heard", h["X-Jarvis-Transcript"])
        self.assertIn("ECHO", h["X-Jarvis-Text"])
        self.assertGreater(len(audio), 16000)                                         # >0.5 s of 16 kHz s16le audio came back
        s, audio, h = self.req("/v1/voice", b"\0" * 100, raw=True)                    # too short -> empty, no LLM call
        self.assertEqual((len(audio), h["X-Jarvis-Status"]), (0, "empty"))
