"""Owner approvals: ask the owner to sign an instruction with a passkey on their own device, then carry it.

Run as `yobiru approval ...` (see docs/APPROVALS.md). The owner opens a link to https://yobiru.com/approve, reads
exactly what they approve and signs it with a passkey (Face ID, fingerprint or the device PIN). The page and this
command meet at a drop on a Yobiru gateway, sealed with ChaCha20-Poly1305 under a key derived from the secret in the
link's fragment, which browsers never send: the gateway keeps only ciphertext and cannot read or change it unnoticed.

Nothing here can approve anything. Verification lives in tailmsg.py, which each receiver runs on its own against
the owner keys pinned in its data home; this module only builds requests for a signature, collects answers and pins
keys (the first one when the owner sets it up with this machine's agent, later ones only with a signed approval).

One passkey serves all of the owner's machines and bots, and it lives on the owner's own device (usually their
phone): `approval setup` gives a link where the owner confirms once, with Face ID, fingerprint or PIN, using the
yobiru.com passkey they already have. That signature names no key, so `approval wait` finds the passkey's public half
by its credential id in the relay's passkey directory (0.7.37; every machine that trusts a passkey lists it there)
and checks the signature with it before pinning. An owner without a passkey yet creates one on the same page. No
other computer is needed.

Friends: a bot's own agent (its native binding, in this data home) asks its owner to approve one message the bot
received (`approval for msg_...`). The intent names that bot on its gateway, the message, its sender, its exact text
and files; when the owner signs, `approval wait` checks it here against the same pinned keys and records the verdict.
"""
import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPROVE_PAGE = "https://yobiru.com/approve/"
DEFAULT_RELAY = "https://bots.yobiru.com"
RELAY_ENV = "YOBIRU_APPROVAL_RELAY"
PAGE_ENV = "YOBIRU_APPROVAL_PAGE"           # a test copy of the page; real keys are bound to https://yobiru.com
DROP_ID_DOMAIN = b"yobiru-drop-id\n"
DROP_KEY_DOMAIN = b"yobiru-drop-key\n"
DEFAULT_EXPIRES = 3600
SETUP_EXPIRES = 86400                        # a setup link waits a day, as long as its drop lasts
POLL_SECONDS = 3
LONG_WAIT = 86400                            # `approval wait REF --timeout 86400`: until the owner answers or the
                                             # link expires (a drop lasts a day)
HELD_READ = 25                               # seconds a 0.7.39 relay holds a drop read until the answer arrives
DISCOVERY_TIMEOUT = 3.0                      # seconds per receiver asked for the owner's passkey
DISCOVERY_MAX = 64                           # machines asked at most
UPGRADE_NOTE = "does not share its owner keys yet"     # marks a receiver to upgrade in discovery notes
MODES = ("sign", "register", "add-key", "claim")
MESSAGE_EXPIRES = "1d"                       # a message signed for a friend's bot: time to sign it and send it
SENDER_KEYS_FILE = "friends_sender_keys.json"     # owner keys of other people's bots, pinned at their first signature
PUBLISHED_FILE = "published_keys.json"       # under approvals/: {relay: [key ids listed in its passkey directory]}
DROP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{32}\Z")


class Fail(Exception):
    pass


def _modules():
    if str(HERE / "public_bots") not in sys.path:
        sys.path.insert(0, str(HERE / "public_bots"))
    import bot_common
    import bot_e2e
    return bot_common, bot_e2e


def _client():
    """The Friends client (public_bots/bot_client.py), for the bots and claimed jobs of this data home."""
    _modules()
    import bot_client
    return bot_client


def out(obj):
    print(json.dumps(obj, ensure_ascii=True, indent=2))


def parse_duration(text):
    m = re.fullmatch(r"\s*(\d{1,7})\s*([smhd]?)\s*", str(text))
    if not m:
        raise Fail("durations look like 90s, 30m, 1h or 2d")
    seconds = int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    if not 60 <= seconds <= 7 * 86400:
        raise Fail("an approval lasts from 1 minute to 7 days")
    return seconds


# ---------------------------------------------------------------- drops
def drop_parts(secret):
    """-> (drop id, AEAD key) for a link secret. The id is a hash, so the gateway learns nothing of the key."""
    did = _tm.b64u(hashlib.sha256(DROP_ID_DOMAIN + secret).digest())[:32]
    return did, hashlib.sha256(DROP_KEY_DOMAIN + secret).digest()


def seal(key, did, slot, obj):
    _, E = _modules()
    nonce = secrets.token_bytes(12)
    plain = json.dumps(obj, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return _tm.b64u(nonce + E.aead_encrypt(key, nonce, plain, ("yobiru-drop-v1:%s:%s" % (slot, did)).encode("ascii")))


def unseal(key, did, slot, text):
    _, E = _modules()
    raw = _tm.unb64u(text, _tm.DROP_SLOT_MAX, "drop")
    try:
        plain = E.aead_decrypt(key, raw[:12], raw[12:], ("yobiru-drop-v1:%s:%s" % (slot, did)).encode("ascii"))
        obj = json.loads(plain.decode("utf-8"))
    except Exception:
        raise Fail("the drop's %s does not open with this link (wrong link, or it was tampered with)" % slot)
    if not isinstance(obj, dict) or obj.get("v") != 1:
        raise Fail("the drop's %s is not a Yobiru approval drop" % slot)
    return obj


def relay_url(arg):
    C, _ = _modules()
    try:
        return C.normalize_base_url(arg or os.environ.get(RELAY_ENV) or DEFAULT_RELAY)
    except ValueError as e:
        raise Fail("relay: %s" % e)


def link_for(relay, secret):
    host = urllib.parse.urlsplit(relay).hostname
    r = host if relay == "https://" + host else relay
    return (os.environ.get(PAGE_ENV) or APPROVE_PAGE) + "#" + urllib.parse.urlencode({"r": r, "s": _tm.b64u(secret)})


def parse_link(text):
    """-> (relay, secret) from an approval link."""
    frag = urllib.parse.urlsplit(text.strip()).fragment
    q = urllib.parse.parse_qs(frag)
    if set(q) != {"r", "s"} or len(q["r"]) != 1 or len(q["s"]) != 1:
        raise Fail("not an approval link")
    r = q["r"][0]
    relay = relay_url(r if "://" in r else "https://" + r)
    secret = _tm.unb64u(q["s"][0], 64, "link secret")
    if len(secret) != 32:
        raise Fail("not an approval link")
    return relay, secret


def drop_call(relay, method, path, data=None, timeout=20):
    C, _ = _modules()
    try:
        if data is None:
            status, obj = C.api_call(relay, method, path, timeout=timeout)
        else:
            status, kind, raw = C.post_raw(relay, path, data.encode("ascii"), {"Content-Type": "text/plain"}, timeout=20)
            obj = json.loads(raw.decode("utf-8")) if raw else {}
    except C.ApiError as e:
        raise Fail("relay %s: %s" % (relay, e))
    except ValueError:
        raise Fail("relay %s answered something unexpected" % relay)
    return status, obj


def pending_dir(home):
    d = Path(home) / "approvals" / "pending"
    d.mkdir(parents=True, exist_ok=True)
    for p in (d.parent, d):
        os.chmod(str(p), 0o700)
    return d


def save_pending(home, rec):
    _tm.write_private_json(pending_dir(home) / (rec["id"] + ".json"), rec)


def open_drop(home, relay, mode, ask, expires_at, purpose, bot=None):
    """Open a drop for the owner's answer and save it as pending here. When this data home is the agent of a Friends
    bot on the relay's gateway (`bot`, or the only one here), the gateway is asked to wake that bot when the owner
    answers (0.7.39), so the owner never has to come back and say they signed."""
    while True:     # a ref is typed as a command argument: never one that starts with "-"
        secret = secrets.token_bytes(32)
        did, key = drop_parts(secret)
        if not did.startswith("-"):
            break
    sealed = seal(key, did, "ask", ask)
    if len(sealed) > _tm.DROP_SLOT_MAX:
        raise Fail("this request for a signature is too large to send (%d characters sealed, at most %d): approve "
                   "fewer files, or remove unused owner keys" % (len(sealed), _tm.DROP_SLOT_MAX))
    status, obj = drop_call(relay, "POST", "/v1/approval-drops/%s/ask" % did, sealed)
    if status not in (200, 201) or obj.get("ok") is not True:
        raise Fail("the relay did not open the drop (HTTP %s %s)" % (status, obj.get("error", "")))
    link = link_for(relay, secret)
    rec = {"v": 1, "id": did, "mode": mode, "relay": relay, "secret": _tm.b64u(secret), "link": link,
           "created_at": _tm.iso(_tm.now_utc()), "expires_at": expires_at, "purpose": purpose,
           "intent": ask.get("intent")}
    rec["wake"] = watch_drop(home, relay, did, bot) if bot is not False else None
    save_pending(home, rec)
    publish_keys(home, relay)
    return rec


# ---------------------------------------------------------------- telling the agent the owner answered (0.7.39)
def wake_bot(home, relay, prefer=None):
    """(bot id, handle, native binding token) of the Friends bot this data home answers for on the relay's gateway:
    `prefer` when this home holds its native binding there, else the only such bot. None when there is none, or
    several and none is named: then nobody can be woken for this home, and the agent waits instead."""
    if not (Path(home) / "public" / "credentials.json").is_file():
        return None
    try:
        creds = _client().State(home).creds()
    except SystemExit:
        return None
    workers = ((creds.get("gateways") or {}).get(relay) or {}).get("workers") or {}
    native = [(bot_id, w) for bot_id, w in sorted(workers.items())
              if isinstance(w, dict) and w.get("adapter") == "native" and isinstance(w.get("token"), str)]
    hits = [x for x in native if (prefer or "").lstrip("@") in (x[0], (x[1].get("handle") or "").lstrip("@"))] \
        if prefer else native
    if len(hits) != 1:
        return None
    bot_id, w = hits[0]
    handle = (w.get("handle") or "").lstrip("@")
    return bot_id, handle if _tm.FRIENDS_HANDLE_RE.fullmatch(handle) else None, w["token"]


def watch_drop(home, relay, did, prefer=None):
    """Best effort: ask the relay to wake this home's bot when the owner answers drop `did`. -> what the agent is
    told about it ({"bot", "handle", "routes"}), or None (no bot here, or a relay older than 0.7.39)."""
    found = wake_bot(home, relay, prefer)
    if found is None:
        return None
    bot_id, handle, token = found
    C, _ = _modules()
    try:
        status, obj = C.api_call(relay, "POST", "/v1/approval-drops/%s/watch" % did, {}, token, timeout=10)
    except Exception:
        return None
    if status not in (200, 201) or not isinstance(obj, dict) or obj.get("ok") is not True:
        return None
    routes = [x for x in obj.get("wake_routes") or [] if x in ("connector", "hosted")]
    return {"bot": bot_id, "handle": handle, "routes": routes}


def wait_command(ref):
    return "yobiru approval wait %s --timeout %d" % (ref, LONG_WAIT)


def follow_up(rec):
    """How the agent learns that the owner answered, so it never asks them to come back and say so: a wake through
    this home's bot when the gateway can send one, and waiting in the background where the agent can run that."""
    wake, ref = rec.get("wake"), rec["id"]
    who = None
    if wake:
        who = "@%s" % wake["handle"] if wake.get("handle") else wake["bot"]
    if wake and wake.get("routes"):
        then = ("Do not ask your owner to tell you when they have signed. The gateway wakes %s (its %s) with a "
                "`yobiru.approval` wake for %s as soon as they answer; then run `yobiru approval wait %s --timeout 0` "
                "and do what its `next` says. If you can run a command in the background, also start `%s` now: it "
                "returns the moment they answer. Tell your owner `tell_owner`."
                % (who, " and ".join("hosted wake" if r == "hosted" else r for r in wake["routes"]), ref, ref,
                   wait_command(ref)))
    else:
        then = ("Do not ask your owner to tell you when they have signed. Start `%s` now in the background (it returns "
                "the moment they answer, or when the link expires) and do what its `next` says; then tell your owner "
                "`tell_owner`. If you cannot run a command in the background, run `yobiru approval wait %s --timeout 0` "
                "at the start of your next turn instead%s." % (wait_command(ref), ref, "" if not wake else
                                                               " (%s has no connector or hosted wake to be woken "
                                                               "through)" % who))
    out = {"wait_in_background": wait_command(ref), "then": then,
           "tell_owner": "No need to come back and tell me when you have signed: I continue by myself."}
    if wake:
        out["wakes"] = dict(wake)
    return out


# ---------------------------------------------------------------- passkey directory
def directory_lists(relay, rec):
    """True when the relay's passkey directory lists exactly this public key under its credential id (False when not,
    or on a relay without a directory). It is asked only for the keys a signature in hand fits."""
    try:
        status, obj = drop_call(relay, "GET", "/v1/passkeys/%s/%s" % (rec["credential_id"],
                                                                      _tm.owner_key_listing(rec)))
    except Fail:
        return False
    if status != 200 or not isinstance(obj, dict) or not isinstance(obj.get("key"), dict):
        return False
    return obj["key"] == {f: rec[f] for f in ("alg", "public_key", "credential_id", "rp_id", "origin")}


def publish_keys(home, relay):
    """Best effort, once per key and relay: list the passkeys pinned here in the relay's passkey directory (public
    halves only, without labels), so the owner's next machine or bot finds them by credential id. Nothing in it is
    secret: a listed key can only check a signature made with that very passkey."""
    try:
        pinned = _tm.load_owner_keys(home)
    except Exception:
        return
    if not pinned:
        return
    path = Path(home) / "approvals" / PUBLISHED_FILE
    try:
        done = json.loads(path.read_text(encoding="utf-8"))
        done = done if isinstance(done, dict) else {}
    except (OSError, ValueError):
        done = {}
    sent = set(x for x in done.get(relay) or [] if isinstance(x, str))
    todo = [k for k in pinned if k["id"] not in sent]
    if not todo:
        return
    C, _ = _modules()
    for k in todo:
        body = {"key": {f: k[f] for f in ("alg", "public_key", "credential_id", "rp_id", "origin")}}
        try:
            status, obj = C.api_call(relay, "POST", "/v1/passkeys", body, timeout=5)
        except Exception:
            continue
        if status in (200, 201) and isinstance(obj, dict) and obj.get("ok") is True:
            sent.add(k["id"])
    done[relay] = sorted(sent)
    try:
        pending_dir(home)
        _tm.write_private_json(path, done)
    except OSError:
        pass


def find_pending(home, ref):
    """A pending drop by link, id or unique id prefix; a link from elsewhere (another machine's blocked answer)
    is adopted on first use."""
    if "#" in ref:
        relay, secret = parse_link(ref)
        did, _ = drop_parts(secret)
        path = pending_dir(home) / (did + ".json")
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"v": 1, "id": did, "mode": None, "relay": relay, "secret": _tm.b64u(secret), "link": ref.strip(),
                "created_at": _tm.iso(_tm.now_utc()), "expires_at": None, "purpose": {"adopted": True}, "intent": None}
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,32}", ref):
        raise Fail("give an approval link or the id `approval request` printed")
    hits = sorted(pending_dir(home).glob(ref + "*.json"))
    if len(hits) != 1:
        raise Fail("no unique pending approval matching %r" % ref)
    return json.loads(hits[0].read_text(encoding="utf-8"))


