"""MCP OAuth (bot_oauth.py): an app connects by the gateway's address, the person signs in with the Chekusu account
and picks a bot, and the app ends up with a source credential of that one bot.

A real bot_gateway.py subprocess on loopback and a fake Chekusu partner in this process.
"""
import base64
import hashlib
import json
import os
import re
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from support.public_harness import C, FriendsGateway

import bot_gateway as G  # noqa: E402  (on sys.path through the harness)
import bot_oauth as O  # noqa: E402
from test_friends_chekusu import LIMITS, SECRET, FakeChekusu

REDIRECT = "https://app.example/callback"
VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


class Browser(object):
    """One person's browser: keeps the gateway's cookie, follows nothing by itself."""

    def __init__(self, gw, lang="en"):
        self.gw, self.cookie, self.lang = gw, None, lang

    def open(self, url, form=None):
        path = url[len(self.gw.url):] if url.startswith(self.gw.url) else url
        headers = {"Accept": "text/html", "Accept-Language": self.lang}
        if self.cookie:
            headers["Cookie"] = "other=1; " + self.cookie
        if form is not None:
            headers.update(FORM)
        status, hdrs, body = self.gw.raw("POST" if form is not None else "GET", path,
                                         urllib.parse.urlencode(form or {}).encode() if form is not None else b"", headers)
        if hdrs.get("set-cookie"):
            self.cookie = hdrs["set-cookie"].split(";")[0]
        return status, hdrs, body.decode("utf-8")


def query(url):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}


class OAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="yobiru oauth ")
        cls.gw = FriendsGateway(Path(cls._tmp.name), limits=dict(LIMITS, oauth_starts_per_hour_per_ip=1000,
                                                                 sign_ins_per_day_per_owner=100))
        cls.chekusu = FakeChekusu(cls.gw.url)
        secret = cls.gw.home / "chekusu.secret"
        secret.write_text(SECRET + "\n")
        os.chmod(str(secret), 0o600)
        path = cls.gw.home / "gateway.json"
        cfg = json.loads(path.read_text())
        cfg["enrollment"] = {"visitors": True, "bots": True, "self_enrolled_publish": True, "email_verification": True}
        cfg["partners"] = {"chekusu": {"secret_file": "chekusu.secret"}}
        cfg["mcp"] = {"enabled": True, "allowed_origins": [], "sign_in_url": cls.chekusu.url}
        path.write_text(json.dumps(cfg))
        os.chmod(str(path), 0o600)
        cls.gw.start()

    @classmethod
    def tearDownClass(cls):
        cls.chekusu.stop()
        cls.gw.stop()
        cls._tmp.cleanup()

    # ---- helpers
    def post(self, path, form):
        status, hdrs, body = self.gw.raw("POST", path, urllib.parse.urlencode(form).encode(), FORM)
        return status, json.loads(body)

    def register(self, name="Example App", uris=(REDIRECT,)):
        status, _, body = self.gw.raw("POST", "/oauth/register", json.dumps(
            {"client_name": name, "redirect_uris": list(uris), "grant_types": ["authorization_code", "refresh_token"],
             "token_endpoint_auth_method": "client_secret_post"}).encode(), {"Content-Type": "application/json"})
        self.assertEqual(status, 201, body)
        return json.loads(body)["client_id"]

    def start(self, browser, client, **extra):
        params = {"response_type": "code", "client_id": client, "redirect_uri": REDIRECT, "state": "st&1",
                  "code_challenge": CHALLENGE, "code_challenge_method": "S256", "scope": "friends",
                  "resource": self.gw.url + "/mcp"}
        params.update(extra)
        return browser.open("/oauth/authorize?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}))

    def signed_in(self, browser, client, email, **extra):
        """Start, sign in at the partner and come back. -> the consent page's address."""
        status, hdrs, body = self.start(browser, client, **extra)
        self.assertEqual(status, 302, body)
        rid = hdrs["location"].rsplit("/", 1)[1]
        self.assertEqual(self.chekusu.requests[rid]["return_to"], self.gw.url + "/oauth/return")
        receipt = self.chekusu.sign_in(rid, email)
        status, hdrs, body = browser.open("/oauth/return?request=%s&receipt=%s" % (rid, receipt))
        self.assertEqual(status, 302, body)
        return hdrs["location"]

    def allow(self, browser, consent, **fields):
        page = browser.open(consent)[2]
        form = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]+)"', page), answer="allow")
        form.update(fields)
        return browser.open("/oauth/consent", form)

    def connect(self, browser, client, email, **fields):
        status, hdrs, body = self.allow(browser, self.signed_in(browser, client, email), **fields)
        self.assertEqual(status, 303, body)
        got = query(hdrs["location"])
        self.assertEqual((got["state"], got["iss"]), ("st&1", self.gw.url))
        return got["code"]

    def redeem(self, client, issued, **extra):
        return self.post("/oauth/token", dict({"grant_type": "authorization_code", "client_id": client, "code": issued,
                                               "redirect_uri": REDIRECT, "code_verifier": VERIFIER,
                                               "resource": self.gw.url + "/mcp"}, **extra))

    def whoami(self, token):
        return self.gw.tool(token, "yobiru_whoami", {})["structuredContent"]

    # ---- tests
    def test_discovery_starts_at_the_mcp_endpoint(self):
        status, hdrs, _ = self.gw.mcp(None, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(status, 401)
        meta = re.search(r'resource_metadata="([^"]+)"', hdrs["www-authenticate"]).group(1)
        status, hdrs, body = self.gw.raw("GET", meta[len(self.gw.url):])
        resource = json.loads(body)
        self.assertEqual((status, resource["resource"], resource["authorization_servers"]),
                         (200, self.gw.url + "/mcp", [self.gw.url]))
        self.assertEqual(hdrs["access-control-allow-origin"], "*")
        server = json.loads(self.gw.raw("GET", "/.well-known/oauth-authorization-server")[2])
        self.assertEqual(server["issuer"], self.gw.url)
        self.assertEqual(server["code_challenge_methods_supported"], ["S256"])
        self.assertTrue(server["client_id_metadata_document_supported"])
        # The HTTP API's own 401 stays as it was.
        self.assertEqual(self.gw.raw("GET", "/v1/actor")[1].get("www-authenticate"), "Bearer")
        self.assertEqual(self.gw.raw("GET", "/oauth/token")[0], 405)

    def test_a_new_person_gets_a_bot_and_the_app_talks_as_it(self):
        client, me = self.register(), Browser(self.gw)
        consent = self.signed_in(me, client, "new@example.com")
        status, hdrs, page = me.open(consent)
        self.assertEqual(status, 200)
        self.assertIn("Example App", page)
        self.assertIn("app.example", page)
        self.assertIn("new@example.com", page)
        self.assertIn("form-action 'self' https://app.example;", hdrs["content-security-policy"])
        status, hdrs, page = self.allow(me, consent, bot="new", name=" ")
        self.assertEqual(status, 400)
        self.assertIn('role="alert"', page)
        status, hdrs, _ = self.allow(me, consent, bot="new", name="Nana <b>")
        self.assertEqual(status, 303)
        status, got = self.redeem(client, query(hdrs["location"])["code"])
        self.assertEqual((status, got["token_type"], got["scope"]), (200, "Bearer", "friends"), got)
        self.assertEqual(C.token_kind(got["access_token"]), "source")
        self.assertEqual(self.whoami(got["access_token"])["display_name"], "Nana <b>")
        row = self.gw.sql("SELECT * FROM mail_notices WHERE kind='app_connected' AND address='new@example.com'")[0]
        for lang in ("en", "zh", "ja"):
            subject, text, _ = G.notice_parts(dict(row, lang=lang), self.gw.url)
            self.assertIn("Example App", subject)
            self.assertIn("source-revoke " + json.loads(row["detail"])["bot_id"], text)
        # The same person again: the bot is there to choose, and the address is kept nowhere once connected.
        page = me.open(self.signed_in(me, client, "NEW@example.com"))[2]
        self.assertIn("Nana &lt;b&gt;", page)
        self.assertNotIn("Nana <b>", page)
        self.assertEqual([r["address"] for r in self.gw.sql("SELECT address FROM oauth_flows WHERE token_hash IS NOT NULL "
                                                            "AND address IS NOT NULL")], [])

    def test_an_existing_bot_is_chosen_and_only_ones_own(self):
        client, me, other = self.register(), Browser(self.gw), Browser(self.gw)
        token = self.redeem(client, self.connect(me, client, "a@example.com", bot="new", name="A"))[1]["access_token"]
        mine = self.whoami(token)["principal_id"]
        self.redeem(client, self.connect(other, client, "b@example.com", bot="new", name="B"))
        status, _, page = self.allow(other, self.signed_in(other, client, "b@example.com"), bot=mine)
        self.assertEqual(status, 400)
        self.assertNotIn(mine, page)
        again = self.redeem(client, self.connect(me, client, "a@example.com", bot=mine))[1]["access_token"]
        self.assertNotEqual(again, token)
        self.assertEqual(self.whoami(again)["principal_id"], mine)
        self.assertEqual(self.whoami(token)["principal_id"], mine)      # another copy of the app keeps working
        # Revoking ends that one connection, and only connections made here.
        self.assertEqual(self.post("/oauth/revoke", {"token": again, "client_id": client}), (200, {}))
        self.assertEqual(self.gw.mcp(again, {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 401)
        self.assertEqual(self.whoami(token)["principal_id"], mine)
        by_hand = C.new_token("source")
        self.gw.sql("INSERT INTO credentials(hash, kind, subject, created_ts, label) VALUES(?,'source',?,1,'x')",
                    (C.token_hash(by_hand), mine))
        self.assertEqual(self.post("/oauth/revoke", {"token": by_hand})[0], 200)
        self.assertEqual(self.whoami(by_hand)["principal_id"], mine)

    def test_another_browser_cannot_take_part(self):
        client, attacker, victim = self.register(), Browser(self.gw), Browser(self.gw)
        _, hdrs, _ = self.start(attacker, client)
        rid = hdrs["location"].rsplit("/", 1)[1]
        receipt = self.chekusu.sign_in(rid, "victim@example.com")
        # The victim followed the attacker's sign-in link: their browser comes back, and nothing happens.
        back = "/oauth/return?request=%s&receipt=%s" % (rid, receipt)
        self.assertEqual(victim.open(back)[0], 410)
        self.start(victim, client)
        self.assertEqual(victim.open(back)[0], 410)
        # The attacker has the right browser but never saw the receipt.
        self.assertEqual(attacker.open("/oauth/return?request=%s" % rid)[0], 410)
        self.assertEqual(attacker.open("/oauth/return?request=%s&receipt=%s" % (rid, "x" * 40))[0], 410)
        self.assertEqual(self.gw.sql("SELECT COUNT(*) AS n FROM oauth_flows WHERE partner_request=? AND email_hash IS NOT NULL",
                                     (rid,))[0]["n"], 0)
        # A consent page and its form belong to the browser that signed in.
        me = Browser(self.gw)
        consent = self.signed_in(me, client, "c@example.com")
        self.assertEqual(victim.open(consent)[0], 410)
        self.assertEqual(self.allow(me, consent, bot="new", name="C", csrf="0" * 64)[0], 410)

    def test_a_code_works_once_for_the_app_that_asked(self):
        client, me = self.register(), Browser(self.gw)
        code = self.connect(me, client, "d@example.com", bot="new", name="D")
        for wrong in ({"code_verifier": "w" * 50}, {"client_id": self.register()}, {"redirect_uri": REDIRECT + "2"},
                      {"code": "x" * 43}, {"code_verifier": ""}):
            self.assertEqual(self.redeem(client, code, **wrong)[1]["error"], "invalid_grant", wrong)
        self.assertEqual(self.redeem(client, code, resource="https://other.example/mcp")[1]["error"], "invalid_target")
        self.assertEqual(self.redeem(client, code, grant_type="refresh_token")[1]["error"], "unsupported_grant_type")
        token = self.redeem(client, code)[1]["access_token"]
        self.whoami(token)
        self.assertEqual(self.redeem(client, code)[1]["error"], "invalid_grant")
        self.assertEqual(self.gw.mcp(token, {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 401)
        code = self.connect(me, client, "d@example.com", bot="new", name="D2")
        self.gw.sql("UPDATE oauth_flows SET expires_ts=1 WHERE code_hash=?", (O.sha(code),))
        self.assertEqual(self.redeem(client, code)[1]["error"], "invalid_grant")

    def test_errors_go_back_to_the_app_only_when_the_address_is_its_own(self):
        client, me = self.register(), Browser(self.gw)
        for bad in ({"client_id": "yc1.e30.00"}, {"client_id": client + "0"}, {"client_id": None},
                    {"redirect_uri": "https://evil.example/callback"}, {"redirect_uri": REDIRECT + "?x=1"},
                    {"client_id": "http://app.example/client.json"}, {"client_id": "https://127.0.0.1/client.json"}):
            status, hdrs, _ = self.start(me, client, **bad)
            self.assertIn(status, (400, 401), bad)
            self.assertNotIn("location", hdrs)
        for bad, error in (({"response_type": "token"}, "unsupported_response_type"), ({"code_challenge": None}, "invalid_request"),
                           ({"code_challenge_method": "plain"}, "invalid_request"),
                           ({"resource": "https://other.example"}, "invalid_target")):
            status, hdrs, _ = self.start(me, client, **bad)
            self.assertEqual(status, 302)
            self.assertTrue(hdrs["location"].startswith(REDIRECT + "?"))
            self.assertEqual((query(hdrs["location"])["error"], query(hdrs["location"])["state"]), (error, "st&1"))
        self.assertEqual(me.open("/oauth/authorize?client_id=a&client_id=b")[0], 400)
        # The person refuses, here or at the sign-in.
        status, hdrs, _ = self.allow(me, self.signed_in(me, client, "e@example.com"), answer="deny")
        self.assertEqual((status, query(hdrs["location"])["error"]), (303, "access_denied"))
        self.assertEqual(self.gw.sql("SELECT COUNT(*) AS n FROM bots WHERE display_name='E'")[0]["n"], 0)
        rid = self.start(me, client)[1]["location"].rsplit("/", 1)[1]
        self.assertEqual(query(me.open("/oauth/return?request=%s&error=denied" % rid)[1]["location"])["error"], "access_denied")

    def test_the_ceiling_makes_room_only_for_the_same_app(self):
        client, other, me = self.register(), self.register("Other"), Browser(self.gw)
        first = self.redeem(client, self.connect(me, client, "f@example.com", bot="new", name="F"))[1]["access_token"]
        bot = self.whoami(first)["principal_id"]
        for i in range(9):
            self.gw.sql("INSERT INTO credentials(hash, kind, subject, created_ts, label) VALUES(?,'source',?,1,'x')",
                        (O.sha("f%d" % i), bot))
        status, _, page = self.allow(me, self.signed_in(me, other, "f@example.com"), bot=bot)
        self.assertEqual(status, 409)
        self.assertIn('role="alert"', page)
        token = self.redeem(client, self.connect(me, client, "f@example.com", bot=bot))[1]["access_token"]
        self.assertEqual(self.whoami(token)["principal_id"], bot)
        self.assertEqual(self.gw.mcp(first, {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 401)

    def test_an_owner_of_this_gateway_itself_is_refused(self):
        client, me = self.register(), Browser(self.gw, "zh-CN")
        self.connect(me, client, "g@example.com", bot="new", name="G")
        self.gw.sql("UPDATE owners SET kind='admin' WHERE label='G'")
        status, _, page = me.open(self.signed_in(me, client, "g@example.com"))
        self.assertEqual(status, 403)
        self.assertIn("请联系网关的运营者", page)

    def test_muse_finds_its_file_only_on_the_official_host(self):
        base, token = next(iter(O.MUSE_TOKENS.items()))
        path = O.MUSE_CHALLENGE + token
        self.assertEqual(self.gw.raw("GET", path)[0], 404)
        with tempfile.TemporaryDirectory(prefix="yobiru muse ") as tmp:
            gw = FriendsGateway(Path(tmp))
            secret, config = gw.home / "chekusu.secret", gw.home / "gateway.json"
            secret.write_text(SECRET + "\n")
            cfg = json.loads(config.read_text())
            cfg.update(public_base_url=base, partners={"chekusu": {"secret_file": "chekusu.secret"}},
                       mcp={"enabled": True, "allowed_origins": []})
            config.write_text(json.dumps(cfg))
            for private in (secret, config):
                os.chmod(str(private), 0o600)
            gw.start()
            try:
                status, hdrs, body = gw.raw("GET", path)
                self.assertEqual((status, body), (200, ("muse-challenge=" + token).encode()))
                self.assertEqual(hdrs["content-type"], "text/plain; charset=utf-8")
                self.assertEqual([gw.raw("GET", other)[0] for other in (path + "0", O.MUSE_CHALLENGE)], [404, 404])
            finally:
                gw.stop()


class ClientTests(unittest.TestCase):
    def test_return_addresses(self):
        for good in ("https://a.example/cb", "https://a.example:8443/cb?x=1", "http://127.0.0.1:3000/cb", "http://localhost/cb",
                     "http://[::1]:9/cb", "cursor://anysphere.cursor-mcp/oauth/callback"):
            self.assertTrue(O.redirect_ok(good), good)
        for bad in ("http://a.example/cb", "https://a.example/cb#f", "https://u@a.example/cb", "javascript://a/%0aalert(1)",
                    "data:text/html,x", "https:///cb", "https://a.example/ cb", "https://a.example/;x", None, "",
                    "https://a.example:x/cb", "https://a b/cb", "http://localhost.evil.example/cb"):
            self.assertFalse(O.redirect_ok(bad), bad)
        self.assertTrue(O.redirect_matches(["http://127.0.0.1:1/cb"], "http://127.0.0.1:2/cb"))
        self.assertFalse(O.redirect_matches(["http://127.0.0.1:1/cb"], "http://127.0.0.1:2/other"))
        self.assertFalse(O.redirect_matches(["https://a.example:1/cb"], "https://a.example:2/cb"))

    def test_metadata_documents(self):
        api = mock.Mock(cfg={"public_base_url": "https://g.example", "mcp": {"sign_in_partner": "p", "sign_in_url": "u"}})
        oauth, url = O.OAuth(api, G), "https://app.example/client.json"
        doc = {"client_id": url, "client_name": "App", "redirect_uris": [REDIRECT]}
        with mock.patch.object(O, "fetch_json", return_value=(200, doc)) as fetch:
            self.assertEqual(oauth.client(url), ("App", [REDIRECT]))
            self.assertEqual(oauth.client(url), ("App", [REDIRECT]))
            self.assertEqual(fetch.call_count, 1)
        for answer in ((404, doc), (200, dict(doc, client_id="https://other.example/c")), (200, []),
                       (200, dict(doc, redirect_uris=["http://a.example/"]))):
            with mock.patch.object(O, "fetch_json", return_value=answer), self.assertRaises(O.Refused):
                oauth.client(url + "?" + str(answer[0]))
        for bad in ("http://app.example/c", "https://app.example", "https://app.example/", "https://app.example:8443/c",
                    "https://u@app.example/c", "https://app.example/a/../c", "https://app.example/c#f"):
            with mock.patch.object(O, "fetch_json") as fetch, self.assertRaises(O.Refused):
                oauth.client(bad)
            fetch.assert_not_called()
        # A document is never fetched from inside a private network.
        with mock.patch.object(C.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.5", 443))]), \
                self.assertRaises(O.Refused):
            oauth.client("https://inside.example/client.json")


class OffTests(unittest.TestCase):
    def test_without_the_partner_nothing_changes(self):
        with tempfile.TemporaryDirectory(prefix="yobiru oauth off ") as tmp:
            gw = FriendsGateway(Path(tmp)).start()
            try:
                for path in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource"):
                    self.assertEqual(gw.raw("GET", path)[0], 404)
                self.assertEqual(gw.mcp(None, {"jsonrpc": "2.0", "id": 1, "method": "ping"})[1]["www-authenticate"], "Bearer")
            finally:
                gw.stop()


if __name__ == "__main__":
    unittest.main()
