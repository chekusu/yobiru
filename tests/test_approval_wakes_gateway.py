"""Approval wakes on the gateway (0.7.39): the bot whose agent opened an approval drop is woken when the owner's device
writes the answer, so the owner never has to go back and say "I signed". The bot's native binding registers the drop
(one bot per drop), the answer ends a held read of the drop at once, the bot's connector lists the drop id and records
its wake in a ledger it shares with the hosted wake, and the hosted wake sends `yobiru.approval` with drop ids only.

Real bot_gateway.py subprocesses with their maintenance sweep, a loopback webhook, synthetic identities.
"""
import base64
import hashlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from support.public_harness import C, FriendsGateway
from test_friends_hosted_wake import LIMITS, SECRET, Receiver


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class ApprovalWakeGatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="yobiru approval wakes ")
        cls.gw = FriendsGateway(Path(cls._tmp.name), limits=dict(LIMITS, hosted_wake_settle_seconds=1)).start()
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.gw.stop()
        cls._tmp.cleanup()

    def bot(self):
        type(self).n += 1
        self.handle = "aw%s%d" % (hashlib.sha256(self.id().encode()).hexdigest()[:10], self.n)
        bot_id = self.gw.bot(self.handle)
        token, worker_id = self.gw.native(bot_id)
        return bot_id, token, worker_id

    def drop(self):
        did = b64u(hashlib.sha256(os.urandom(32)).digest())[:32]
        status, kind, raw = C.post_raw(self.gw.url, "/v1/approval-drops/%s/ask" % did, b64u(os.urandom(48)).encode(),
                                       {"Content-Type": "text/plain"})
        self.assertEqual(201, status, raw)
        return did

    def answer(self, did):
        status, kind, raw = C.post_raw(self.gw.url, "/v1/approval-drops/%s/answer" % did,
                                       b64u(os.urandom(48)).encode(), {"Content-Type": "text/plain"})
        self.assertEqual(201, status, raw)

    def watch(self, did, token):
        return self.gw.call("POST", "/v1/approval-drops/%s/watch" % did, {}, token)

    def connector(self, bot_id, worker_id):
        return self.gw.ok("POST", "/v1/owner/bots/%s/workers/%s/connector" % (bot_id, worker_id), {},
                          self.gw.owner_token)["token"]

    def listing(self, token):
        return self.gw.ok("GET", "/v1/connector/jobs", None, token)

    def test_the_bots_own_agent_registers_a_drop_once(self):
        bot_id, token, _ = self.bot()
        did = self.drop()
        status, obj = self.watch(did, token)
        self.assertEqual(201, status, obj)
        self.assertEqual((obj["bot_id"], obj["duplicate"], obj["answered"], obj["wake_routes"]),
                         (bot_id, False, False, []), "no connector and no hosted wake yet: nothing to wake it")
        status, again = self.watch(did, token)
        self.assertEqual((200, True), (status, again["duplicate"]), again)
        other_bot, other_token, _ = self.bot()
        status, refused = self.watch(did, other_token)
        self.assertEqual((409, "already_watched"), (status, refused["error"]), "one bot per drop")
        missing = b64u(os.urandom(24))[:32]
        self.assertEqual(404, self.watch(missing, token)[0], "only an open drop")
        self.assertEqual(401, self.watch(did, None)[0])
        source = self.gw.source_for(bot_id)
        self.assertEqual(401, self.watch(did, source)[0], "a native binding credential only")
        self.assertEqual(400, self.gw.call("POST", "/v1/approval-drops/%s/watch" % did, {"bot_id": bot_id},
                                           token)[0], "the credential names the bot")

    def test_a_held_read_ends_when_the_owner_answers(self):
        did = self.drop()
        timer = threading.Timer(0.5, self.answer, args=(did,))
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        status, obj = C.api_call(self.gw.url, "GET", "/v1/approval-drops/%s?wait=10" % did, timeout=20)
        took = time.monotonic() - started
        timer.join(5)
        self.assertEqual(200, status, obj)
        self.assertIsNotNone(obj["answer"])
        self.assertLess(took, 5, "the answer ended the wait")
        self.assertGreaterEqual(took, 0.4)
        started = time.monotonic()
        status, obj = C.api_call(self.gw.url, "GET", "/v1/approval-drops/%s?wait=10" % did, timeout=20)
        self.assertLess(time.monotonic() - started, 2, "an answered drop is read at once")
        quiet = self.drop()
        started = time.monotonic()
        status, obj = C.api_call(self.gw.url, "GET", "/v1/approval-drops/%s?wait=1" % quiet, timeout=20)
        self.assertEqual((200, None), (status, obj["answer"]))
        self.assertGreaterEqual(time.monotonic() - started, 0.9, "held until the wait is over")
        for query, error in (("wait=31", "invalid_wait"), ("wait=x", "invalid_wait"), ("cursor=a", "query_not_supported"),
                             ("wait=1&wait=2", "query_not_supported")):
            with self.subTest(query=query):
                status, obj = self.gw.call("GET", "/v1/approval-drops/%s?%s" % (quiet, query))
                self.assertEqual((400, error), (status, obj["error"]), obj)
        status, obj = self.gw.call("GET", "/v1/approval-drops/%s/ask?wait=1" % quiet)
        self.assertEqual(400, status, "only the read waits")

    def test_the_connector_is_woken_once_per_answer(self):
        bot_id, token, worker_id = self.bot()
        conn = self.connector(bot_id, worker_id)
        did = self.drop()
        status, obj = self.watch(did, token)
        self.assertEqual(["connector"], obj["wake_routes"])
        before = self.listing(conn)
        self.assertNotIn("approvals", before, "nothing answered: an older connector's listing is unchanged")
        timer = threading.Timer(0.4, self.answer, args=(did,))
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        status, during = C.api_call(self.gw.url, "GET", "/v1/connector/jobs?wait=10&cursor=%s" % before["cursor"],
                                    None, conn, timeout=20)
        timer.join(5)
        self.assertLess(time.monotonic() - started, 5, "the answer ends the connector's wait")
        self.assertEqual([{"ref": did}], during["approvals"], "the drop id only")
        path = "/v1/connector/approvals/%s/wake" % did
        status, intent = self.gw.call("POST", path, {"step": "intent", "wake_id": "w" * 16, "phase": "approval",
                                                     "route": "webhook"}, conn)
        self.assertEqual((200, "intent", 1), (status, intent["wake_state"], intent["wake_seq"]), intent)
        self.assertNotIn("approvals", self.listing(conn), "an intent covers it")
        status, done = self.gw.call("POST", path, {"step": "result", "wake_id": "w" * 16, "outcome": "accepted"}, conn)
        self.assertEqual((200, "accepted"), (status, done["wake_state"]), done)
        self.assertNotIn("approvals", self.listing(conn))
        status, late = self.gw.call("POST", path, {"step": "intent", "wake_id": "x" * 16, "phase": "approval"}, conn)
        self.assertEqual((409, "not_due"), (status, late["error"]), "never woken twice")
        self.assertEqual(400, self.gw.call("POST", path, {"step": "intent", "wake_id": "y" * 16, "phase": "ready"},
                                           conn)[0])
        other_bot, other_token, other_worker = self.bot()
        other_conn = self.connector(other_bot, other_worker)
        self.assertEqual(404, self.gw.call("POST", path, {"step": "intent", "wake_id": "z" * 16}, other_conn)[0],
                         "another bot's connector cannot touch it")

    def test_a_refused_wake_is_listed_again_after_the_backoff(self):
        bot_id, token, worker_id = self.bot()
        conn = self.connector(bot_id, worker_id)
        did = self.drop()
        self.watch(did, token)
        self.answer(did)
        path = "/v1/connector/approvals/%s/wake" % did
        self.gw.ok("POST", path, {"step": "intent", "wake_id": "r" * 16, "phase": "approval"}, conn)
        self.gw.ok("POST", path, {"step": "result", "wake_id": "r" * 16, "outcome": "refused", "detail": "busy"}, conn)
        self.assertNotIn("approvals", self.listing(conn), "not before the retry time")

    def test_wakes_that_gave_up_never_hide_newer_answers(self):
        """Watches whose refused wakes ran out of attempts stay until their drop expires; they must not fill the
        oldest-first batch and keep a newer answer from the connector."""
        bot_id, token, worker_id = self.bot()
        conn = self.connector(bot_id, worker_id)
        now = int(time.time())
        for i in range(60):
            self.gw.sql("INSERT INTO approval_watches (drop_id, bot_id, created_ts, expires_ts, answered_ts, wake_state, "
                        "wake_id, wake_seq, wake_ts) VALUES (?, ?, ?, ?, ?, 'refused', ?, ?, ?)",
                        ("x%031d" % i, bot_id, now - 600, now + 3600, now - 500, "g" * 16, LIMITS.get("wake_attempts", 5),
                         now - 400))
        did = self.drop()
        self.watch(did, token)
        self.answer(did)
        self.assertEqual([{"ref": did}], self.listing(conn)["approvals"])

    def test_a_hosted_wake_carries_drop_ids_only_and_shares_the_ledger(self):
        bot_id, token, worker_id = self.bot()
        receiver = Receiver()
        self.addCleanup(receiver.stop)
        status, obj = self.gw.call("PUT", "/v1/owner/bots/%s/wake" % bot_id,
                                   {"url": receiver.url, "secret": SECRET, "note": "use the yobiru CLI"},
                                   self.gw.owner_token)
        self.assertIn(status, (200, 201), obj)
        did, later = self.drop(), self.drop()
        self.assertEqual(["hosted"], self.watch(did, token)[1]["wake_routes"])
        self.watch(later, token)
        time.sleep(1.5)
        self.assertEqual([], receiver.requests, "nothing is sent before the owner answers")
        self.answer(did)
        calls = receiver.wait(1, seconds=10)
        self.assertEqual(1, len(calls), calls)
        body = calls[0]["body"]
        self.assertEqual(("yobiru.approval", did, [did], "approval", bot_id),
                         (body["type"], body["approval_ref"], body["approval_refs"], body["phase"], body["bot_id"]))
        self.assertEqual("use the yobiru CLI", body["note"])
        self.assertIn("approval wait", body["instructions"])
        self.assertIn("X-Yobiru-Signature", calls[0]["headers"])
        for value in ("ask", "answer", "sealed"):
            self.assertNotIn(value, body, "no drop content")
        deadline = time.time() + 5
        while time.time() < deadline:
            status = self.gw.ok("GET", "/v1/owner/bots/%s/wake" % bot_id, None, self.gw.owner_token)
            if status.get("last_kind"):
                break
            time.sleep(0.1)
        self.assertEqual(("approvals", "accepted"), (status["last_kind"], status["last_outcome"]), status)
        conn = self.connector(bot_id, worker_id)
        self.assertNotIn("approvals", self.listing(conn), "the hosted wake covered it: the connector does not repeat it")
        time.sleep(1.5)
        self.assertEqual(1, len(receiver.requests), "one wake per answer")

    def test_an_online_connector_goes_first(self):
        bot_id, token, worker_id = self.bot()
        receiver = Receiver()
        self.addCleanup(receiver.stop)
        self.gw.call("PUT", "/v1/owner/bots/%s/wake" % bot_id, {"url": receiver.url, "secret": SECRET},
                     self.gw.owner_token)
        conn = self.connector(bot_id, worker_id)
        did = self.drop()
        self.watch(did, token)
        self.answer(did)
        path = "/v1/connector/approvals/%s/wake" % did
        self.gw.ok("POST", path, {"step": "intent", "wake_id": "c" * 16, "phase": "approval"}, conn)
        time.sleep(2.5)
        self.assertEqual([], receiver.requests, "the connector recorded its wake within the settle time")

    def test_deleting_a_bot_or_an_expired_drop_removes_its_watch(self):
        bot_id, token, _ = self.bot()
        did = self.drop()
        self.watch(did, token)
        self.gw.ok("POST", "/v1/owner/bots/%s/delete" % bot_id, {"confirm": self.handle}, self.gw.owner_token)
        other_bot, other_token, _ = self.bot()
        status, obj = self.watch(did, other_token)
        self.assertEqual(201, status, "the deleted bot's watch is gone with it")


if __name__ == "__main__":
    unittest.main()