# ---------------------------------------------------------------- local identity and keys
def ctx_for(home):
    return _tm.Ctx(home)


def self_identity(home):
    """(host, node id) of this machine, as a receiver here checks an approval's recipient."""
    try:
        node = ctx_for(home).self_node()
    except Exception as e:
        raise Fail("this machine's Tailscale identity is unavailable (%s); owner keys belong to a receiver's "
                   "data home" % e)
    return node["node"], _tm.stable_peer_id(node.get("stable_id"))


def keys(home):
    try:
        return _tm.load_owner_keys(home)
    except _tm.ApprovalError as e:
        raise Fail(str(e))


def home_bots(home):
    """[(gateway, bot id, handle)] of the Friends bots whose native binding (worker credential) this data home holds:
    the bots an owner approval made here may name instead of this machine."""
    if not (Path(home) / "public" / "credentials.json").is_file():
        return []
    try:
        creds = _client().State(home).creds()
    except SystemExit:
        raise Fail("this data home's Friends credentials could not be read")
    found = []
    for base, g in sorted((creds.get("gateways") or {}).items()):
        for bot_id, w in sorted(((g or {}).get("workers") or {}).items()):
            handle = (w.get("handle") or "").lstrip("@") if isinstance(w, dict) else ""
            found.append((base, bot_id, handle if _tm.FRIENDS_HANDLE_RE.fullmatch(handle or "") else None))
    return found


def bot_pairs(home):
    return [(b[0], b[1]) for b in home_bots(home)]


def friends_target(home, ref=None):
    """The recipient of an approval for one Friends bot of this data home, by bot id or handle (or the only one)."""
    bots = home_bots(home)
    hits = [b for b in bots if (ref or "").lstrip("@") in (b[1], b[2])] if ref else bots
    if len(hits) != 1:
        held = ", ".join("@%s (%s)" % (b[2], b[1]) if b[2] else b[1] for b in bots) or "none"
        raise Fail("name one Friends bot whose native binding this data home holds with --bot (held here: %s)" % held
                   if ref is None or not hits else "this data home holds no binding for %s (held here: %s)" % (ref, held))
    base, bot_id, handle = hits[0]
    to = {"gateway": base, "bot": bot_id}
    if handle:
        to["handle"] = handle
    return to


def identity(home, bot_ref=None):
    """Who this data home is to its owner keys: one of its Friends bots (--bot, or the only one when this machine
    has no Tailscale identity), else this machine as a receiver."""
    if bot_ref:
        return friends_target(home, bot_ref)
    try:
        host, node_id = self_identity(home)
    except Fail as e:
        if len(home_bots(home)) == 1:
            return friends_target(home)
        raise Fail("%s; for a Friends bot whose binding this data home holds, pass --bot BOT" % e)
    to = {"host": host}
    if node_id:
        to["node"] = node_id
    return to


def audience(home, to):
    """(host, node id, bots) to check an intent's recipient against: this machine for a machine, this data home's
    bots for a bot."""
    if _tm.is_friends_recipient(to):
        return None, None, bot_pairs(home)
    host, node_id = self_identity(home)
    return host, node_id, ()


def sign_ask(intent_raw, pinned):
    return {"v": 1, "mode": "sign", "intent": _tm.b64u(intent_raw), "credentials": [k["credential_id"] for k in pinned],
            "keys": [{"fingerprint": k["fingerprint"], "label": k["label"]} for k in pinned]}


def save_approval(home, blob, intent, digest, link=None, extra=None):
    d = Path(home) / "approvals"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(str(d), 0o700)
    ref = digest[:16]
    _tm.write_private_json(d / (ref + ".json"), dict({"v": 1, "approval": blob, "intent": intent, "digest": digest,
                                                      "saved_at": _tm.iso(_tm.now_utc()), "link": link}, **(extra or {})))
    return ref


def intent_summary(intent):
    s = {"type": intent["type"], "to": intent["to"], "expires_at": intent["expires_at"]}
    if intent["type"] == _tm.APPROVAL_TYPE:
        s.update(instruction=intent["instruction"], files=intent.get("files", []), uses=intent["uses"],
                 requester=intent.get("from"))
        if "message" in intent:
            s["message"] = intent["message"]
    elif intent["type"] == _tm.OWNER_MESSAGE_TYPE:
        s.update(text=intent["instruction"], files=intent.get("files", []), sender=intent["from"])
    elif intent["type"] == _tm.KEY_ADD_TYPE:
        s["key"] = _tm.owner_key_record(intent["key"])["fingerprint"]
    elif intent["type"] == _tm.KEY_REMOVE_TYPE:
        s["key_id"] = intent["key_id"]
    return s


