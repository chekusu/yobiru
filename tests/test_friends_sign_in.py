"""A new device signs in to an existing bot of its owner by proving the owner's address (sign-in).

Signing in to the Friends app with the account that already owns bots here should land on those bots, not on a new
account. The device proves the owner's address (an email challenge or a partner attestation such as the Chekusu
sign-in), is shown the owner's bots (`409 choose_bot`, nothing spent), picks one, and gets a client-generated manager
credential and source credential for that one bot only. The owner is told by email and can revoke it.

Real bot_gateway.py subprocesses with synthetic homes on loopback.
"""
import json
import tempfile
import time
import unittest

from support.public_harness import C

import bot_gateway as G  # noqa: E402  (on sys.path through the harness)
from test_friends_join_owner import LIMITS, SECRET, gateway


class SignInTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="yobiru sign-in ")
        cls.gw = gateway(cls._tmp.name)
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.gw.stop()
        cls._tmp.cleanup()

    # ---- helpers
    def address(self):
        SignInTests.n += 1
        return "person.%d@example.com" % self.n

    def challenge(self, email, lang="zh"):
        obj = self.gw.ok("POST", "/v1/enroll/email", {"email": email, "lang": lang})
        code = self.gw.sql("SELECT code FROM mail_outbox WHERE challenge_id=?", (obj["challenge_id"],))[0]["code"]
        return {"id": obj["challenge_id"], "code": code}

    def owner(self, email, bots=("first",)):
        """A self-enrolled owner with bots. -> (owner token, [(bot id, handle)])."""
        owner, source = C.new_token("owner"), C.new_token("source")
        SignInTests.n += 1
        out = []
        handle = "si-%s-%d" % (bots[0], self.n)
        status, obj = self.gw.call("POST", "/v1/enroll", {"display_name": bots[0].title(), "handle": handle,
                                                          "source_credential_sha256": C.token_hash(source),
                                                          "email_challenge": self.challenge(email)}, owner)
        self.assertEqual(201, status, obj)
        out.append((obj["bot_id"], handle))
        for name in bots[1:]:
            handle = "si-%s-%d" % (name, self.n)
            obj = self.gw.ok("POST", "/v1/owner/bots", {"display_name": name.title(), "handle": handle}, owner)
            out.append((obj["bot_id"], handle))
        return owner, out

    def attestation(self, email, manager):
        exp = int(time.time()) + 600
        return {"partner": "pinku", "email": email, "exp": exp,
                "sig": G.partner_signature(SECRET, self.gw.url, "pinku", email, C.token_hash(manager), exp)}

    def sign_in(self, manager, source, **body):
        body.setdefault("source_credential_sha256", C.token_hash(source))
        return self.gw.call("POST", "/v1/enroll/sign-in", body, manager)

    # ---- tests
    def test_the_gateway_advertises_sign_in(self):
        enrollment = self.gw.ok("GET", "/.well-known/yobiru")["enrollment"]
        self.assertEqual("POST /v1/enroll/sign-in", enrollment["sign_in_by_email"])

    def test_the_owner_chooses_one_of_their_bots_and_administers_it(self):
        email = self.address()
        owner, bots = self.owner(email, ("guo", "muse"))
        manager, source = C.new_token("manager"), C.new_token("source")
        att = self.attestation(email, manager)
        status, obj = self.sign_in(manager, source, email_attestation=att)
        self.assertEqual((409, "choose_bot"), (status, obj["error"]), obj)
        self.assertEqual([b for b, _ in bots], [b["bot_id"] for b in obj["bots"]])
        self.assertEqual(["@" + h for _, h in bots], [b["handle"] for b in obj["bots"]])
        self.assertEqual([], self.gw.sql("SELECT * FROM credentials WHERE hash=?", (C.token_hash(manager),)))

        status, obj = self.sign_in(manager, source, email_attestation=att, bot="@" + bots[1][1].upper())
        self.assertEqual(201, status, obj)
        self.assertEqual((bots[1][0], "@" + bots[1][1], "Muse", False),
                         (obj["bot_id"], obj["handle"], obj["display_name"], obj["duplicate"]))
        # A retry (a lost answer) gives the same bot.
        status, again = self.sign_in(manager, source, email_attestation=att, bot=bots[1][0])
        self.assertEqual((200, bots[1][0], True), (status, again["bot_id"], again["duplicate"]))

        listed = self.gw.ok("GET", "/v1/owner/bots", None, manager)["bots"]
        self.assertEqual([bots[1][0]], [b["bot_id"] for b in listed], "the manager sees its one bot only")
        status, _ = self.gw.call("GET", "/v1/owner/bots/%s" % bots[0][0], None, manager)
        self.assertEqual(404, status)
        self.gw.ok("PATCH", "/v1/owner/bots/%s" % bots[1][0], {"description": "from the phone"}, manager)
        me = self.gw.ok("GET", "/v1/actor", None, source)
        self.assertEqual(bots[1][0], me["actor_id"], "the source credential talks as that bot")

        managers = self.gw.ok("GET", "/v1/owner/bots/%s/managers" % bots[1][0], None, owner)["managers"]
        self.assertIn(C.token_hash(manager)[:16], json.dumps(managers), "the owner sees the device")
        notice = [n for n in self.gw.sql("SELECT * FROM mail_notices WHERE kind='bot_signed_in'")
                  if json.loads(n["detail"])["bot_id"] == bots[1][0]]
        self.assertEqual([email], [n["address"] for n in notice])

    def test_an_email_code_is_not_spent_by_the_list(self):
        email = self.address()
        _, bots = self.owner(email)
        manager, source = C.new_token("manager"), C.new_token("source")
        code = self.challenge(email)
        status, obj = self.sign_in(manager, source, email_challenge=code)
        self.assertEqual((409, "choose_bot"), (status, obj["error"]))
        status, obj = self.sign_in(manager, source, email_challenge=code, bot=bots[0][0])
        self.assertEqual((201, bots[0][0]), (status, obj["bot_id"]), obj)
        notice = [n for n in self.gw.sql("SELECT * FROM mail_notices WHERE kind='bot_signed_in'")
                  if json.loads(n["detail"])["bot_id"] == bots[0][0]]
        self.assertEqual([(email, "zh")], [(n["address"], n["lang"]) for n in notice])

    def test_an_address_without_an_owner_is_told_so(self):
        manager, source = C.new_token("manager"), C.new_token("source")
        email = self.address()
        status, obj = self.sign_in(manager, source, email_attestation=self.attestation(email, manager))
        self.assertEqual((404, "no_owner_for_email"), (status, obj["error"]))

    def test_another_owners_bot_cannot_be_chosen(self):
        mine, theirs = self.address(), self.address()
        self.owner(mine)
        _, other = self.owner(theirs)
        manager, source = C.new_token("manager"), C.new_token("source")
        status, obj = self.sign_in(manager, source, email_attestation=self.attestation(mine, manager),
                                   bot=other[0][0])
        self.assertEqual((404, "bot_not_found"), (status, obj["error"]))

    def test_the_attestation_is_bound_to_the_manager_credential(self):
        email = self.address()
        _, bots = self.owner(email)
        manager, source = C.new_token("manager"), C.new_token("source")
        status, obj = self.sign_in(manager, source, bot=bots[0][0],
                                   email_attestation=self.attestation(email, C.new_token("manager")))
        self.assertEqual((400, "invalid_attestation"), (status, obj["error"]))
        status, obj = self.sign_in(C.new_token("owner"), source, bot=bots[0][0],
                                   email_attestation=self.attestation(email, manager))
        self.assertEqual(401, status)

    def test_a_signed_in_manager_cannot_weaken_end_to_end_encryption(self):
        email = self.address()
        owner, bots = self.owner(email)
        bot = bots[0][0]
        self.gw.ok("PATCH", "/v1/owner/bots/%s" % bot, {"policy": {"require_e2e": True}}, owner)
        manager, source = C.new_token("manager"), C.new_token("source")
        self.assertEqual(201, self.sign_in(manager, source, bot=bot,
                                           email_attestation=self.attestation(email, manager))[0])
        status, obj = self.gw.call("PATCH", "/v1/owner/bots/%s" % bot, {"policy": {"require_e2e": False}}, manager)
        self.assertEqual((403, "owner_required"), (status, obj["error"]))

    def test_a_bot_keeps_its_credential_ceilings(self):
        email = self.address()
        owner, bots = self.owner(email)
        bot = bots[0][0]
        for _ in range(9):     # the first source is the enrollment's own
            self.gw.ok("POST", "/v1/owner/bots/%s/sources" % bot,
                       {"credential_sha256": C.token_hash(C.new_token("source"))}, owner)
        manager, source = C.new_token("manager"), C.new_token("source")
        status, obj = self.sign_in(manager, source, bot=bot, email_attestation=self.attestation(email, manager))
        self.assertEqual((409, "too_many_sources"), (status, obj["error"]))
        self.assertEqual([], self.gw.sql("SELECT * FROM credentials WHERE hash=?", (C.token_hash(manager),)))

    def test_closed_enrollment_still_signs_in_with_a_partner_only(self):
        with tempfile.TemporaryDirectory(prefix="yobiru sign-in closed ") as tmp:
            gw = gateway(tmp, limits=LIMITS, bots=False)
            try:
                self.assertEqual("POST /v1/enroll/sign-in",
                                 gw.ok("GET", "/.well-known/yobiru")["enrollment"]["sign_in_by_email"])
            finally:
                gw.stop()

    def test_every_language_renders(self):
        for lang in G.MAIL_LANGS:
            row = {"kind": "bot_signed_in", "lang": lang, "created_ts": 1767225600,
                   "detail": json.dumps({"bot_id": "bot_" + "a" * 16, "handle": "guoyu", "display_name": "Guo",
                                         "credential_id": "0123456789abcdef"})}
            subject, text, page = G.notice_parts(row, "https://bots.yobiru.com")
            self.assertIn("@guoyu", subject)
            self.assertIn("revoke-manager bot_%s 0123456789abcdef" % ("a" * 16), text)
            self.assertIn("0123456789abcdef", page)

    def test_sign_in_can_be_turned_off(self):
        with tempfile.TemporaryDirectory(prefix="yobiru sign-in off ") as tmp:
            gw = gateway(tmp, limits=LIMITS, sign_in_by_email=False)
            try:
                self.assertIsNone(gw.ok("GET", "/.well-known/yobiru")["enrollment"]["sign_in_by_email"])
                status, obj = gw.call("POST", "/v1/enroll/sign-in",
                                      {"source_credential_sha256": C.token_hash(C.new_token("source"))},
                                      C.new_token("manager"))
                self.assertEqual((404, "sign_in_off"), (status, obj["error"]))
            finally:
                gw.stop()


if __name__ == "__main__":
    unittest.main()
