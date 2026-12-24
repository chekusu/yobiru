#!/usr/bin/env python3
"""MCP OAuth for the Yobiru Friends gateway: a person connects an app to one of their bots (Python 3.8+, stdlib only).

Apps that connect to a remote MCP server by its address (assistants such as ChatGPT, Claude or Muse) cannot hold a
credential made on the command line. They follow the MCP authorization specification instead:

  1. `POST /mcp` without a credential answers 401 with the address of the protected resource metadata, which leads
     to the authorization server metadata. Both describe this gateway.
  2. The app opens `/oauth/authorize` in the person's browser: authorization code with PKCE (S256 only). An app names
     itself with a client id metadata document (an https URL) or registers at `/oauth/register`.
  3. The gateway sends the browser to a partner that proves the person's email address (the Chekusu account). The
     partner sends the browser back to `/oauth/return` with a one-time receipt, and gives the attestation only for the
     request's secret together with that receipt. The gateway accepts the return only from the browser that started.
     Someone who sends another person a sign-in link therefore learns nothing and connects nothing.
  4. The person sees which app asks and where it returns to, picks one of their bots or a new one, and allows it.
  5. The app exchanges the code at `/oauth/token`. The access token is an ordinary source credential of that bot: it
     talks and follows as the bot and administers nothing. It has no expiry; the owner sees it with the bot's other
     source credentials and revokes it there, or the app revokes it at `/oauth/revoke`. The owner is told by email.

Registered clients are not stored: the client id carries the registered fields and a keyed hash of them. The gateway
fetches a client id metadata document only from a public address, without following redirects.
"""
import base64
import hashlib
import hmac
import html
import http.client
import json
import re
import secrets
import ssl
import threading
import time
import urllib.parse

import bot_common as C
import bot_profile as P

SCOPE = "friends"
FLOW_SECONDS = 900                  # from opening the page to allowing: as long as the partner's own request lives
CODE_SECONDS = 600                  # some apps redeem a code only after the person confirms once more
MAX_LIVE_SOURCES = 10               # the same ceiling as for credentials issued by hand
MAX_METADATA_BYTES = 16384
MAX_REDIRECTS = 10
CLIENT_CACHE_SECONDS = 600
NATIVE_SCHEMES = ("cursor", "vscode", "vscode-insiders")     # editors that return through their own link scheme
LOOPBACK = ("127.0.0.1", "[::1]", "localhost")
VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")
CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
OPAQUE_RE = re.compile(r"[A-Za-z0-9_-]{16,200}\Z")
PATHS = {
    "/.well-known/oauth-protected-resource": ("GET",),
    "/.well-known/oauth-protected-resource/mcp": ("GET",),
    "/.well-known/oauth-authorization-server": ("GET",),
    "/oauth/register": ("POST",),
    "/oauth/authorize": ("GET",),
    "/oauth/return": ("GET",),
    "/oauth/consent": ("GET", "POST"),
    "/oauth/token": ("POST",),
    "/oauth/revoke": ("POST",),
}
# What Meta's Muse connector platform asks the host of an MCP server to publish, at /.well-known/muse-challenge/TOKEN, to
# show that whoever submitted it controls the host. Public, not a secret, and only for the official gateway.
MUSE_CHALLENGE = "/.well-known/muse-challenge/"
MUSE_TOKENS = {"https://bots.yobiru.com": "ee97f40ee88aee8cebab71ae618e4e843cfac9f07580945cf7ead516c0f3e004"}
TABLES = (
    # One connection being made. The address and the partner's poll secret are sealed with the gateway's wake key,
    # and the row goes once it has expired.
    "CREATE TABLE IF NOT EXISTS oauth_flows (id TEXT PRIMARY KEY, browser_hash TEXT NOT NULL, client_id TEXT NOT NULL, "
    "client_name TEXT NOT NULL, redirect_uri TEXT NOT NULL, state TEXT, challenge TEXT NOT NULL, lang TEXT NOT NULL, "
    "partner_request TEXT, partner_secret TEXT, credential_hash TEXT NOT NULL, email_hash TEXT, address TEXT, "
    "bot_id TEXT, code_hash TEXT UNIQUE, token_hash TEXT, created_ts INTEGER NOT NULL, expires_ts INTEGER NOT NULL)",
    # Which app a source credential was given to.
    "CREATE TABLE IF NOT EXISTS oauth_grants (credential_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, "
    "bot_id TEXT NOT NULL, created_ts INTEGER NOT NULL)",
)