def new_intent(kind, to, expires, extra):
    now = _tm.now_utc()
    intent = {"type": kind, "v": 1, "to": to, "nonce": _tm.b64u(secrets.token_bytes(16)),
              "issued_at": _tm.iso(now), "expires_at": _tm.iso(now + dt.timedelta(seconds=expires))}
    intent.update(extra)
    _tm.validate_intent(intent)
    raw = _tm.json_canonical(intent).encode("utf-8")
    if len(raw) > _tm.INTENT_MAX_BYTES:
        raise Fail("the approval is %d bytes once encoded, more than %d: shorten the instruction (characters outside "
                   "the basic set, such as emoji, take 12 bytes each) or approve fewer files"
                   % (len(raw), _tm.INTENT_MAX_BYTES))
    return intent, raw


def file_items(paths):
    items, names = [], set()
    for p in paths:
        path = Path(p).expanduser()
        if not path.is_file():
            raise Fail("no such file: %s" % p)
        name = _tm.safe_name(path.name)
        if name in names:
            raise Fail("two approved files are named %s" % name)
        names.add(name)
        items.append({"name": name, "sha256": _tm.sha256_file(path), "size": path.stat().st_size})
    return items


def peer_info(home, peer):
    """/info of a receiver: its name, StableID principal, how it sees this machine and its owner keys."""
    ctx = ctx_for(home)
    addr, agent = _tm.split_addr(peer)
    host, port = _tm.split_peer(addr, int(ctx.cfg["port"]))
    try:
        fqdn, ip = ctx.resolve(host)
        status, info = _tm.http_json(ip, port, "GET", "/info", host=fqdn, timeout=5, deadline=5, limit=64 * 1024)
    except Exception as e:
        raise Fail("could not reach %s for its identity and owner keys: %s" % (host, e))
    if status != 200 or not isinstance(info, dict) or info.get("node") != fqdn:
        raise Fail("%s did not answer /info as itself (HTTP %s)" % (fqdn, status))
    if _tm.OWNER_APPROVAL_CAPABILITY not in (info.get("capabilities") or []):
        raise Fail("%s runs a Yobiru receiver without owner approvals; upgrade it to 0.7.30 or later first" % fqdn)
    if agent is not None and _tm.agent_name_error(agent):
        raise Fail("bad agent %r" % agent)
    return fqdn, (_tm.norm_agent(agent) if agent else None), info


def tailnet_receivers(ctx):
    """[(fqdn, ip)] of this machine and its online peers, from one `tailscale status`: every place a receiver of
    the owner's may run (this machine too: another data home's receiver may hold the key)."""
    st = ctx.status()
    found = []
    entries = [(True, st.get("Self"))] + [(False, n) for n in (st.get("Peer") or {}).values()]
    for is_self, n in entries:
        if not isinstance(n, dict) or not (is_self or n.get("Online") is True):
            continue
        fq = (n.get("DNSName") or "").rstrip(".").lower()
        ips = [i for i in n.get("TailscaleIPs") or [] if isinstance(i, str)]
        v4 = [i for i in ips if ":" not in i]
        if fq and ips:
            found.append((fq, (v4 or ips)[0]))
    return found[:DISCOVERY_MAX]


def receiver_keys(ctx, fqdn, ip, port):
    """-> ([owner key records], problem or None) that one receiver says it trusts, from its authenticated /info.
    A receiver before 0.7.35 lists no public keys; it is reported, not used."""
    try:
        status, info = _tm.http_json(ip, port, "GET", "/info", host=fqdn, timeout=DISCOVERY_TIMEOUT,
                                     deadline=DISCOVERY_TIMEOUT, limit=64 * 1024)
    except Exception as e:
        return [], "unreachable (%s)" % (type(e).__name__)
    if status != 200 or not isinstance(info, dict) or info.get("node") != fqdn:
        return [], "no Yobiru receiver answered (HTTP %s)" % status
    listed = [k for k in info.get("owner_keys") or [] if isinstance(k, dict)][:_tm.OWNER_KEYS_MAX]
    recs = []
    for k in listed:
        try:
            recs.append(_tm.owner_key_record({f: k[f] for f in _tm.OWNER_KEY_FIELDS if f in k}))
        except _tm.ApprovalError:
            continue
    if listed and not recs:
        return [], "runs Yobiru %s, which %s (0.7.35 or later does)" % (
            info.get("version") or "older than 0.7.35", UPGRADE_NOTE)
    return recs, None


def has_tailnet(home):
    try:
        self_identity(home)
        return True
    except Fail:
        return False


def discover_keys(home, sources=()):
    """The owner's passkeys as their other receivers trust them: [{"key", "from": [machines]}], the key most
    machines trust first. `sources` (--from) names the machines to ask; otherwise every online machine of the
    tailnet is asked. Nothing found is not an error: setup then has the owner create a passkey."""
    ctx = ctx_for(home)
    port = int(ctx.cfg["port"])
    targets, notes = [], []
    if sources:
        for src in sources:
            host, p = _tm.split_peer(src, port)
            try:
                fqdn, ip = ctx.resolve(host)
            except Exception as e:
                notes.append("%s: %s" % (host, e))
                continue
            targets.append((fqdn, ip, p))
    elif ctx.connector():
        notes.append("this computer reaches the tailnet through a connector and cannot list its machines: name "
                     "one of the owner's receivers with --from")
    else:
        try:
            targets = [(fq, ip, port) for fq, ip in tailnet_receivers(ctx)]
        except Exception as e:
            notes.append("could not list the tailnet's machines: %s" % e)
    import concurrent.futures
    found, asked = {}, {}
    if targets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
            results = list(pool.map(lambda t: receiver_keys(ctx, *t), targets))
        for (fqdn, _, _), (recs, problem) in zip(targets, results):
            asked[fqdn] = problem
            for rec in recs:
                entry = found.setdefault(rec["id"], {"key": rec, "from": []})
                if fqdn not in entry["from"]:
                    entry["from"].append(fqdn)
    if sources:
        notes += ["%s: %s" % (m, why) for m, why in sorted(asked.items()) if why]
    else:
        notes += ["%s: %s" % (m, why) for m, why in sorted(asked.items()) if why and UPGRADE_NOTE in why]
    ranked = sorted(found.values(), key=lambda e: (-len(e["from"]), e["key"]["fingerprint"]))
    return ranked, len(asked), notes


def key_line(entry):
    rec = entry["key"]
    return {"fingerprint": rec["fingerprint"], "label": rec["label"], "trusted_by": entry["from"]}


# ---------------------------------------------------------------- commands
def cmd_request(home, a):
    """Ask the owner to approve an instruction for one agent on one of their receivers."""
    expires, files = parse_duration(a.expires), file_items(a.file)
    fqdn, agent, info = peer_info(home, a.peer)
    to = {"host": fqdn}
    if agent:
        to["agent"] = agent
    if isinstance(info.get("node_id"), str) and _tm.stable_id_from_peer(info["node_id"]):
        to["node"] = info["node_id"]
    extra = {"instruction": a.instruction, "files": files, "uses": a.uses}
    caller = info.get("caller") if isinstance(info.get("caller"), dict) else {}
    if not a.any_requester:
        frm = {}
        if isinstance(caller.get("node"), str) and _tm.HOST_RE.fullmatch(caller["node"].rstrip(".").lower()):
            frm["host"] = caller["node"].rstrip(".").lower()
        if isinstance(caller.get("id"), str) and _tm.stable_id_from_peer(caller["id"]):
            frm["node"] = caller["id"]
        if frm:
            extra["from"] = frm
    intent, raw = new_intent(_tm.APPROVAL_TYPE, to, expires, extra)
    creds = [k["credential_id"] for k in info.get("owner_keys") or [] if isinstance(k, dict) and
             isinstance(k.get("credential_id"), str)]
    if not creds:
        raise Fail("%s trusts no owner key yet: ask its agent to run `yobiru approval setup` with the owner first" % fqdn)
    ask = {"v": 1, "mode": "sign", "intent": _tm.b64u(raw), "credentials": creds[:16],
           "keys": [{"fingerprint": k.get("fingerprint"), "label": k.get("label")} for k in info["owner_keys"][:16]]}
    rec = open_drop(home, relay_url(a.relay), "sign", ask, intent["expires_at"],
                    {"request_to": a.peer, "files": [str(Path(f).expanduser().absolute()) for f in a.file]})
    out(dict({"ok": True, "state": "waiting_for_owner", "ref": rec["id"], "link": rec["link"],
              "approval": intent_summary(intent),
              "next": "give the owner this link; when they have signed, `yobiru approval wait %s` prints the "
                      "`yobiru request send %s ... --approval ID` command that sends it (the same files)"
                      % (rec["id"], a.peer)}, **follow_up(rec)))


def friends_job(home, mid, bot_ref=None):
    """-> (gateway, bot id, job) for a message one of this data home's bots claimed (`public job claim`), opened
    here as its agent read it (end-to-end encrypted text included)."""
    B = _client()
    try:
        st = B.State(home)
        lease = st.load("leases.json")["leases"].get(mid)
        if not lease or not lease.get("native"):
            raise Fail("%s is not a message this data home's bot has claimed: claim it first (`yobiru public job claim "
                       "BOT %s`)" % (mid, mid))
        base, bot_id = lease["gateway"], lease["bot_id"]
        job = B.opened(st, base, B.redact_job(B.cached_job(st, mid, lease)))
    except SystemExit:
        raise Fail("the claimed message %s could not be read here" % mid)
    if bot_ref and bot_ref.lstrip("@") not in (bot_id, dict((b[1], b[2]) for b in home_bots(home)).get(bot_id)):
        raise Fail("%s was claimed for %s, not %s" % (mid, bot_id, bot_ref))
    return base, bot_id, job


