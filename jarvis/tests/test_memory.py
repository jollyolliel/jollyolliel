import time
from helpers import HomeCase
from jarvisd.memory import Memory, fts_query


class MemoryTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.mem = Memory(self.cfg)

    def test_fts_query_is_safe(self):
        self.assertEqual(fts_query('what is "the" best AND/OR NEAR(x) coffee?'),
                         '"best" OR "near" OR "coffee"')   # stop words dropped, operators neutralised
        self.assertEqual(fts_query("the of a"), "")

    def test_remember_recall_forget(self):
        a = self.mem.remember("The user's favourite coffee is a flat white", "preference")
        self.assertFalse(a["duplicate"])
        self.assertTrue(self.mem.remember("The user's favourite coffee is a flat white")["duplicate"])
        self.mem.remember("Daughter Mira has a swimming lesson on Tuesdays", "person")
        hits = self.mem.recall("which coffee do I like?")
        self.assertEqual(hits[0]["id"], a["id"])
        self.assertEqual(self.mem.recall("Mira swimming")[0]["kind"], "person")
        self.assertEqual(self.mem.recall("quantum chromodynamics"), [])
        self.assertTrue(self.mem.forget(a["id"]))
        self.assertEqual(self.mem.recall("coffee"), [])      # FTS index is kept in sync on delete
        self.assertEqual(self.mem.count(), 1)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.mem.remember("   ")
        with self.assertRaises(ValueError):
            self.mem.remember("x" * 1001)

    def test_core_memory_cap_and_hash(self):
        h0 = self.mem.core_hash()
        self.mem.core_set("Name: Sam")
        self.mem.core_append("Lives in London")
        self.assertEqual(self.mem.core_get(), "Name: Sam\nLives in London")
        self.assertNotEqual(self.mem.core_hash(), h0)
        with self.assertRaises(ValueError):
            self.mem.core_set("x" * (self.cfg.core_max_chars + 1))

    def test_turn_search_and_threads(self):
        self.mem.log_turn("main", "voice", "plan a trip to Lisbon", "Sure, when?", "s1", 0.01, 5, True)
        self.assertEqual(self.mem.search_turns("Lisbon trip")[0]["reply"], "Sure, when?")
        self.mem.thread_update("main", session_id="abc", turns=2)
        self.assertEqual(self.mem.thread_get("main")["session_id"], "abc")
        self.assertEqual(self.mem.thread_get("other")["session_id"], None)

    def test_events_are_per_client_and_scheduled(self):
        self.assertEqual(self.mem.due_events("esp"), [])        # first poll never replays history
        self.mem.add_event("announce", "now")
        self.mem.add_event("reminder", "soon", due=time.time() + 1.0)
        self.assertEqual([e["text"] for e in self.mem.due_events("esp")], ["now"])
        self.assertEqual(self.mem.due_events("esp"), [])        # not delivered twice
        self.assertEqual([e["text"] for e in self.mem.due_events("web")], [])  # new client starts from now
        time.sleep(1.2)
        self.assertEqual([e["text"] for e in self.mem.due_events("esp")], ["soon"])
        self.assertEqual([e["text"] for e in self.mem.due_events("web")], ["soon"])

    def test_approval_lifecycle(self):
        eid = self.mem.add_event("approval", "approve x?", meta={"plugin": "x"})
        self.assertEqual([a["id"] for a in self.mem.pending_approvals()], [eid])
        self.mem.resolve_approval(eid, "approved")
        self.assertEqual(self.mem.pending_approvals(), [])