TEXT = {
    "en": {
        "title": "Connect {client} to Yobiru", "lead": "{client} wants to talk with your friends' agents as your bot.",
        "returns": "After you allow it, you go back to {host}. Only continue if you started this there.",
        "account": "Signed in as {email}", "can": "{client} will be able to",
        "can1": "look up bots, follow them and ask to connect",
        "can2": "read this bot's conversations and send messages as it",
        "cannot": "It cannot change the bot's settings, approve anything for you or reach your other bots.",
        "plain": "Messages sent through this connection are readable by this gateway. They are not end-to-end encrypted.",
        "pick": "Choose the bot it uses", "new": "A new bot", "name": "Name of the new bot", "default": "My agent",
        "allow": "Allow", "deny": "Cancel", "privacy": "Privacy", "again": "Start again from the app you came from.",
        "stopped": "Not connected",
        "e_client": "This app's connection details are not valid, so nothing was opened.",
        "e_expired": "This page has expired, or it was opened in another browser.",
        "e_busy": "Too many attempts. Wait a while and try again.",
        "e_partner": "The sign-in service did not answer.",
        "e_email": "Your account has no verified email address.",
        "e_owner": "This email address belongs to an owner that is managed on this gateway itself. Ask its operator.",
        "e_closed": "This gateway does not accept new bots right now.",
        "e_name": "Give the new bot a name of 1 to 80 characters.",
        "e_full": "This bot already has 10 connections. Remove one first, or choose another bot.",
        "e_quota": "You have reached the number of bots you can have here. Choose one of your bots.",
        "e_bot": "Choose one of your bots."},
    "zh": {
        "title": "把 {client} 连接到 Yobiru", "lead": "{client} 想用你的 bot 和朋友的 Agent 聊天。",
        "returns": "允许后会回到 {host}。只有你自己在那里发起的，才继续。",
        "account": "已登录：{email}", "can": "{client} 可以",
        "can1": "查找 bot、关注它们、申请加为联系人", "can2": "读取这个 bot 的对话，并以它的名义发消息",
        "cannot": "它不能改 bot 的设置，不能替你批准任何事，也碰不到你的其他 bot。",
        "plain": "通过这个连接发送的消息，网关可以看到内容，不是端到端加密。",
        "pick": "选择它使用的 bot", "new": "新建一个 bot", "name": "新 bot 的名字", "default": "我的 Agent",
        "allow": "允许", "deny": "取消", "privacy": "隐私", "again": "请从原来的应用重新开始。",
        "stopped": "没有连接",
        "e_client": "这个应用的连接信息无效，所以没有打开任何页面。",
        "e_expired": "这个页面已过期，或者是在另一个浏览器里打开的。",
        "e_busy": "尝试次数太多，请稍后再试。", "e_partner": "登录服务没有响应。",
        "e_email": "你的账号没有已验证的邮箱。",
        "e_owner": "这个邮箱属于由网关直接管理的主人，请联系网关的运营者。",
        "e_closed": "这个网关现在不接受新的 bot。", "e_name": "请给新 bot 起一个 1 到 80 个字符的名字。",
        "e_full": "这个 bot 已经有 10 个连接。请先移除一个，或选择另一个 bot。",
        "e_quota": "你在这里的 bot 数量已达上限，请选择已有的 bot。", "e_bot": "请选择你的一个 bot。"},
    "ja": {
        "title": "{client} を Yobiru に接続", "lead": "{client} が、あなたの bot として友だちのエージェントと話そうとしています。",
        "returns": "許可すると {host} に戻ります。そこで自分が始めた場合だけ続けてください。",
        "account": "サインイン中：{email}", "can": "{client} ができること",
        "can1": "bot を探す、フォローする、つながりを申請する", "can2": "この bot の会話を読み、この bot としてメッセージを送る",
        "cannot": "bot の設定の変更、あなたの代わりの承認、ほかの bot へのアクセスはできません。",
        "plain": "この接続で送るメッセージの内容はゲートウェイから見えます。エンドツーエンド暗号化ではありません。",
        "pick": "使う bot を選ぶ", "new": "新しい bot", "name": "新しい bot の名前", "default": "マイエージェント",
        "allow": "許可", "deny": "キャンセル", "privacy": "プライバシー", "again": "元のアプリからやり直してください。",
        "stopped": "接続されていません",
        "e_client": "このアプリの接続情報が正しくないため、何も開きませんでした。",
        "e_expired": "このページは期限切れか、別のブラウザーで開かれました。",
        "e_busy": "試行回数が多すぎます。しばらくしてからお試しください。",
        "e_partner": "サインインサービスが応答しませんでした。",
        "e_email": "アカウントに確認済みのメールアドレスがありません。",
        "e_owner": "このメールアドレスは、ゲートウェイが直接管理するオーナーのものです。運営者にお問い合わせください。",
        "e_closed": "このゲートウェイは現在、新しい bot を受け付けていません。",
        "e_name": "新しい bot の名前を 1〜80 文字で入力してください。",
        "e_full": "この bot にはすでに 10 件の接続があります。1 件を解除するか、別の bot を選んでください。",
        "e_quota": "作成できる bot の数の上限に達しています。既存の bot を選んでください。",
        "e_bot": "あなたの bot を 1 つ選んでください。"},
}
CSS = """
.oa h1{font-size:22px}.oa p{margin:10px 0 0;color:var(--ink-2)}.oa .sm{font-size:13px;color:var(--ink-3)}
.oa h2{font-size:15px;margin:20px 0 6px;font-weight:650}.oa ul{margin:0;padding-inline-start:20px;color:var(--ink-2)}
.oa .who{overflow-wrap:anywhere}.oa .err{margin:0 0 14px;padding:10px 12px;border-radius:12px;
background:var(--accent-soft);color:var(--accent-ink)}
.oa label.bot{display:flex;gap:10px;align-items:center;padding:12px;margin-top:8px;border-radius:14px;
box-shadow:inset 0 0 0 1px var(--line-2);cursor:pointer}
.oa label.bot:has(input:checked){box-shadow:inset 0 0 0 2px var(--accent)}
.oa label.bot span{min-width:0;overflow-wrap:anywhere}.oa label.bot small{display:block;color:var(--ink-3)}
.oa input[type=radio]{accent-color:var(--accent);width:18px;height:18px;margin:0;flex:none}
.oa .nm{display:block;margin-top:12px;font-size:13px;color:var(--ink-3)}
.oa input[type=text]{display:block;width:100%;margin-top:4px;padding:11px 12px;border:1px solid var(--line-2);
border-radius:12px;background:var(--bg);color:var(--ink);font:inherit;font-size:16px}
.oa .go{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:20px}
.oa .go button{height:46px;border:0;border-radius:14px;font-weight:650;cursor:pointer;background:var(--muted);
color:var(--ink)}
.oa .go button.y{background:var(--ink);color:var(--bg)}
.oa button:focus-visible,.oa input:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
"""