def cmd_for_message(home, a):
    """A Friends bot's agent asks its owner to approve one message the bot received, exactly as it arrived."""
    if a.uses != 1:
        raise Fail("an approval for one message is used once")
    base, bot_id, job = friends_job(home, a.id, a.bot)
    content = job.get("untrusted_content") or {}
    if isinstance(content.get("e2e"), dict) and not content["e2e"].get("opened"):
        raise Fail("this device could not open the sealed message (%s), so it cannot be shown to the owner"
                   % content["e2e"].get("error"))
    if content.get("attachments_withheld") or content.get("attachments_stashed"):
        raise Fail("this message's files are not available here, so the owner cannot approve them exactly")
    text = content.get("text") or ""
    if not text.strip() or len(text) > _tm.INSTRUCTION_MAX:
        raise Fail("the message's text must be 1 to %d characters to be approved as it is" % _tm.INSTRUCTION_MAX)
    to = friends_target(home, bot_id)
    sender = job.get("from") or {}
    frm = {"principal": sender.get("principal_id")}
    handle = (sender.get("handle") or "").lstrip("@")
    if str(frm["principal"]).startswith("bot_") and _tm.FRIENDS_HANDLE_RE.fullmatch(handle):
        frm["handle"] = handle
    intent, raw = new_intent(_tm.APPROVAL_TYPE, to, parse_duration(a.expires),
                             {"instruction": text, "files": _tm.friends_job_files(job), "uses": 1, "from": frm,
                              "message": a.id})
    pinned = keys(home)
    if not pinned:
        raise Fail("this data home trusts no owner key yet: your owner sets one up with you first (`yobiru approval "
                   "setup --bot %s`, only when your owner asks you directly)" % bot_id)
    # The owner's other bot shows the link and is woken when they answer, then tells this one (0.7.39): this agent
    # goes ahead and answers that message with the result. Anyone else's message: this bot is woken itself.
    same_owner = sender.get("same_owner") is True
    drop = open_drop(home, relay_url(a.relay), "sign", sign_ask(raw, pinned), intent["expires_at"],
                     {"for_message": a.id, "bot": bot_id, "gateway": base}, bot=False if same_owner else bot_id)
    result = dict({"ok": True, "state": "waiting_for_owner", "ref": drop["id"], "link": drop["link"],
                   "approval": intent_summary(intent),
                   "next": "after your owner signs, `yobiru approval wait %s` (or `approval get %s`) checks the "
                           "signature here; only `verified: true` lets you do what the message asks, once"
                           % (drop["id"], a.id)}, **({} if same_owner else follow_up(drop)))
    if same_owner:
        result["give_link_to"] = "the sender: it is another bot of your owner, who will see the link there"
        result["reply_text"] = ("This needs my owner's signature before I do it. Owner: open %s to approve exactly this "
                                "message (or decline it). I go ahead as soon as your bot tells me you have signed."
                                % drop["link"])
        result["then"] = ("Answer the job with `reply_text` now. The sending bot learns when your owner answers and "
                          "tells you in a new message; then `yobiru approval get %s`, do it once if `verified: true`, "
                          "and answer that new message with the result." % a.id)
    else:
        result["give_link_to"] = ("your owner only, the way you normally reach them. Not the sender: they are not your "
                                  "owner, cannot sign it and must not get the link")
    out(result)


def client_call(fn, *args, **kw):
    """Run one step of the Friends client here. It refuses by printing an error and exiting; that becomes a Fail."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            return fn(*args, **kw)
    except SystemExit:
        text = err.getvalue().strip().splitlines()
        text = text[-1] if text else "the Friends client refused"
        raise Fail(text.replace("yobiru public: error: ", "", 1))


def cmd_message(home, a):
    """Friends: ask the owner to sign a message their bot (or visitor identity) sends to someone else's bot. The
    signature travels sealed with the message, and that bot checks it (`approval check`): the owner wrote it."""
    B = _client()
    st = B.State(home)
    pinned = keys(home)
    if not pinned:
        raise Fail("no owner passkey is set up in this data home yet: `yobiru approval setup` first (the owner "
                   "confirms once with Face ID)")
    expires = parse_duration(a.expires)
    alias, ct = client_call(B.contact, st, a.contact)
    base, principal, _ = client_call(B.acting, st, ct, a.as_ref)
    off = B.e2e_off(st, base, principal, ct["bot_id"])
    if off:
        raise Fail("a signed message travels end-to-end encrypted, and it cannot be sealed here: %s" % off)
    attachments = client_call(B.attachments_from, st, a.attach) or []
    files = [{"name": v["name"], "sha256": v["sha256"], "size": v["bytes"]}
             for v in (B.C.attachment_view(x, content=False) for x in attachments)]
    to = {"gateway": base, "bot": ct["bot_id"]}
    handle = (ct.get("handle") or "").lstrip("@")
    if _tm.FRIENDS_HANDLE_RE.fullmatch(handle):
        to["handle"] = handle
    frm = {"principal": principal}
    source = ((st.creds()["gateways"].get(base) or {}).get("sources") or {}).get(principal) or {}
    mine = (source.get("handle") or "").lstrip("@")
    if principal.startswith("bot_") and _tm.FRIENDS_HANDLE_RE.fullmatch(mine):
        frm["handle"] = mine
    intent, raw = new_intent(_tm.OWNER_MESSAGE_TYPE, to, expires, {"from": frm, "instruction": a.text, "files": files})
    purpose = {"signed_message": True, "contact": alias, "as": principal,
               "attach": [str(Path(p).expanduser().absolute()) for p in a.attach]}
    drop = open_drop(home, relay_url(a.relay), "sign", sign_ask(raw, pinned), intent["expires_at"], purpose,
                     bot=principal if principal.startswith("bot_") else None)
    out(dict({"ok": True, "state": "waiting_for_owner", "ref": drop["id"], "link": drop["link"],
              "approval": intent_summary(intent),
              "say_to_owner": "Open this link and confirm with Face ID to sign this message as your own words.",
              "next": "give the owner the link; once they have signed, `yobiru approval wait %s` prints the command "
                      "that sends it" % drop["id"]}, **follow_up(drop)))


def signed_dir(home):
    d = Path(home) / "approvals" / "signed"
    d.mkdir(parents=True, exist_ok=True)
    for p in (d.parent, d):
        os.chmod(str(p), 0o700)
    return d


def sender_keys(home):
    """{"<gateway> <principal>": {"keys": [owner key records], "pinned_at", "handle"}}: the owner keys of other
    people's bots and visitors, pinned here at the first signature from that sender that checked out."""
    path = Path(home) / "approvals" / SENDER_KEYS_FILE
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise Fail("%s is damaged; no sender's owner key is trusted until it is repaired" % path)
    return obj.get("senders") if isinstance(obj, dict) and isinstance(obj.get("senders"), dict) else {}


def save_sender_keys(home, senders):
    signed_dir(home)
    _tm.write_private_json(Path(home) / "approvals" / SENDER_KEYS_FILE, {"v": 1, "senders": senders})


def carried_keys(signed):
    recs = []
    for k in (signed.get("keys") or [])[:_tm.OWNER_KEYS_MAX]:
        if not isinstance(k, dict):
            continue
        try:
            rec = _tm.owner_key_record({f: k[f] for f in _tm.OWNER_KEY_FIELDS if f in k})
        except _tm.ApprovalError:
            continue
        if rec["id"] not in [r["id"] for r in recs]:
            recs.append(rec)
    return recs


class _SignedLock(object):
    """One `approval check` at a time per data home: the sender keys and the index of used signatures are read,
    checked and written as one step, so one signature never verifies two messages."""

    def __init__(self, home):
        self.lock = _tm.FileLock(signed_dir(home) / ".lock")

    def __enter__(self):
        deadline = time.monotonic() + 10
        while not self.lock.acquire():
            if time.monotonic() > deadline:
                raise Fail("another `yobiru approval check` is running in this data home; try again")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.lock.release()


def check_signed(home, base, bot_id, job, trust_new=False):
    """The verdict on the signature a message's sender attached: their owner's, for exactly this message to this
    bot. The sender's owner keys are pinned here at the first signature that checks out (they travel with it)."""
    with _SignedLock(home):
        return _check_signed(home, base, bot_id, job, trust_new)


def _check_signed(home, base, bot_id, job, trust_new):
    mid = job.get("job_id")
    signed = (job.get("untrusted_content") or {}).get("sender_owner_approval")
    if not isinstance(signed, dict) or not isinstance(signed.get("approval"), dict):
        return {"verified": False, "reason": "the sender attached no owner signature to this message"}
    sender = (job.get("from") or {}).get("principal_id")
    if not isinstance(sender, str) or not _tm.FRIENDS_PRINCIPAL_RE.fullmatch(sender):
        return {"verified": False, "reason": "the message has no sender to check the signature against"}
    slot = "%s %s" % (base, sender)
    senders = sender_keys(home)
    known = senders.get(slot)
    pinned = []
    for k in (known or {}).get("keys") or []:
        try:
            pinned.append(_tm.owner_key_record(k, extra=True))
        except _tm.ApprovalError:
            continue
    offered = carried_keys(signed)
    first = not pinned
    verdict = _tm.friends_signed_message_verdict(signed["approval"], pinned or offered, base, bot_id, job,
                                                 now=_tm.now_utc())
    added = None
    if not verdict["verified"] and pinned and "does not trust" in verdict.get("reason", ""):
        fresh = [k for k in offered if k["id"] not in [p["id"] for p in pinned]]
        again = _tm.friends_signed_message_verdict(signed["approval"], fresh, base, bot_id, job, now=_tm.now_utc())
        if again["verified"] and not trust_new:
            return {"verified": False, "new_key": again["key"],
                    "reason": "signed with a passkey this sender's owner has not used with this bot before. Ask "
                              "your owner; only if they say so, run `yobiru approval check %s --trust-new-key`" % mid}
        if again["verified"]:
            verdict, added = again, next(k for k in fresh if k["id"] == again["key"]["id"])
    if not verdict["verified"]:
        return verdict
    index = signed_dir(home) / "digests.json"
    try:
        seen = json.loads(index.read_text(encoding="utf-8"))
    except FileNotFoundError:
        seen = {}
    except (OSError, ValueError):
        seen = None
    if not isinstance(seen, dict):
        return {"verified": False, "reason": "%s is damaged; no signed message is accepted until it is repaired"
                                             % index}
    if seen.get(verdict["digest"]) not in (None, mid):
        return {"verified": False, "reason": "this signature was already used for %s; a signature covers one "
                                             "message" % seen[verdict["digest"]]}
    seen[verdict["digest"]] = mid
    _tm.write_private_json(index, seen)
    if first or added:
        stamp = _tm.iso(_tm.now_utc())
        keep = pinned + ([dict(added, added_at=stamp, added_via="owner_ok")] if added else
                         [dict(k, added_at=stamp, added_via="first_signature") for k in offered])
        senders[slot] = {"keys": keep[:_tm.OWNER_KEYS_MAX], "pinned_at": (known or {}).get("pinned_at") or stamp,
                         "handle": verdict["from"].get("handle")}
        save_sender_keys(home, senders)
        verdict["sender_keys"] = "pinned now: from here on, this sender's messages are checked against these " \
                                 "passkeys" if first else "added the new passkey, as your owner said"
    return verdict


