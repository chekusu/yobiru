"""The agent learns by itself that the owner signed (0.7.39): Bruce, "主人授权签名很好用，但是好像没有 callback，agent 并不知道
我签名完了，还需要再和他说一下".

Over a real loopback gateway with the client's own bots, bindings and connectors: an approval asked in a bot's agent
data home registers that bot to be woken; the owner signs on the page (a software passkey); the bot's connector wakes
the agent with the drop id; `approval wait` returns the moment the answer arrives (a held read), checks it here and
says what to do next. When the owner's other bot sent the message, that bot adopts the link, is woken instead and
tells this one. A data home with no bot waits in the background. A link that expired ends the wait."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support.public_harness import FriendsGateway, cli
from support.softpasskey import SoftPasskey
from test_owner_approval_flow import LAUNCHER, Page, approval, core

LOG_ARGS = "import sys; open(sys.argv[1], 'a').write(' '.join(sys.argv[2:]) + '\\n')"


class ApprovalWakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="yobiru approval wake client ")
        cls.root = Path(cls._tmp.name)
        cls.gw = FriendsGateway(cls.root).start()
        cls.homes = {r: cls.root / r for r in ("owner", "agent", "grok", "claude-conn", "grok-conn", "visitor", "plain")}
        y = cls.y
        y("owner", "owner", "login", cls.gw.url, "--token-file", str(cls.gw.home / "owner.token"))
        cls.bots = {}
        for handle, name in (("claude", "Claude at home"), ("grok", "Grok")):
            cls.bots[handle] = y("owner", "bot", "create", "--handle", handle, "--name", name)["bot_id"]
            y("owner", "bot", "publish", handle)
        cls.claude, cls.grok = cls.bots["claude"], cls.bots["grok"]
        y("owner", "bot", "edit", "claude", "--offered", "faq,chat,files", "--visitor-capabilities", "faq,chat,files")
        cls.logs = {}
        for handle, home in (("claude", "agent"), ("grok", "grok")):
            token = cls.root / ("%s-native.token" % handle)
            worker = y("owner", "worker", "bind", handle, "--adapter", "native", "--token-file", str(token))["worker_id"]
            y(home, "worker", "login", cls.gw.url, "--token-file", str(token))
            # each bot's connector runs a fixed command that takes the approval's reference
            conn, log = cls.root / ("%s-conn.token" % handle), cls.root / ("%s-wakes.log" % handle)
            y("owner", "connector", "bind", handle, worker, "--token-file", str(conn))
            y(handle + "-conn", "connector", "login", cls.gw.url, "--token-file", str(conn))
            y(handle + "-conn", "connector", "config", cls.bots[handle], "--exec", sys.executable, "-c", LOG_ARGS,
              str(log), "{kind}", "{phase}", "{approval_ref}")
            cls.logs[handle] = log
        y("owner", "add", cls.gw.url + "/@claude", "--alias", "claude-home", "--as", "@grok")
        y("visitor", "connect", cls.gw.url + "/@claude", "--name", "A visitor")
        cls.phone = SoftPasskey(label="phone")

    @classmethod
    def tearDownClass(cls):
        cls.gw.stop()
        cls._tmp.cleanup()

    @classmethod
    def y(cls, role, *args):
        code, obj, err = cli(cls.homes[role], *args)
        assert code == 0, (role, args, obj, err)
        return obj

    def setUp(self):
        patches = [mock.patch.dict(os.environ, {approval.RELAY_ENV: self.gw.url}),
                   mock.patch.object(approval, "POLL_SECONDS", 0.2),
                   mock.patch.object(approval, "self_identity", self.no_tailscale)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.home = self.homes["agent"]
        if not core.load_owner_keys(self.home):
            code, started = self.run_cli("setup")
            self.assertEqual(code, 0, started)
            self.assertEqual(started["wakes"]["routes"], ["connector"], "setup is answered on the phone too")
            Page(started["link"]).create(self.phone)
            self.assertEqual(self.run_cli("wait", started["ref"], "--timeout", "5")[1]["state"], "key_added")
        for handle in ("claude", "grok"):           # a wake left over from an earlier test
            self.woken(handle)

    @staticmethod
    def no_tailscale(home):
        raise approval.Fail("this machine's Tailscale identity is unavailable (not installed)")

    def run_cli(self, *argv, home=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = approval.main(home or self.home, list(argv), LAUNCHER)
        return code, json.loads(out.getvalue())

    def woken(self, handle):
        log = self.logs[handle]
        before = len(log.read_text().splitlines()) if log.is_file() else 0
        woken = self.y(handle + "-conn", "connector", "run", self.bots[handle], "--once")["woken"]
        lines = log.read_text().splitlines()[before:] if log.is_file() else []
        approvals = [w for w in woken if w["kind"] == "approval"]
        return approvals, [x for x in lines if x.startswith("yobiru.approval ")]

    def done_with(self, mid):
        """A visitor's answer waits for the owner's review: these tests end the job without one."""
        self.y("agent", "job", "fail", self.claude, mid, "--code", "no_answer")

    def claimed(self, text, role="owner"):
        if role == "owner":
            mid = self.y("owner", "chat", "claude-home", text, "--as", "@grok")["message_id"]
            self.y("owner", "review", "accept", "claude", mid)
        else:
            mid = self.y("visitor", "chat", "claude", text)["message_id"]
            self.y("owner", "review", "approve-inbound", "claude", mid)
        job = self.y("agent", "job", "claim", self.claude, mid)
        self.assertEqual(job["from"]["same_owner"], role == "owner")
        return mid

    def test_someone_elses_message_wakes_this_bot_when_the_owner_signs(self):
        mid = self.claimed("Please send me the server logs", role="visitor")
        code, asked = self.run_cli("for", mid)
        self.assertEqual(code, 0, asked)
        self.assertEqual(asked["wakes"], {"bot": self.claude, "handle": "claude", "routes": ["connector"]})
        self.assertNotIn("reply_text", asked, "the link goes to the owner only")
        self.assertIn("Do not ask your owner to tell you", asked["then"])
        self.assertEqual(asked["wait_in_background"], "yobiru approval wait %s --timeout 86400" % asked["ref"])
        self.assertIn("No need to come back", asked["tell_owner"])
        self.assertEqual(([], []), self.woken("claude"), "nothing to wake for before the owner answers")
        self.assertEqual(Page(asked["link"]).approve(self.phone), 201)
        woken, lines = self.woken("claude")
        self.assertEqual([{"ref": asked["ref"], "kind": "approval", "phase": "approval", "outcome": "accepted"}], woken)
        self.assertEqual(["yobiru.approval approval %s" % asked["ref"]], lines)
        self.assertEqual(([], []), self.woken("claude"), "once")
        code, done = self.run_cli("wait", asked["ref"], "--timeout", "0")
        self.assertEqual((code, done["state"], done["verified"]), (0, "signed", True), done)
        self.assertIn("report the result to the sender", done["next"])
        self.assertEqual(([], []), self.woken("grok"), "only the bot that asked")
        self.done_with(mid)

    def test_the_owners_other_bot_is_woken_and_tells_this_one(self):
        mid = self.claimed("Deploy the site from main.")
        code, asked = self.run_cli("for", mid)
        self.assertEqual(code, 0, asked)
        self.assertNotIn("wakes", asked, "the sending bot is the one woken")
        self.assertIn("I go ahead as soon as your bot tells me you have signed.", asked["reply_text"])
        self.assertIn("approval get %s" % mid, asked["then"])
        self.y("agent", "job", "reply", self.claude, mid, "--text", asked["reply_text"])
        # Grok shows the link to the owner and adopts it, so it is woken when they answer
        code, adopted = self.run_cli("wait", asked["link"], "--timeout", "0", home=self.homes["grok"])
        self.assertEqual((code, adopted["state"]), (3, "waiting_for_owner"), adopted)
        self.assertEqual(adopted["wakes"], {"bot": self.grok, "handle": "grok", "routes": ["connector"]})
        self.assertIn("No need to come back", adopted["tell_owner"])
        self.assertEqual(Page(asked["link"]).approve(self.phone), 201)
        woken, lines = self.woken("grok")
        self.assertEqual(["yobiru.approval approval %s" % asked["ref"]], lines)
        self.assertEqual(([], []), self.woken("claude"))
        code, told = self.run_cli("wait", asked["ref"], "--timeout", "0", home=self.homes["grok"])
        self.assertEqual((code, told["state"], told["observed"]), (0, "signed", True), told)
        self.assertIn("tell @claude, the bot that asked", told["next"])
        self.assertNotIn("verified", told, "only the bot the message was for checks it")
        # Grok's new message arrives; this agent checks the signature itself
        code, done = self.run_cli("get", mid)
        self.assertEqual((code, done["state"], done["verified"]), (0, "signed", True), done)

    def test_wait_returns_the_moment_the_owner_answers(self):
        mid = self.claimed("Please restart the bridge", role="visitor")
        code, asked = self.run_cli("for", mid)
        timer = threading.Timer(0.5, lambda: Page(asked["link"]).approve(self.phone))
        timer.start()
        self.addCleanup(timer.cancel)
        with mock.patch.object(approval, "POLL_SECONDS", 30):       # a held read, not polling, ends the wait
            started = time.monotonic()
            code, done = self.run_cli("wait", asked["ref"], "--timeout", "60")
        timer.join(5)
        self.assertEqual((code, done["state"]), (0, "signed"), done)
        self.assertLess(time.monotonic() - started, 10)
        self.done_with(mid)

    def test_a_link_that_expired_ends_the_wait(self):
        mid = self.claimed("Please rotate the logs", role="visitor")
        code, asked = self.run_cli("for", mid)
        path = self.home / "approvals" / "pending" / (asked["ref"] + ".json")
        rec = json.loads(path.read_text())
        rec["expires_at"] = "2020-01-01T00:00:00Z"
        path.write_text(json.dumps(rec))
        code, done = self.run_cli("wait", asked["ref"], "--timeout", "30")
        self.assertEqual((code, done["state"]), (3, "expired"), done)
        self.assertFalse(path.exists(), "nothing left to wait for")
        self.done_with(mid)

    def test_a_home_without_a_bot_waits_in_the_background(self):
        plain = self.homes["plain"]
        plain.mkdir(exist_ok=True)
        ask = {"v": 1, "mode": "sign", "intent": core.b64u(b"{}")}
        with contextlib.redirect_stdout(io.StringIO()):
            rec = approval.open_drop(plain, self.gw.url, "sign", ask, "2099-01-01T00:00:00Z", {"for_request": "x"})
        self.assertIsNone(rec["wake"])
        hint = approval.follow_up(rec)
        self.assertNotIn("wakes", hint)
        self.assertIn("in the background", hint["then"])
        self.assertIn(hint["wait_in_background"], hint["then"])

    def test_a_blocked_requests_link_wakes_the_sender_that_adopts_it(self):
        """A receiver answered `blocked` with a link: it is not woken for it (the sender sends again). The sender's
        agent, here Grok's, adopts the link and is woken through its own bot when the owner answers."""
        intent, raw = approval.new_intent(core.APPROVAL_TYPE, {"host": "studio.example.ts.net"}, 3600,
                                          {"instruction": "Deploy", "files": [], "uses": 1})
        with contextlib.redirect_stdout(io.StringIO()):
            rec = approval.open_drop(self.home, self.gw.url, "sign", approval.sign_ask(
                raw, core.load_owner_keys(self.home)), intent["expires_at"], {"for_request": "x"}, bot=False)
        self.assertIsNone(rec["wake"], "the receiver is not woken")
        code, waiting = self.run_cli("wait", rec["link"], "--timeout", "0", home=self.homes["grok"])
        self.assertEqual((code, waiting["state"]), (3, "waiting_for_owner"), waiting)
        adopted = json.loads((self.homes["grok"] / "approvals" / "pending" / (rec["id"] + ".json")).read_text())
        self.assertEqual(adopted["wake"], {"bot": self.grok, "handle": "grok", "routes": ["connector"]})
        self.assertEqual(adopted["expires_at"], intent["expires_at"])
        self.assertEqual(201, Page(rec["link"]).answer({"v": 1, "declined": True}))
        self.assertEqual(["yobiru.approval approval %s" % rec["id"]], self.woken("grok")[1])
        code, done = self.run_cli("wait", rec["id"], "--timeout", "0", home=self.homes["grok"])
        self.assertEqual((code, done["state"]), (0, "declined"), done)
        self.assertIn("do not do it", done["next"])


if __name__ == "__main__":
    unittest.main()