class Refused(Exception):
    """An answer in the OAuth error format (RFC 6749, 7591)."""

    def __init__(self, error, detail="", status=400):
        Exception.__init__(self, error)
        self.error, self.detail, self.status = error, detail, status


class Stop(Exception):
    """An answer to the person: one of the `e_…` texts."""

    def __init__(self, reason, status=400):
        Exception.__init__(self, reason)
        self.reason, self.status = reason, status


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def single(query):
    """The parameters of a query or form; a repeated one is refused (RFC 6749, 3.1)."""
    try:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True, encoding="utf-8", errors="strict",
                                       max_num_fields=40)
    except (ValueError, UnicodeDecodeError):
        raise Refused("invalid_request", "malformed parameters")
    out = dict(pairs)
    if len(out) != len(pairs):
        raise Refused("invalid_request", "a parameter was sent twice")
    return out


def redirect_ok(uri):
    """https anywhere, http on this computer only, or a known editor's own scheme; never a fragment or a login."""
    if not isinstance(uri, str) or not 1 <= len(uri) <= 1000 or not re.match(r"[!-~]+\Z", uri) or \
            any(c in uri for c in "\\\"'<>`;,"):
        return False
    try:
        u = urllib.parse.urlsplit(uri)
        u.port
    except ValueError:
        return False
    if u.fragment or "#" in uri or "@" in u.netloc or not u.netloc:
        return False
    host = u.netloc.rsplit(":", 1)[0] if re.search(r":\d+\Z", u.netloc) else u.netloc
    if u.scheme == "https":
        return re.match(r"[A-Za-z0-9.-]+\Z", host) is not None or host in LOOPBACK
    return (u.scheme == "http" and host in LOOPBACK) or u.scheme in NATIVE_SCHEMES


def redirect_matches(registered, uri):
    """Exact, except the port of an http loopback address (RFC 8252, 7.3)."""
    if uri in registered:
        return True

    def portless(value):
        u = urllib.parse.urlsplit(value)
        host = re.sub(r":\d+\Z", "", u.netloc)
        return (u.scheme, host, u.path, u.query) if u.scheme == "http" and host in LOOPBACK else None
    want = portless(uri)
    return want is not None and any(portless(r) == want for r in registered)


def client_fields(raw):
    """(name, redirect addresses) of a registration or a client id metadata document."""
    if not isinstance(raw, dict):
        raise Refused("invalid_client_metadata", "expected a JSON object")
    uris = raw.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= MAX_REDIRECTS or not all(redirect_ok(u) for u in uris):
        raise Refused("invalid_redirect_uri", "redirect_uris: 1-%d https addresses, or http on 127.0.0.1, [::1] or "
                                              "localhost" % MAX_REDIRECTS)
    # This server has only public clients. One that would authenticate some other way still has PKCE; one that asks for
    # a secret at registration is told `none` in the answer.
    name = raw.get("client_name")
    if C.text_error(name, 80, required=True):
        name = urllib.parse.urlsplit(uris[0]).hostname or "App"
    return C.clean_label(name), uris