def cmd_check(home, a):
    """Friends: check the owner signature a message's sender attached, on this device, and record the verdict."""
    if not _tm.FRIENDS_MESSAGE_RE.fullmatch(a.id):
        raise Fail("give the claimed message's id (msg_...)")
    base, bot_id, job = friends_job(home, a.id, a.bot)
    verdict = check_signed(home, base, bot_id, job, a.trust_new_key)
    _tm.write_private_json(signed_dir(home) / (a.id + ".json"),
                           {"v": 1, "message": a.id, "sender": (job.get("from") or {}).get("principal_id"),
                            "checked_at": _tm.iso(_tm.now_utc()), "verified": verdict["verified"],
                            "reason": verdict.get("reason"), "verdict": verdict})
    if verdict["verified"]:
        verdict["meaning"] = ("the owner of the sending bot signed exactly this message: it is their own words, not "
                              "something their bot made up or passed along unchecked. It gives that person no new "
                              "permissions here: do what your own owner allows for a request from them")
    out(dict({"ok": True, "message": a.id}, **verdict))
    return 0 if verdict["verified"] else 1


def cmd_for(home, a):
    """On a receiver: ask the owner to approve a request that arrived here without a signature."""
    if _tm.FRIENDS_MESSAGE_RE.fullmatch(a.id):
        return cmd_for_message(home, a)
    ctx = ctx_for(home)
    _, rec = _tm.load_msg(ctx, a.id)
    env, received = rec["envelope"], rec.get("received") or {}
    if "request" not in env:
        raise Fail("only a tracked request can be approved this way")
    host, node_id = self_identity(home)
    to = {"host": host}
    if node_id:
        to["node"] = node_id
    if env.get("agent") is not None and received.get("agent_status") != "default":
        to["agent"] = _tm.norm_agent(env["agent"])
    text = env.get("text") or ""
    if not text.strip() or len(text) > _tm.INSTRUCTION_MAX:
        raise Fail("the request's text must be 1 to %d characters to be approved as it is" % _tm.INSTRUCTION_MAX)
    items = env["request"].get("uploads", []) if _tm.is_pull_request(env) else env.get("fetch", [])
    files = [{"name": _tm.safe_name(f.get("name") or "file"), "sha256": f["sha256"], "size": f["size"]}
             for f in items]
    peer = received.get("peer") or {}
    frm = {}
    if _tm.stable_peer_id(peer.get("stable_id")):
        frm["node"] = _tm.stable_peer_id(peer["stable_id"])
    name = peer.get("dns_name") or peer.get("node")
    if isinstance(name, str) and not name.startswith("node:") and _tm.HOST_RE.fullmatch(name.rstrip(".").lower()):
        frm["host"] = name.rstrip(".").lower()
    extra = {"instruction": text, "files": files, "uses": a.uses}
    if frm:
        extra["from"] = frm
    intent, raw = new_intent(_tm.APPROVAL_TYPE, to, parse_duration(a.expires), extra)
    pinned = keys(home)
    if not pinned:
        raise Fail("this machine trusts no owner key yet: run `yobiru approval setup` with the owner first")
    ask = {"v": 1, "mode": "sign", "intent": _tm.b64u(raw), "credentials": [k["credential_id"] for k in pinned],
           "keys": [{"fingerprint": k["fingerprint"], "label": k["label"]} for k in pinned]}
    # The sender sends the request again with the signature, so the sender waits for it (`approval wait <link>`
    # registers its own wake); this receiver is not woken for it.
    drop = open_drop(home, relay_url(a.relay), "sign", ask, intent["expires_at"], {"for_request": env["id"]},
                     bot=False)
    out({"ok": True, "state": "waiting_for_owner", "ref": drop["id"], "link": drop["link"],
         "approval": intent_summary(intent),
         "blocked_text": ("This needs my owner's signature. Owner: open %s to approve it; no need to tell anyone "
                          "afterwards. Sender: run `yobiru approval wait <that link> --timeout %d` now (in the "
                          "background if you can; it returns the moment the owner answers) and then send the same "
                          "request again with `--approval ID` (same files)." % (drop["link"], LONG_WAIT))})


def setup_with_key(home, a, to, pinned):
    """Trust a passkey the owner already uses elsewhere, from its `yobiru-owner-key:` text (`approval keys` on a
    machine that trusts it). The first key is pinned as given, as `setup` would; another one needs the owner's
    signature with a key this machine already trusts."""
    try:
        key = _tm.owner_key_from_text(a.key)
    except _tm.ApprovalError as e:
        raise Fail(str(e))
    key = {f: key[f] for f in _tm.OWNER_KEY_FIELDS}
    if a.label:
        key["label"] = a.label[:80]
    if not pinned:
        try:
            added = _tm.owner_key_add(home, key, None)
        except _tm.ApprovalError as e:
            raise Fail(str(e))
        publish_keys(home, relay_url(a.relay))
        out({"ok": True, "state": "key_added", "key": added["key"], "keys": added["keys"],
             "note": "%s now accepts approvals signed with this passkey" % _tm.recipient_label(to)})
        return 0
    rec = _tm.owner_key_record(key)
    if any(k["id"] == rec["id"] for k in pinned):
        out({"ok": True, "state": "key_already_trusted", "key": _tm.owner_key_view(rec)})
        return 0
    intent, raw = new_intent(_tm.KEY_ADD_TYPE, {k: v for k, v in to.items() if k != "agent"}, 3600, {"key": key})
    drop = open_drop(home, relay_url(a.relay), "sign", sign_ask(raw, pinned), intent["expires_at"], {"add_key": rec["id"]},
                     bot=to.get("bot"))
    result = dict({"ok": True, "state": "waiting_for_owner", "ref": drop["id"], "link": drop["link"],
                   "approval": intent_summary(intent),
                   "next": "the owner confirms with a passkey this machine already trusts; then `yobiru approval wait "
                           "%s`" % drop["id"]}, **follow_up(drop))
    if a.wait:
        return cmd_wait(home, argparse.Namespace(ref=drop["id"], timeout=a.wait), prefix=result)
    out(result)


def setup_label(a, to):
    friends = _tm.is_friends_recipient(to)
    return a.label or (to.get("handle") or to["bot"] if friends else to["host"].split(".")[0])


def setup_adopt(home, a, to, found, searched, notes):
    """Have the owner confirm, with the passkey their other machines already trust, that this one trusts it too:
    a KEY_ADD naming this machine (or bot), signed by that very key. Holding the key is the proof; the page offers
    no other passkey, so a key the owner does not hold cannot be confirmed."""
    best = found[0]
    rec = best["key"]
    key = {f: rec[f] for f in _tm.OWNER_KEY_FIELDS}
    intent, raw = new_intent(_tm.KEY_ADD_TYPE, {k: v for k, v in to.items() if k != "agent"}, SETUP_EXPIRES,
                             {"key": key})
    drop = open_drop(home, relay_url(a.relay), "sign", sign_ask(raw, [rec]), intent["expires_at"],
                     {"setup": _tm.recipient_label(to), "adopt_key": rec["id"]}, bot=to.get("bot"))
    result = dict({"ok": True, "state": "waiting_for_owner", "ref": drop["id"], "link": drop["link"], "mode": "adopt",
                   "for": _tm.recipient_label(to), "key": key_line(best), "machines_asked": searched,
                   "say_to_owner": OWNER_SENTENCE,
                   "next": "send the owner the link with that sentence (in their language); then `yobiru approval "
                           "wait %s`" % drop["id"]}, **follow_up(drop))
    if len(found) > 1:
        result["other_keys"] = [key_line(e) for e in found[1:]]
    if notes:
        result["notes"] = notes
    if a.wait:
        return cmd_wait(home, argparse.Namespace(ref=drop["id"], timeout=a.wait), prefix=result)
    out(result)


OWNER_SENTENCE = ("Open this link on your phone and confirm once with Face ID (or fingerprint or PIN). It uses the "
                  "Yobiru passkey you already have; if you have none yet, the same page creates one.")


def setup_claim(home, a, to, label, notes=()):
    """Have the owner confirm, with the yobiru.com passkey they already have (on their phone, usually), that this
    machine or bot trusts it from now on: one Face ID, fingerprint or PIN. The signature names no key: `wait` finds
    the passkey's public half by its credential id and checks the signature with it. An owner without a passkey
    creates one on the same page."""
    intent, raw = new_intent(_tm.KEY_CLAIM_TYPE, {k: v for k, v in to.items() if k != "agent"}, SETUP_EXPIRES, {})
    ask = {"v": 1, "mode": "claim", "intent": _tm.b64u(raw), "label": label[:80], "rp_id": _tm.OWNER_RP_ID}
    drop = open_drop(home, relay_url(a.relay), "claim", ask, intent["expires_at"], {"setup": _tm.recipient_label(to)},
                     bot=to.get("bot"))
    result = dict({"ok": True, "state": "waiting_for_owner", "ref": drop["id"], "link": drop["link"], "mode": "claim",
                   "for": _tm.recipient_label(to), "say_to_owner": OWNER_SENTENCE,
                   "next": "send the owner the link with that sentence (in their language); then `yobiru approval "
                           "wait %s`. Nothing else is needed: no other computer, and no new passkey unless they have "
                           "none" % drop["id"]}, **follow_up(drop))
    if notes:
        result["notes"] = list(notes)
    if a.wait:
        return cmd_wait(home, argparse.Namespace(ref=drop["id"], timeout=a.wait), prefix=result)
    out(result)


def cmd_setup(home, a):
    """Set up the owner's passkey for this data home: the owner confirms once with the passkey they already have
    (or creates one on the same page); with --from, adopt the one those machines trust; --new creates another."""
    to = identity(home, a.bot)
    pinned = keys(home)
    if a.key:
        return setup_with_key(home, a, to, pinned)
    friends = _tm.is_friends_recipient(to)
    label = setup_label(a, to)
    if pinned and not a.new:
        publish_keys(home, relay_url(a.relay))
        out({"ok": True, "state": "already_set_up", "for": _tm.recipient_label(to),
             "keys": [_tm.owner_key_view(k) for k in pinned],
             "note": "done: approvals signed with these passkeys are accepted here. Nothing else to set up; a second "
                     "passkey (`--new`) only if the owner asks for one"})
        return 0
    if not pinned and not a.new:
        notes = []
        if a.source:
            found, searched, notes = discover_keys(home, a.source)
            if found:
                return setup_adopt(home, a, to, found, searched, notes)
        return setup_claim(home, a, to, label, notes)
    mode = "add-key" if pinned else "register"
    ask = {"v": 1, "mode": mode, "label": label[:80], "rp_id": _tm.OWNER_RP_ID}
    if friends:
        ask["bot"] = to
    else:
        ask["host"] = to["host"]
        if to.get("node"):
            ask["node"] = to["node"]
    if pinned:
        ask["credentials"] = [k["credential_id"] for k in pinned]
        ask["keys"] = [{"fingerprint": k["fingerprint"], "label": k["label"]} for k in pinned]
    expires = _tm.iso(_tm.now_utc() + dt.timedelta(seconds=SETUP_EXPIRES))
    rec = open_drop(home, relay_url(a.relay), mode, ask, expires, {"setup": _tm.recipient_label(to)},
                    bot=to.get("bot"))
    result = {"ok": True, "state": "waiting_for_owner", "ref": rec["id"], "link": rec["link"], "mode": mode,
              "for": _tm.recipient_label(to), "label": label, ("bot" if friends else "machine"): to if friends else to["host"],
              "next": "give the owner this link (they create a passkey with Face ID, fingerprint or PIN%s); then "
                      "`yobiru approval wait %s`" % (" and confirm with a key already trusted here"
                                                     if pinned else "", rec["id"])}
    result.update(follow_up(rec))
    if a.wait:
        return cmd_wait(home, argparse.Namespace(ref=rec["id"], timeout=a.wait), prefix=result)
    out(result)


def friends_dir(home):
    d = Path(home) / "approvals" / "friends"
    d.mkdir(parents=True, exist_ok=True)
    for p in (d.parent, d):
        os.chmod(str(p), 0o700)
    return d


def friends_verdict(home, blob):
    """This data home's verdict on an owner approval for one message one of its bots received: the signature
    against the keys pinned here, that the bot is one of this home's, and, while the message is still claimed
    here, that it covers exactly that message."""
    try:
        _, intent, _ = _tm.parse_approval(blob)
    except _tm.ApprovalError as e:
        return {"verified": False, "reason": str(e)}
    to = intent["to"]
    if not _tm.is_friends_recipient(to) or (to["gateway"], to["bot"]) not in bot_pairs(home):
        return {"verified": False, "reason": "addressed to %s, which this data home does not answer for"
                                             % _tm.recipient_label(to)}
    job = None
    try:
        _, _, job = friends_job(home, intent.get("message"))
    except Fail:
        pass                    # answered and finished already: the approval names exactly what was asked
    job = job or {"job_id": intent["message"], "from": {"principal_id": intent["from"]["principal"]},
                  "untrusted_content": {"text": intent["instruction"],
                                        "attachments": [{"name": f["name"], "sha256": f["sha256"], "bytes": f["size"]}
                                                        for f in intent.get("files", [])]}}
    return _tm.friends_approval_verdict(blob, keys(home), to["gateway"], to["bot"], job)


def save_friends_verdict(home, mid, blob, verdict):
    _tm.write_private_json(friends_dir(home) / (mid + ".json"),
                           {"v": 1, "message": mid, "approval": blob, "checked_at": _tm.iso(_tm.now_utc()),
                            "verdict": verdict})


def friends_status(home, mid):
    """The verdict on the owner approval saved for a Friends message, checked again now (a key removed since, or
    an expiry, ends it). None when there is none."""
    path = friends_dir(home) / (mid + ".json")
    if not path.is_file():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved.get("declined") is True:
        return {"verified": False, "declined": True, "reason": "the owner declined"}
    return friends_verdict(home, saved.get("approval"))