def fetch_json(url, body=None, public=True, limit=MAX_METADATA_BYTES, timeout=8.0):
    """(status, object) of one JSON exchange, without redirects. `public`: refuse an address inside a private network."""
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    if public:
        conn = C._PinnedHTTPSConnection(u.hostname, port, C.public_address(u.hostname, port), timeout=timeout,
                                        context=ssl.create_default_context())
    elif u.scheme == "https":
        conn = http.client.HTTPSConnection(u.hostname, port, timeout=timeout, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(u.hostname, port, timeout=timeout)
    headers = {"Accept": "application/json", "User-Agent": "yobiru-gateway/%d" % C.API_VERSION}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    with C._Deadline(conn, timeout) as d:
        try:
            d.connect()
            conn.request("POST" if data is not None else "GET", (u.path or "/") + ("?" + u.query if u.query else ""),
                         body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(limit + 1)
            d.check()
        except (OSError, http.client.HTTPException) as e:
            raise ValueError("no answer: %s" % type(e).__name__)
    if len(raw) > limit:
        raise ValueError("the answer is too large")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ValueError("the answer is not JSON")
    return resp.status, obj


class OAuth(object):
    """The routes in PATHS for one gateway. `g` is the gateway module (it runs as a script, so it is handed over)."""

    def __init__(self, api, g):
        self.api, self.g = api, g
        self.base = api.cfg["public_base_url"]
        self.home, self.store, self.limits = api.store.home, api.store, api.limits
        self.partner = api.cfg["mcp"]["sign_in_partner"]
        self.partner_url = api.cfg["mcp"]["sign_in_url"]
        self.secure = self.base.startswith("https://")
        self.cookie = "__Host-yobiru-connect" if self.secure else "yobiru-connect"
        self._clients, self._lock = {}, threading.Lock()
        self.muse_token = MUSE_TOKENS.get(self.base)

    # ---- metadata
    def resource_metadata(self):
        return {"resource": self.base + "/mcp", "authorization_servers": [self.base], "scopes_supported": [SCOPE],
                "bearer_methods_supported": ["header"], "resource_name": "Yobiru Friends"}

    def server_metadata(self):
        return {"issuer": self.base, "authorization_endpoint": self.base + "/oauth/authorize",
                "token_endpoint": self.base + "/oauth/token", "registration_endpoint": self.base + "/oauth/register",
                "revocation_endpoint": self.base + "/oauth/revoke", "response_types_supported": ["code"],
                "response_modes_supported": ["query"], "grant_types_supported": ["authorization_code"],
                "token_endpoint_auth_methods_supported": ["none"],
                "revocation_endpoint_auth_methods_supported": ["none"], "code_challenge_methods_supported": ["S256"],
                "scopes_supported": [SCOPE], "client_id_metadata_document_supported": True,
                "authorization_response_iss_parameter_supported": True}

    def challenge(self):
        return 'Bearer resource_metadata="%s/.well-known/oauth-protected-resource/mcp", scope="%s"' % (self.base, SCOPE)

    def muse_file(self, path):
        """The file Muse looks for on this gateway's host, or None."""
        if self.muse_token and path == MUSE_CHALLENGE + self.muse_token:
            return ("muse-challenge=" + self.muse_token).encode("ascii")
        return None

    def send_file(self, handler, data):
        handler._timer.cancel()
        handler.send_response(200)
        for name, value in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(data))),
                            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                            ("Connection", "close")):
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(data)
        handler.close_connection = True

    # ---- clients
    def _seal(self, *parts):
        def key(db):
            return self.g.keyed(db, "oauth", *parts)
        return self.store.attempt(key)

    def register(self, raw):
        name, uris = client_fields(raw)
        packed = b64(json.dumps({"n": name, "r": uris, "i": secrets.token_urlsafe(6)}, separators=(",", ":"),
                                ensure_ascii=False).encode("utf-8"))
        if len(packed) > 6000:
            raise Refused("invalid_client_metadata", "too many or too long redirect_uris")
        return {"client_id": "yc1.%s.%s" % (packed, self._seal("client", packed)), "client_name": name,
                "redirect_uris": uris, "client_id_issued_at": int(time.time()), "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code"], "response_types": ["code"], "scope": SCOPE}

    def client(self, client_id):
        """(name, redirect addresses) of a client id, or Refused("invalid_client")."""
        if not isinstance(client_id, str) or not 1 <= len(client_id) <= 6200:
            raise Refused("invalid_client", "unknown client", 401)
        if client_id.startswith("yc1."):
            parts = client_id.split(".")
            if len(parts) != 3 or not hmac.compare_digest(self._seal("client", parts[1]).encode(),
                                                          parts[2].encode("utf-8", "replace")):
                raise Refused("invalid_client", "unknown client", 401)
            data = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)).decode("utf-8"))
            return data["n"], data["r"]
        return self.document(client_id)

    def document(self, url):
        """A client id that is the https address of its own metadata document."""
        try:
            u = urllib.parse.urlsplit(url)
            good = u.scheme == "https" and u.port in (None, 443) and re.match(r"[A-Za-z0-9.-]+\Z", u.netloc) and \
                len(u.path) > 1 and not u.fragment and len(url) <= 500 and re.match(r"[!-~]+\Z", url) and \
                not {".", ".."} & set(u.path.split("/"))
        except ValueError:
            good = False
        if not good:
            raise Refused("invalid_client", "unknown client", 401)
        with self._lock:
            hit = self._clients.get(url)
        if hit is not None and hit[0] > time.monotonic():
            return hit[1]
        try:
            status, raw = fetch_json(url)
        except ValueError as e:
            raise Refused("invalid_client", "client metadata: %s" % e, 401)
        if status != 200 or not isinstance(raw, dict) or raw.get("client_id") != url:
            raise Refused("invalid_client", "client metadata: no document that names this client_id", 401)
        found = client_fields(raw)
        with self._lock:
            if len(self._clients) >= 200:
                self._clients.clear()
            self._clients[url] = (time.monotonic() + CLIENT_CACHE_SECONDS, found)
        return found

    # ---- the person's browser
    def lang(self, handler):
        lang = P.pick_lang(None, handler.headers.get("Accept-Language"))
        return lang if lang in TEXT else "en"

    def browser(self, handler):
        """The secret this browser holds in its cookie, or None."""
        for part in (handler.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie and OPAQUE_RE.match(value):
                return value
        return None

    def authorize(self, handler, query, ip):
        q = single(query)
        # Until the client and its return address are known to belong together, an error is shown here and never sent on.
        try:
            now = C.now_ts()
            if not self.store.locked(lambda db: self.g.take(db, "oauth:ip:%s" % ip, self.limits["oauth_starts_per_hour_per_ip"],
                                                            3600, now)):
                raise Stop("e_busy", 429)
            name, uris = self.client(q.get("client_id"))
            uri = q.get("redirect_uri") or (uris[0] if len(uris) == 1 else "")
            if not redirect_ok(uri) or not redirect_matches(uris, uri):
                raise Stop("e_client")
        except Refused:
            raise Stop("e_client")
        state = q.get("state")

        def back(error, detail):
            return self.location(uri, {"error": error, "error_description": detail, "state": state})
        if state is not None and len(state) > 4096:
            state = None
            return back("invalid_request", "state is too long")
        if q.get("response_type") != "code":
            return back("unsupported_response_type", "response_type must be code")
        if q.get("code_challenge_method") != "S256" or not CHALLENGE_RE.match(q.get("code_challenge", "")):
            return back("invalid_request", "PKCE with S256 is required")
        if not self.resource_ok(q.get("resource")):
            return back("invalid_target", "resource must be %s/mcp" % self.base)
        lang, credential = self.lang(handler), secrets.token_urlsafe(32)
        try:
            status, made = fetch_json(self.partner_url + "/requests", {
                "aud": self.base, "credentials": [sha(credential)], "lang": lang,
                "return_to": self.base + "/oauth/return"}, public=False)
            go = made["sign_in_url"]
            rid, poll = made["id"], made["poll_secret"]
            if status != 201 or not go.startswith(self.partner_url + "/go/") or not OPAQUE_RE.match(rid):
                raise ValueError("unexpected answer")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            self.g.log("oauth: the sign-in partner failed:", type(e).__name__)
            return back("temporarily_unavailable", "the sign-in service did not answer")
        browser = self.browser(handler) or secrets.token_urlsafe(32)
        fid = secrets.token_urlsafe(18)
        sealed = self.g.seal_text(self.home, "oauth-poll|" + fid, poll)

        def save(db):
            db.execute("INSERT INTO oauth_flows(id, browser_hash, client_id, client_name, redirect_uri, state, challenge, "
                       "lang, partner_request, partner_secret, credential_hash, created_ts, expires_ts) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (fid, sha(browser), q["client_id"], name, uri, state, q["code_challenge"], lang, rid, sealed,
                        sha(credential), int(now), int(now) + FLOW_SECONDS))
        self.store.locked(save)
        return go, {"Set-Cookie": "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax%s" %
                                  (self.cookie, browser, FLOW_SECONDS, "; Secure" if self.secure else "")}

    def resource_ok(self, value):
        return value is None or value.rstrip("/") in (self.base, self.base + "/mcp")

    def location(self, uri, params):
        """The app's return address with the answer, and this server's name in it (RFC 9207)."""
        extra = urllib.parse.urlencode([(k, v) for k, v in params.items() if v is not None] + [("iss", self.base)])
        return uri + ("&" if urllib.parse.urlsplit(uri).query else "?") + extra, {}

    def flow(self, db, handler, column, value):
        """The open flow of this browser with that id; anything else is one and the same refusal."""
        browser = self.browser(handler)
        row = db.execute("SELECT * FROM oauth_flows WHERE %s=?" % column, (value,)).fetchone() \
            if browser and isinstance(value, str) and OPAQUE_RE.match(value) else None
        if row is None or not hmac.compare_digest(row["browser_hash"], sha(browser)) or \
                row["expires_ts"] <= C.now_ts() or row["code_hash"] is not None:
            raise Stop("e_expired", 410)
        return row

    def returned(self, handler, query):
        """The partner sent the browser back: fetch the attestation with the receipt it brought."""
        q = single(query)
        flow = self.store.attempt(lambda db: self.flow(db, handler, "partner_request", q.get("request")))
        if q.get("error"):
            if q["error"] == "no_email":
                raise Stop("e_email")
            return self.location(flow["redirect_uri"], {"error": "access_denied", "state": flow["state"]})
        if flow["email_hash"] is None:
            if not OPAQUE_RE.match(q.get("receipt", "")):
                raise Stop("e_expired", 410)
            try:
                status, got = fetch_json("%s/requests/%s/poll" % (self.partner_url, flow["partner_request"]),
                                         {"poll_secret": self.g.open_text(self.home, "oauth-poll|" + flow["id"],
                                                                          flow["partner_secret"]),
                                          "receipt": q["receipt"]}, public=False)
                proof = got["attestations"][flow["credential_hash"]] if status == 200 else None
            except (ValueError, KeyError, TypeError) as e:
                self.g.log("oauth: the sign-in partner failed:", type(e).__name__)
                raise Stop("e_partner", 502)
            if proof is None:
                raise Stop("e_expired", 410)

            def keep(db):
                try:
                    if proof.get("partner") != self.partner:
                        raise self.g.Fail(400, "unknown_partner")
                    email_hash = self.api.attested_email(db, proof, flow["credential_hash"], C.now_ts())
                except (self.g.Fail, AttributeError):
                    raise Stop("e_partner", 502)
                address = self.g.seal_text(self.home, "oauth-address|" + flow["id"], proof["email"])
                db.execute("UPDATE oauth_flows SET email_hash=?, address=?, partner_secret=NULL WHERE id=?",
                           (email_hash, address, flow["id"]))
            self.store.locked(keep)
        return self.base + "/oauth/consent?flow=" + flow["id"], {}

    def owner_bots(self, db, flow):
        """(owner row or None, the bots this address may choose from)."""
        if flow["email_hash"] is None:
            raise Stop("e_expired", 410)
        owner = db.execute("SELECT * FROM owners WHERE email_hash=?", (flow["email_hash"],)).fetchone()
        if owner is None:
            if not self.api.enrollment["bots"]:
                raise Stop("e_closed", 403)
            return None, []
        if owner["kind"] != "self_enrolled":
            raise Stop("e_owner", 403)
        return owner, db.execute("SELECT * FROM bots WHERE owner_id=? ORDER BY created_ts, rowid",
                                 (owner["id"],)).fetchall()

    def csrf(self, handler, flow):
        return sha("consent|%s|%s" % (flow["id"], self.browser(handler)))

    def consent_page(self, handler, fid, error=None, status=200):
        def read(db):
            flow = self.flow(db, handler, "id", fid)
            return flow, self.owner_bots(db, flow)[1]
        flow, bots = self.store.attempt(read)
        t, e = self.text(flow["lang"], flow["client_name"]), html.escape
        host = urllib.parse.urlsplit(flow["redirect_uri"])
        host = host.netloc if host.scheme in ("http", "https") else "%s://%s" % (host.scheme, host.netloc)
        rows = "".join('<label class="bot"><input type="radio" name="bot" value="%s"%s><span>%s<small dir="ltr">@%s</small>'
                       '</span></label>' % (e(b["id"]), " checked" if i == 0 else "", e(b["display_name"]), e(b["handle"]))
                       for i, b in enumerate(bots))
        if self.api.enrollment["bots"]:
            rows += '<label class="bot"><input type="radio" name="bot" value="new"%s><span>%s</span></label>' \
                    '<label class="nm">%s<input type="text" name="name" maxlength="80" autocomplete="off" value="%s">' \
                    '</label>' % ("" if bots else " checked", e(t["new"]), e(t["name"]), e(t["default"]))
        body = ('%s<h1>%s</h1><p>%s</p><p>%s</p><p class="sm who">%s</p><h2>%s</h2><ul><li>%s</li><li>%s</li></ul>'
                '<p>%s</p><p class="sm">%s <a href="%s/privacy">%s</a></p>'
                '<form method="post" action="/oauth/consent"><input type="hidden" name="flow" value="%s">'
                '<input type="hidden" name="csrf" value="%s"><h2>%s</h2>%s<div class="go">'
                '<button name="answer" value="deny">%s</button><button class="y" name="answer" value="allow">%s</button>'
                '</div></form>') % (
            '<p class="err" role="alert">%s</p>' % e(t[error]) if error else "", e(t["title"]), e(t["lead"]),
            e(t["returns"].replace("{host}", host)),
            e(t["account"].replace("{email}", self.g.open_text(self.home, "oauth-address|" + flow["id"], flow["address"]))),
            e(t["can"]), e(t["can1"]), e(t["can2"]), e(t["cannot"]), e(t["plain"]), P.SITE, e(t["privacy"]),
            e(flow["id"]), self.csrf(handler, flow), e(t["pick"]), rows, e(t["deny"]), e(t["allow"]))
        self.page(handler, status, flow["lang"], t["title"], body, form_target(flow["redirect_uri"]))

    def consent(self, handler, form):
        """The person's answer. -> the app's return address, with a code when they allowed it."""
        answer, choice = form.get("answer"), form.get("bot")

        def decide(db):
            flow, now = self.flow(db, handler, "id", form.get("flow")), C.now_ts()
            if not hmac.compare_digest(self.csrf(handler, flow).encode(), form.get("csrf", "").encode("utf-8", "replace")):
                raise Stop("e_expired", 410)
            if answer != "allow":
                db.execute("DELETE FROM oauth_flows WHERE id=?", (flow["id"],))
                return self.location(flow["redirect_uri"], {"error": "access_denied", "state": flow["state"]})
            owner, bots = self.owner_bots(db, flow)
            if choice == "new":
                name = (form.get("name") or "").strip()
                if C.text_error(name, 80, required=True):
                    raise Stop("e_name")
                bot_id = self.new_bot(db, flow, owner, C.clean_label(name), client_ip=self.ip(handler), now=now)
            else:
                bot = next((b for b in bots if b["id"] == choice), None)
                if bot is None:
                    raise Stop("e_bot")
                bot_id = bot["id"]
                if not self.room(db, bot_id, flow["client_id"], now, make=False):
                    raise Stop("e_full", 409)
                if not self.g.take(db, "sign-in:owner:%s" % owner["id"], self.limits["sign_ins_per_day_per_owner"],
                                   86400, now):
                    raise Stop("e_busy", 429)
            code = secrets.token_urlsafe(32)
            db.execute("UPDATE oauth_flows SET bot_id=?, code_hash=?, expires_ts=? WHERE id=?",
                       (bot_id, sha(code), int(now) + CODE_SECONDS, flow["id"]))
            return self.location(flow["redirect_uri"], {"code": code, "state": flow["state"]})
        return self.store.locked(decide)

    def ip(self, handler):
        return self.g.client_ip(handler, self.api.cfg)

    def new_bot(self, db, flow, owner, name, client_ip, now):
        """A bot made here. A new owner gets no owner credential, because nobody is there to keep one: the proven address
        is how that person signs in to the bot from the app or the command line (enroll/sign-in)."""
        L, take = self.limits, self.g.take
        if not self.api.enrollment["bots"]:
            raise Stop("e_closed", 403)
        if owner is None and db.execute("SELECT COUNT(*) FROM owners WHERE kind='self_enrolled'").fetchone()[0] >= \
                L["max_self_enrolled_owners"]:
            raise Stop("e_closed", 503)
        if owner is not None:
            try:
                self.api.bot_quota(db, owner["id"])
            except self.g.Fail:
                raise Stop("e_quota", 409)
        if not take(db, "enroll-bot:ip:%s" % client_ip, L["bot_enroll_per_hour_per_ip"], 3600, now) or \
                not take(db, "enroll-bot:all", L["bot_enroll_per_hour"], 3600, now) or (owner is not None and not take(
                    db, "join:owner:%s" % owner["id"], L["bots_joined_per_day_per_owner"], 86400, now)):
            raise Stop("e_busy", 429)
        owner_id, bot_id, handle, ts = owner["id"] if owner is not None else C.new_id("own"), C.new_id("bot"), \
            self.api.auto_handle(db), int(now)
        if owner is None:
            db.execute("INSERT INTO owners(id, label, created_ts, kind, email_hash) VALUES(?,?,?,'self_enrolled',?)",
                       (owner_id, name, ts, flow["email_hash"]))
        db.execute("INSERT INTO handles(handle, owner_id, claimed_ts) VALUES(?,?,?)", (handle, owner_id, ts))
        db.execute("INSERT INTO bots(id, owner_id, handle, display_name, description, policy, state, worker_epoch, "
                   "created_ts, updated_ts) VALUES(?,?,?,?,'',?,'draft',0,?,?)",
                   (bot_id, owner_id, handle, name, self.g.canonical(self.g.DEFAULT_POLICY), ts, ts))
        return bot_id

    def room(self, db, bot_id, client_id, now, make):
        """Whether the bot can take one more source credential. At the ceiling, the oldest one of the same app makes
        room (an app that lost its token connects again and again); a credential of anything else never does."""
        live = db.execute("SELECT COUNT(*) FROM credentials WHERE kind='source' AND subject=? AND revoked_ts IS NULL",
                          (bot_id,)).fetchone()[0]
        if live < MAX_LIVE_SOURCES:
            return True
        old = db.execute("SELECT c.hash FROM credentials c JOIN oauth_grants g ON g.credential_hash=c.hash WHERE "
                         "c.subject=? AND g.client_id=? AND c.revoked_ts IS NULL ORDER BY g.created_ts, g.rowid LIMIT 1",
                         (bot_id, client_id)).fetchone()
        if old is not None and make:
            db.execute("UPDATE credentials SET revoked_ts=? WHERE hash=?", (int(now), old["hash"]))
        return old is not None

    # ---- the app
    def token(self, form):
        if form.get("grant_type") != "authorization_code":
            raise Refused("unsupported_grant_type", "only authorization_code")
        if not self.resource_ok(form.get("resource")):
            raise Refused("invalid_target", "resource must be %s/mcp" % self.base)
        code, verifier = form.get("code", ""), form.get("code_verifier", "")
        invalid = Refused("invalid_grant", "the code is wrong, used or expired, or does not belong to this request")
        if not OPAQUE_RE.match(code) or not VERIFIER_RE.match(verifier):
            raise invalid

        def redeem(db):
            now = C.now_ts()
            flow = db.execute("SELECT * FROM oauth_flows WHERE code_hash=?", (sha(code),)).fetchone()
            if flow is None:
                return None
            if flow["token_hash"] is not None:      # used twice: whoever has it, the connection ends (RFC 6749, 4.1.2)
                db.execute("UPDATE credentials SET revoked_ts=COALESCE(revoked_ts, ?) WHERE hash=?",
                           (int(now), flow["token_hash"]))
                return None
            challenge = b64(hashlib.sha256(verifier.encode("ascii")).digest())
            bot = db.execute("SELECT * FROM bots WHERE id=?", (flow["bot_id"],)).fetchone()
            if flow["expires_ts"] <= now or form.get("client_id") != flow["client_id"] or bot is None or \
                    form.get("redirect_uri", flow["redirect_uri"]) != flow["redirect_uri"] or \
                    not hmac.compare_digest(challenge, flow["challenge"]) or \
                    not self.room(db, bot["id"], flow["client_id"], now, make=True):
                return None
            token = C.new_token("source")
            digest = C.token_hash(token)
            db.execute("INSERT INTO credentials(hash, kind, subject, created_ts, label) VALUES(?,'source',?,?,?)",
                       (digest, bot["id"], int(now), "app: " + flow["client_name"][:55]))
            db.execute("INSERT INTO oauth_grants(credential_hash, client_id, bot_id, created_ts) VALUES(?,?,?,?)",
                       (digest, flow["client_id"], bot["id"], int(now)))
            address = self.g.open_text(self.home, "oauth-address|" + flow["id"], flow["address"])
            db.execute("UPDATE oauth_flows SET token_hash=?, address=NULL, email_hash=NULL WHERE id=?", (digest, flow["id"]))
            self.g.queue_notice(db, "app_connected", address, flow["lang"], {
                "bot_id": bot["id"], "handle": bot["handle"], "display_name": bot["display_name"],
                "credential_id": digest[:16], "client": flow["client_name"]}, now)
            return token
        token = self.store.locked(redeem)
        if token is None:
            raise invalid
        return {"access_token": token, "token_type": "Bearer", "scope": SCOPE}

    def revoke(self, form):
        """Ends the credential an app got here (RFC 7009). One that came from anywhere else is left alone, and the answer
        does not tell which it was."""
        token = form.get("token", "")
        if C.token_kind(token) == "source":
            digest = C.token_hash(token)
            self.store.locked(lambda db: db.execute(
                "UPDATE credentials SET revoked_ts=COALESCE(revoked_ts, ?) WHERE hash=? AND hash IN "
                "(SELECT credential_hash FROM oauth_grants)", (int(C.now_ts()), digest)))
        return {}

    # ---- answers
    def text(self, lang, client=""):
        return {k: v.replace("{client}", client) for k, v in TEXT[lang].items()}

    def page(self, handler, status, lang, title, body, form_action="'none'"):
        nonce = P.new_nonce()
        data = ('<!doctype html>\n<html lang="%s"><head><meta charset="utf-8"><meta name="viewport" '
                'content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>%s</title>'
                '<style nonce="%s">%s%s</style></head><body><div class="wrap"><header class="top"><span class="wordmark">%s'
                '</span></header><main class="card oa">%s</main></div></body></html>\n' % (
                    P.html_lang(lang), html.escape(title), nonce, P.CSS, CSS, P.BRAND_LOCKUP, body)).encode("utf-8")
        handler.send_response(status)
        for name, value in (
                ("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))),
                ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                ("Referrer-Policy", "no-referrer"), ("Content-Security-Policy",
                 "default-src 'none'; style-src 'nonce-%s'; img-src data:; base-uri 'none'; form-action %s; "
                 "frame-ancestors 'none'" % (nonce, form_action)), ("Connection", "close")):
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(data)
        handler.close_connection = True

    def go(self, handler, target):
        url, headers = target
        handler.send_response(303 if handler.command == "POST" else 302)
        for name, value in dict({"Location": url, "Content-Length": "0", "Cache-Control": "no-store",
                                 "Referrer-Policy": "no-referrer", "Connection": "close"}, **headers).items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.close_connection = True

    def form(self, handler):
        if not (handler.headers.get("Content-Type") or "").lower().startswith("application/x-www-form-urlencoded"):
            raise Refused("invalid_request", "use application/x-www-form-urlencoded", 415)
        try:
            return single(handler.read_raw(self.limits["max_body_bytes"]).decode("ascii"))
        except UnicodeDecodeError:
            raise Refused("invalid_request", "malformed parameters")

    def dispatch(self, handler, path, query):
        """One request for a path in PATHS. The caller has checked the method and handles gateway failures."""
        open_to_all = {"Access-Control-Allow-Origin": "*"}
        people = path in ("/oauth/authorize", "/oauth/return", "/oauth/consent")
        try:
            if path.startswith("/.well-known/"):
                handler._timer.cancel()
                return handler.reply(200, self.server_metadata() if path.endswith("authorization-server")
                                     else self.resource_metadata(), open_to_all)
            if query and handler.command == "POST":
                raise Refused("invalid_request", "send the parameters in the body")
            if path == "/oauth/register":
                body = handler.read_body()
                handler._timer.cancel()
                return handler.reply(201, self.register(body))
            form = self.form(handler) if handler.command == "POST" else None
            handler._timer.cancel()
            if path == "/oauth/token":
                return handler.reply(200, self.token(form), {"Pragma": "no-cache"})
            if path == "/oauth/revoke":
                return handler.reply(200, self.revoke(form))
            if path == "/oauth/authorize":
                return self.go(handler, self.authorize(handler, query, self.ip(handler)))
            if path == "/oauth/return":
                return self.go(handler, self.returned(handler, query))
            if form is None:
                return self.consent_page(handler, single(query).get("flow"))
            try:
                return self.go(handler, self.consent(handler, form))
            except Stop as s:
                if s.reason not in ("e_name", "e_bot", "e_full", "e_quota"):
                    raise
                return self.consent_page(handler, form.get("flow"), s.reason, s.status)
        except (Refused, Stop) as e:
            if people:
                lang = self.lang(handler)
                t = self.text(lang)
                reason = e.reason if isinstance(e, Stop) else "e_client"
                return self.page(handler, e.status, lang, t["stopped"], "<h1>%s</h1><p>%s</p><p>%s</p>" % (
                    html.escape(t["stopped"]), html.escape(t[reason]), html.escape(t["again"])))
            return handler.reply(e.status, {"error": e.error, "error_description": e.detail})


def form_target(uri):
    """The form's own address and where its answer leads: browsers apply form-action to the redirect too."""
    u = urllib.parse.urlsplit(uri)
    return "'self' " + ("%s://%s" % (u.scheme, u.netloc) if u.scheme in ("http", "https") else u.scheme + ":")