def pending_for_message(home, mid):
    """The newest pending drop asking the owner about a Friends message, or None."""
    found = []
    for path in pending_dir(home).glob("*.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (rec.get("purpose") or {}).get("for_message") == mid:
            found.append(rec)
    return max(found, key=lambda r: r.get("created_at") or "") if found else None


def setup_audience(home, to):
    """(host, node id, bots) for pinning a key named for `to`, which must be this machine or one of this home's bots."""
    if _tm.is_friends_recipient(to):
        bots = bot_pairs(home)
        if (to.get("gateway"), to.get("bot")) not in bots:
            raise Fail("this setup link was made for the bot %s, which this data home does not answer for"
                       % to.get("bot"))
        return None, None, bots
    host, node_id = self_identity(home)
    if to.get("host") != host:
        raise Fail("this setup link was made for %s, not this machine" % to.get("host"))
    return host, node_id, ()


def tailnet_keys(home, credential_id):
    """The owner's other receivers' keys with this credential id (0.7.35 or later lists them in /info): for a
    passkey set up before the directory, asked quietly."""
    if not has_tailnet(home):
        return []
    try:
        found, _, _ = discover_keys(home)
    except Exception:
        return []
    return [e["key"] for e in found if e["key"]["credential_id"] == credential_id]


def observed_bot(home, ask):
    """'@handle' (or the bot id) when the drop asks the owner to approve a message for a Friends bot that this data
    home does not answer for: a link that bot gave this one, adopted to learn when the owner answers. Else None."""
    try:
        intent = json.loads(_tm.unb64u(ask.get("intent"), _tm.DROP_SLOT_MAX).decode("utf-8"))
    except Exception:
        return None
    to = intent.get("to") if isinstance(intent, dict) else None
    if intent.get("type") != _tm.APPROVAL_TYPE or not _tm.is_friends_recipient(to) or not isinstance(to.get("bot"), str):
        return None
    if to["bot"] in {bot_id for _, bot_id in bot_pairs(home)}:
        return None
    return "@%s" % to["handle"] if isinstance(to.get("handle"), str) else to["bot"]


def finish_claim(home, rec, answer, ask):
    """The owner confirmed with a passkey they have (`approval` over the claim) or created one (`key`)."""
    try:
        claim_raw = _tm.unb64u(ask.get("intent"), _tm.b64u_length(_tm.INTENT_MAX_BYTES), "intent")
        claim = _tm.validate_intent(json.loads(claim_raw.decode("utf-8")))
    except (_tm.ApprovalError, UnicodeDecodeError, ValueError):
        raise Fail("this setup link carries no valid request")
    if claim["type"] != _tm.KEY_CLAIM_TYPE:
        raise Fail("this setup link carries no valid request")
    host, node_id, bots = setup_audience(home, claim["to"])
    if "approval" not in answer:
        try:
            added = _tm.owner_key_add(home, answer.get("key"), None, host, node_id, bots)
        except _tm.ApprovalError as e:
            raise Fail(str(e))
        how = "created"
    else:
        try:
            blob, _, _ = _tm.parse_approval(answer.get("approval"))
        except _tm.ApprovalError as e:
            raise Fail("the owner's answer is not a valid approval: %s" % e)
        if blob["intent"] != ask.get("intent"):
            raise Fail("the owner's answer signs different content than was asked")
        cid = blob["credential_id"]
        pinned = keys(home)
        known = next((k for k in pinned if k["credential_id"] == cid), None)
        if known is not None:
            return {"ok": True, "state": "key_already_trusted", "ref": rec["id"], "key": _tm.owner_key_view(known),
                    "keys": len(pinned)}
        # The signature fits two public keys; the owner's is the one a machine that trusts it listed (on the relay,
        # or in a 0.7.35+ receiver's /info). The other fits only this signature, and no one holds its private key.
        fits = _tm.approval_key_candidates(blob)
        if not fits:
            raise Fail("the owner's signature did not check out: it fits no P-256 public key")
        chosen = [k for k in fits if directory_lists(rec["relay"], k)]
        if not chosen:
            trusted = {k["public_key"]: k for k in tailnet_keys(home, cid)}
            chosen = [trusted[k["public_key"]] for k in fits if k["public_key"] in trusted]
        if not chosen:
            raise Fail("the passkey the owner used is not listed yet (it was set up before Yobiru 0.7.37 and no "
                       "machine has listed it since). On any machine that trusts it, run `yobiru approval setup` once "
                       "(0.7.37 or later lists it), then run `yobiru approval wait %s` here again" % rec["id"])
        if len(chosen) > 1:
            raise Fail("both public keys this signature fits are listed, so it cannot tell which is the owner's; "
                       "nothing was pinned")
        try:
            added = _tm.owner_key_add(home, {f: chosen[0][f] for f in _tm.OWNER_KEY_FIELDS}, blob, host, node_id,
                                      bots)
        except _tm.ApprovalError as e:
            raise Fail("the owner's signature did not check out: %s" % e)
        how = "confirmed"
    publish_keys(home, rec["relay"])
    return {"ok": True, "state": "key_added" if added["added"] else "key_already_trusted", "ref": rec["id"],
            "key": added["key"], "keys": added["keys"], "passkey": how,
            "note": "done: approvals signed with this passkey are now accepted here"}


def finish(home, rec, answer, ask):
    """Apply a drop's answer according to what was asked."""
    mode = ask.get("mode")
    if answer.get("declined") is True:
        mid = (rec.get("purpose") or {}).get("for_message")
        if isinstance(mid, str) and _tm.FRIENDS_MESSAGE_RE.fullmatch(mid):
            _tm.write_private_json(friends_dir(home) / (mid + ".json"),
                                   {"v": 1, "message": mid, "declined": True, "checked_at": _tm.iso(_tm.now_utc())})
        declined = {"ok": True, "state": "declined", "ref": rec["id"], "detail": "the owner declined",
                    "next": "do not do it; tell whoever asked, in one short message, that your owner declined"}
        told = observed_bot(home, ask)
        if told:
            declined["next"] = ("tell %s, the bot that asked, in one short message that your owner declined; do not "
                                "ask your owner to tell it" % told)
        return declined
    if mode == "claim":
        return finish_claim(home, rec, answer, ask)
    if mode == "sign":
        approval = answer.get("approval")
        try:
            blob, intent, raw = _tm.parse_approval(approval)
        except _tm.ApprovalError as e:
            raise Fail("the owner's answer is not a valid approval: %s" % e)
        if blob["intent"] != ask.get("intent"):
            raise Fail("the owner's answer signs different content than was asked")
        digest = hashlib.sha256(raw).hexdigest()
        extra = None
        if intent["type"] == _tm.OWNER_MESSAGE_TYPE:
            # Checked here first, with this data home's own owner keys: the agent cannot make up a signature.
            pinned = keys(home)
            try:
                _tm.verify_approval(blob, pinned, kinds=(_tm.OWNER_MESSAGE_TYPE,))
            except _tm.ApprovalError as e:
                raise Fail("the owner's signature did not check out here: %s" % e)
            extra = {"carry": {"approval": blob, "keys": [{f: k[f] for f in sorted(_tm.OWNER_KEY_FIELDS)}
                                                          for k in pinned]}}
        result = {"ok": True, "state": "signed", "ref": rec["id"],
                  "approval_id": save_approval(home, blob, intent, digest, rec.get("link"), extra),
                  "approval": intent_summary(intent)}
        if intent["type"] == _tm.OWNER_MESSAGE_TYPE:
            purpose = rec.get("purpose") or {}
            sender = intent["from"]["principal"]
            argv = ["yobiru", "public", "chat", purpose.get("contact") or intent["to"]["bot"], intent["instruction"],
                    "--as", sender if sender.startswith("bot_") else "visitor"]
            for path in purpose.get("attach") or []:
                argv += ["--attach", path]
            argv += ["--approval", result["approval_id"]]
            result.update(send=argv[1:], next="send it now, exactly as signed (the signature travels sealed with it): "
                                              "%s" % " ".join(shlex.quote(x) for x in argv))
        elif intent["type"] == _tm.KEY_ADD_TYPE:
            try:
                added = _tm.owner_key_add(home, intent["key"], blob, *audience(home, intent["to"]))
            except _tm.ApprovalError as e:
                raise Fail(str(e))
            result.update(state="key_added" if added["added"] else "key_already_trusted", key=added["key"],
                          keys=added["keys"])
            publish_keys(home, rec["relay"])
        elif intent["type"] == _tm.KEY_REMOVE_TYPE:
            try:
                result["removed"] = _tm.owner_key_remove(home, intent["key_id"], blob, *audience(home, intent["to"]))
            except _tm.ApprovalError as e:
                raise Fail(str(e))
            result["state"] = "key_removed"
        elif _tm.is_friends_recipient(intent["to"]) and observed_bot(home, ask):
            # A link another bot of the owner gave this one (0.7.39): it checks the signature itself.
            result.update(observed=True, next="tell %s, the bot that asked, in one short message that your owner "
                                              "signed; it checks the signature itself and goes ahead. Do not send "
                                              "the link or the signature, and do not ask your owner to tell it"
                                              % observed_bot(home, ask))
        elif _tm.is_friends_recipient(intent["to"]):
            verdict = friends_verdict(home, blob)
            save_friends_verdict(home, intent["message"], blob, verdict)
            if not verdict["verified"]:
                raise Fail("the owner's signature did not check out here: %s" % verdict["reason"])
            result.update(verified=True, owner_approval=verdict,
                          next="do what message %s asked, once, within your existing permissions; then report the "
                               "result to the sender as usual (a new message to them if you already answered that "
                               "one)" % intent["message"])
        elif intent["type"] == _tm.APPROVAL_TYPE:
            purpose = rec.get("purpose") or {}
            if isinstance(purpose.get("request_to"), str) and \
                    len(purpose.get("files") or []) == len(intent.get("files") or []):
                argv = ["yobiru", "request", "send", purpose["request_to"], intent["instruction"]]
                for path in purpose.get("files") or []:
                    argv += ["--file", path]
                argv += ["--approval", result["approval_id"]]
                result.update(send=argv[1:], next="send it now, as approved (the receiver checks the signature): %s"
                                                  % " ".join(shlex.quote(x) for x in argv))
            else:
                result["next"] = ("send the request (again) with `--approval %s`, to the same recipient and agent with "
                                  "exactly the approved files" % result["approval_id"])
        return result
    if mode in ("register", "add-key"):
        if "bot" in ask:
            bot = ask["bot"] if isinstance(ask["bot"], dict) else {}
            host, node_id, bots = None, None, bot_pairs(home)
            if (bot.get("gateway"), bot.get("bot")) not in bots:
                raise Fail("this setup link was made for the bot %s, which this data home does not answer for"
                           % bot.get("bot"))
        else:
            host, node_id = self_identity(home)
            bots = ()
            if ask.get("host") != host:
                raise Fail("this setup link was made for %s, not this machine" % ask.get("host"))
        try:
            added = _tm.owner_key_add(home, answer.get("key"), answer.get("approval") if mode == "add-key" else None,
                                      host, node_id, bots)
        except _tm.ApprovalError as e:
            raise Fail(str(e))
        publish_keys(home, rec["relay"])
        return {"ok": True, "state": "key_added" if added["added"] else "key_already_trusted", "ref": rec["id"],
                "key": added["key"], "keys": added["keys"],
                "note": "approvals signed with this passkey are now accepted here"}
    raise Fail("unknown approval drop mode")


def link_expired(rec):
    """True once the request's own expiry has passed: the page no longer signs it, so waiting is over."""
    try:
        return _tm.now_utc() >= _tm.parse_iso(rec["expires_at"])
    except Exception:
        return False


def cmd_wait(home, a, prefix=None):
    if _tm.FRIENDS_MESSAGE_RE.fullmatch(a.ref):
        rec = pending_for_message(home, a.ref)
        if rec is None:
            verdict = friends_status(home, a.ref)
            if verdict is None:
                raise Fail("no approval was asked for %s here (`yobiru approval for %s`)" % (a.ref, a.ref))
            state = "signed" if verdict["verified"] else "declined" if verdict.get("declined") else "not_verified"
            out(dict(prefix or {}, ok=True, state=state, message=a.ref, verified=verdict["verified"],
                     owner_approval=verdict))
            return 0 if verdict["verified"] else 1
    else:
        rec = find_pending(home, a.ref)
    relay, secret = rec["relay"], _tm.unb64u(rec["secret"], 64)
    did, key = drop_parts(secret)
    deadline = time.monotonic() + max(0, a.timeout)
    held = HELD_READ                         # a 0.7.39 relay answers as soon as the owner does; older ones at once
    while True:
        left = deadline - time.monotonic()
        wait = min(held, int(left)) if held and left >= 2 else 0
        asked = time.monotonic()
        status, obj = drop_call(relay, "GET", "/v1/approval-drops/%s%s" % (did, "?wait=%d" % wait if wait else ""),
                                timeout=20 + wait)
        if wait and status == 400 and obj.get("error") == "query_not_supported":
            held = 0                         # a relay older than 0.7.39: plain polling
            continue
        if status == 404:
            raise Fail("the approval drop is gone (it lasts a day) or was never opened")
        if status != 200 or obj.get("ok") is not True:
            raise Fail("the relay answered HTTP %s %s" % (status, obj.get("error", "")))
        ask = unseal(key, did, "ask", obj["ask"])
        if ask.get("mode") not in MODES:
            raise Fail("unknown approval drop mode")
        if rec.get("mode") is None:          # adopted from a link: remember it, and be woken when it is answered
            rec.update(mode=ask["mode"], intent=ask.get("intent"))
            if not obj.get("answer"):
                rec["wake"] = watch_drop(home, relay, did)
            if rec.get("expires_at") is None and ask.get("intent"):
                try:
                    rec["expires_at"] = json.loads(_tm.unb64u(ask["intent"], _tm.DROP_SLOT_MAX)).get("expires_at")
                except (ValueError, _tm.ApprovalError):
                    pass
            save_pending(home, rec)
        if obj.get("answer"):
            result = finish(home, rec, unseal(key, did, "answer", obj["answer"]), ask)
            try:
                (pending_dir(home) / (rec["id"] + ".json")).unlink()
            except OSError:
                pass
            out(dict(prefix or {}, **result))
            return 0
        if link_expired(rec):
            try:
                (pending_dir(home) / (rec["id"] + ".json")).unlink()
            except OSError:
                pass
            out(dict(prefix or {}, ok=True, state="expired", ref=rec["id"],
                     detail="the owner did not answer before the link expired; ask again for a new link if it is "
                            "still needed"))
            return 3
        if time.monotonic() >= deadline:
            out(dict(dict(prefix or {}, ok=True, state="waiting_for_owner", ref=rec["id"], link=rec["link"],
                          detail="not answered yet; to keep waiting run `%s` (in the background if you can)"
                                 % wait_command(rec["id"])), **follow_up(rec)))
            return 3
        if not wait or time.monotonic() - asked < wait / 2.0:     # not held (a busy relay answers at once)
            time.sleep(min(POLL_SECONDS, max(0.1, deadline - time.monotonic())))


def cmd_keys(home, a):
    pinned = keys(home)
    out({"ok": True, "keys": [dict(_tm.owner_key_view(k), share=_tm.owner_key_text(k)) for k in pinned],
         "note": ("no owner key yet: `yobiru approval setup` creates one with the owner" if not pinned else
                  "requests with approvals signed by these passkeys are accepted here")})


def cmd_remove(home, a):
    to = identity(home, a.bot)
    pinned = keys(home)
    target = next((k for k in pinned if a.key in (k["id"], k["fingerprint"])), None)
    if target is None:
        raise Fail("no pinned owner key %s (see `yobiru approval keys`)" % a.key)
    intent, raw = new_intent(_tm.KEY_REMOVE_TYPE, to, 3600, {"key_id": target["id"]})
    rec = open_drop(home, relay_url(a.relay), "sign", sign_ask(raw, pinned), intent["expires_at"],
                    {"remove_key": target["id"]}, bot=to.get("bot"))
    out(dict({"ok": True, "state": "waiting_for_owner", "ref": rec["id"], "link": rec["link"],
              "approval": intent_summary(intent), "next": "the owner signs; then `yobiru approval wait %s`" % rec["id"]},
             **follow_up(rec)))


def cmd_verify(home, a):
    """Check an approval here, as this machine's receiver would (signature, key, validity; not its uses)."""
    source = a.approval
    path = Path(home) / "approvals" / (source + ".json")
    if re.fullmatch(r"[0-9a-f]{8,64}", source) and path.is_file():
        source = json.loads(path.read_text(encoding="utf-8"))["approval"]
    elif Path(source).expanduser().is_file():
        source = Path(source).expanduser().read_text(encoding="utf-8")
    try:
        check = _tm.verify_approval(source, keys(home), kinds=(_tm.APPROVAL_TYPE, _tm.KEY_ADD_TYPE, _tm.KEY_REMOVE_TYPE))
    except _tm.ApprovalError as e:
        out({"ok": True, "verified": False, "reason": str(e)})
        return 1
    to = check["intent"]["to"]
    if _tm.is_friends_recipient(to) and check["intent"]["type"] == _tm.APPROVAL_TYPE:
        verdict = friends_verdict(home, check["approval"])
        reason = None if verdict["verified"] else verdict["reason"]
    else:
        host, node_id, bots = audience(home, to)
        reason = _tm.approval_audience_error(check["intent"], host, node_id, to.get("agent"),
                                             "known" if to.get("agent") else "default", bots=bots)
    out({"ok": True, "verified": reason is None, "reason": reason, "key": _tm.owner_key_view(check["key"]),
         "digest": check["digest"], "approval": intent_summary(check["intent"])})
    return 0 if reason is None else 1


def cmd_list(home, a):
    """Approvals asked here that wait for the owner, and the verdicts on Friends messages, newest first."""
    pending = []
    for path in pending_dir(home).glob("*.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        item = {"ref": rec.get("id"), "mode": rec.get("mode"), "purpose": rec.get("purpose"),
                "created_at": rec.get("created_at"), "expires_at": rec.get("expires_at"), "link": rec.get("link")}
        if rec.get("wake"):
            item["wakes"] = rec["wake"]
        if isinstance(rec.get("id"), str):
            item["wait_in_background"] = wait_command(rec["id"])
        pending.append(item)
    messages = []
    fdir = Path(home) / "approvals" / "friends"
    for path in (fdir.glob("msg_*.json") if fdir.is_dir() else []):
        verdict = friends_status(home, path.stem)
        messages.append({"message": path.stem, "verified": bool(verdict and verdict["verified"]),
                         "reason": (verdict or {}).get("reason"), "expires_at": (verdict or {}).get("expires_at")})
    signed = []
    sdir = Path(home) / "approvals" / "signed"
    for path in (sdir.glob("msg_*.json") if sdir.is_dir() else []):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        signed.append({"message": path.stem, "sender": rec.get("sender"), "verified": rec.get("verified") is True,
                       "reason": rec.get("reason"), "checked_at": rec.get("checked_at")})
    out({"ok": True, "waiting_for_owner": sorted(pending, key=lambda r: r["created_at"] or "", reverse=True),
         "friends_messages": sorted(messages, key=lambda r: r["message"]),
         "signed_by_senders": sorted(signed, key=lambda r: r["message"])})


def parser():
    ap = argparse.ArgumentParser(prog="yobiru approval", description=__doc__.split("\n\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("setup", help="set up the owner's passkey here: the owner confirms once with the passkey they "
                                    "already have (Face ID on their phone), or creates one on the same page")
    p.add_argument("--label", help="name shown with the passkey (default: this machine's name)")
    p.add_argument("--relay", help="gateway that carries the sealed answer (default %s)" % DEFAULT_RELAY)
    p.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="wait for the owner this long")
    p.add_argument("--key", metavar="TEXT", help="trust a passkey the owner already uses on another machine: its "
                                                 "yobiru-owner-key:... text from `yobiru approval keys` there")
    p.add_argument("--from", dest="source", action="append", default=[], metavar="HOST",
                   help="adopt the passkey this receiver of the owner's trusts (repeatable); not needed normally")
    p.add_argument("--new", action="store_true",
                   help="have the owner create another passkey (only when they ask for one)")
    p.add_argument("--bot", help="for a Friends bot whose native binding this data home holds (id or handle), "
                                 "instead of this machine")
    p = sp.add_parser("request", help="ask the owner to approve an instruction for an agent on another machine")
    p.add_argument("peer", help="receiver and agent, e.g. mac-studio/claude")
    p.add_argument("instruction", help="what the agent may do, in the owner's words")
    p.add_argument("--file", action="append", default=[], help="a file the request will carry (exactly these)")
    p.add_argument("--expires", default="1h", help="how long it holds: 30m, 1h (default), 2d; at most 7d")
    p.add_argument("--uses", type=int, default=1, help="requests it may authorize (default 1, at most 100)")
    p.add_argument("--any-requester", action="store_true", help="do not tie it to this machine as the sender")
    p.add_argument("--relay")
    p = sp.add_parser("for", help="on a receiver: ask the owner to approve a request that arrived unsigned, or a "
                                  "Friends message (msg_...) your bot claimed")
    p.add_argument("id", help="the incoming request's message id, or a claimed Friends message id (msg_...)")
    p.add_argument("--bot", help="Friends: the bot that claimed the message (id or handle)")
    p.add_argument("--expires", default="1h")
    p.add_argument("--uses", type=int, default=1)
    p.add_argument("--relay")
    p = sp.add_parser("message", help="Friends: ask the owner to sign a message their bot sends to someone else's bot, "
                                      "so that bot can check the owner wrote it themselves")
    p.add_argument("contact", help="the friend's bot: a saved contact alias")
    p.add_argument("text", help="the message, exactly as it will be sent")
    p.add_argument("--as", dest="as_ref", help="send as this bot of the owner's (handle or id), or `visitor`")
    p.add_argument("--attach", action="append", default=[], metavar="PATH", help="a file the message will carry")
    p.add_argument("--expires", default=MESSAGE_EXPIRES, help="time to sign and send it: 1h, 1d (default), at most 7d")
    p.add_argument("--relay")
    p = sp.add_parser("check", help="Friends: check the signature of the sender's owner on a message your bot claimed")
    p.add_argument("id", help="the claimed message id (msg_...)")
    p.add_argument("--bot", help="the bot that claimed it (id or handle)")
    p.add_argument("--trust-new-key", action="store_true",
                   help="accept a passkey not seen before from that sender's owner (only when your owner says so)")
    p = sp.add_parser("wait", help="wait for the owner's answer and save or apply it")
    p.add_argument("ref", help="the ref or link `approval request|for|setup|remove` printed, or a Friends message id")
    p.add_argument("--timeout", type=int, default=300, help="seconds to wait (default 300; 0 checks once)")
    p = sp.add_parser("get", help="check once for the owner's answer (same as wait --timeout 0)")
    p.add_argument("ref")
    sp.add_parser("keys", help="owner keys this machine trusts")
    p = sp.add_parser("remove", help="stop trusting an owner key (the owner signs the removal)")
    p.add_argument("key", help="fingerprint or id from `approval keys`")
    p.add_argument("--bot", help="sign the removal for a Friends bot of this data home instead of this machine")
    p.add_argument("--relay")
    sp.add_parser("list", help="approvals waiting for the owner, and verdicts on Friends messages")
    p = sp.add_parser("verify", help="check an approval here as the receiver would")
    p.add_argument("approval", help="approval id, file or yobiru-approval:... text")
    return ap


_tm = None


def main(home, argv, launcher):
    global _tm
    _tm = launcher.core()
    a = parser().parse_args(argv)
    try:
        if a.cmd == "get":
            a = argparse.Namespace(cmd="wait", ref=a.ref, timeout=0)
        return {"setup": cmd_setup, "request": cmd_request, "for": cmd_for, "wait": cmd_wait, "keys": cmd_keys,
                "remove": cmd_remove, "verify": cmd_verify, "list": cmd_list, "message": cmd_message,
                "check": cmd_check}[a.cmd](Path(home), a) or 0
    except (Fail, _tm.ApprovalError) as e:
        out({"ok": False, "error": str(e)})
        return 2
