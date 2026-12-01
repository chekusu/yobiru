"""Private peer HTTP transport through a process-local CONNECT proxy."""
import base64
import http.client
import io
import os
import tempfile
import threading
import traceback
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.numeric_http import ThreadingHTTPServer
from test_discovery import Y
from test_friends_proxy import ConnectProxy


core = Y.core()
SELECTOR = "YOBIRU_TAILNET_PROXY_ENV"
PROXY_ENV = "TEST_TAILNET_PROXY"
NODE = "bravo.example.ts.net"
MESSAGE = {"id": "notice123"}


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.answer(200)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.answer(202)

    def answer(self, status):
        self.server.seen.append((self.command, self.path, self.headers))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b'{"ok":true,"id":"notice123"}')


class TailnetProxyTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def origin(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        server.seen = []
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def proxy(self, server, mode="strict_authority", reason="refused"):
        proxy = ConnectProxy(server.server_port, mode=mode, reason=reason)
        self.addCleanup(proxy.close)
        return proxy

    def test_unset_selector_keeps_existing_direct_route(self):
        server = self.origin()
        os.environ.update(HTTPS_PROXY="http://ambient.invalid:91", HTTP_PROXY="http://ambient.invalid:92")
        status, body = core.http_json("127.0.0.1", server.server_port, "GET", "/info", host=NODE)
        self.assertEqual((200, {"ok": True, "id": MESSAGE["id"]}), (status, body))
        self.assertEqual("GET", server.seen[0][0])

    def test_proxy_settings_reject_invalid_values_without_echoing_them(self):
        server = self.origin()
        cases = (
            ("", ""), ("invalid-name", ""), (PROXY_ENV, ""),
            (PROXY_ENV, "https://proxy.example"), (PROXY_ENV, "http://proxy.example:0"),
            (PROXY_ENV, "http://proxy.example:"), (PROXY_ENV, "http://proxy.example?"),
            (PROXY_ENV, "http://proxy.example.."), (PROXY_ENV, "http://[::1]other"),
            (PROXY_ENV, "http://a:%0Asecret@proxy.example"),
            (PROXY_ENV, "http://a:%ZZsecret@proxy.example"),
        )
        for selector, url in cases:
            with self.subTest(selector=selector, url=url), mock.patch.dict(
                    os.environ, {SELECTOR: selector, PROXY_ENV: url}):
                with self.assertRaisesRegex(core.TransportError, SELECTOR) as err:
                    core.http_json("127.0.0.1", server.server_port, "GET", "/info")
                trace = "".join(traceback.format_exception(type(err.exception), err.exception, err.exception.__traceback__))
                self.assertNotIn("secret", str(err.exception))
                self.assertNotIn("http://proxy.example", trace)
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: "http://proxy.example"})
        self.assertEqual(("proxy.example", 80, {}), core.tailnet_proxy())
        self.assertEqual([], server.seen)

    def test_launcher_probe_and_notice_tunnel_to_validated_ip(self):
        server = self.origin()
        proxy = self.proxy(server)
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: proxy.url.replace("://", "://test%40user:demo%3Avalue@")})
        self.assertEqual(200, Y.http_request("127.0.0.1", server.server_port, "GET", "/info", host=NODE)[0])
        self.assertEqual(("notified", "HTTP 202", 202), Y.post_notice("127.0.0.1", server.server_port, NODE, MESSAGE))
        self.assertEqual(2, len(proxy.seen))
        authority = "127.0.0.1:%d" % server.server_port
        expected_auth = "Basic " + base64.b64encode(b"test@user:demo:value").decode("ascii")
        for line, headers in proxy.seen:
            self.assertEqual(["CONNECT", authority], line.decode("ascii").split()[:2])
            self.assertEqual(authority, headers["Host"])
            self.assertEqual(expected_auth, headers["Proxy-Authorization"])
        self.assertEqual([("GET", "/info"), ("POST", "/msg")], [(m, p) for m, p, _ in server.seen])
        for _, _, headers in server.seen:
            self.assertIsNone(headers["Proxy-Authorization"])
            self.assertEqual("%s:%d" % (NODE, server.server_port), headers["Host"])

    def test_proxy_refusal_redacts_status_text_and_never_falls_back(self):
        server = self.origin()
        proxy = self.proxy(server, mode="refuse", reason="echoed-credential")
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: proxy.url.replace("://", "://test:demo-value@")})
        debug_output = io.StringIO()
        with mock.patch.object(http.client.HTTPConnection, "debuglevel", 1), redirect_stdout(debug_output):
            with self.assertRaisesRegex(core.TransportError, "tailnet proxy connection failed") as err:
                core.http_json("127.0.0.1", server.server_port, "GET", "/info")
        trace = "".join(traceback.format_exception(type(err.exception), err.exception, err.exception.__traceback__))
        self.assertNotIn("echoed-credential", trace)
        self.assertEqual("", debug_output.getvalue())
        self.assertEqual(1, len(proxy.seen))
        self.assertEqual([], server.seen)

    def test_connect_with_trickled_headers_times_out(self):
        server = self.origin()
        proxy = self.proxy(server, mode="stall_connect")
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: proxy.url})
        with self.assertRaisesRegex(core.TransportError, "tailnet proxy connection timed out"):
            core.http_json("127.0.0.1", server.server_port, "GET", "/info", timeout=0.4)
        self.assertEqual([], server.seen)

    def test_stand_in_without_full_magicdns_name_is_refused(self):
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: "http://proxy.example"})
        with self.assertRaisesRegex(OSError, "full MagicDNS name"):
            core.peer_connection("198.18.128.1", 7766, timeout=1, host="bravo")

    def test_proxy_requires_an_ip_literal(self):
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: "http://127.0.0.1"})
        with self.assertRaisesRegex(OSError, "IP address literal"):
            core.peer_connection(NODE, 7766, timeout=1)
        with self.assertRaisesRegex(core.TransportError, "IP address literal"):
            core.http_json(NODE, 7766, "GET", "/info")

    def test_upload_reports_invalid_proxy_as_a_transport_diagnostic(self):
        os.environ[SELECTOR] = PROXY_ENV
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "verify_pull_destination"):
            ctx = SimpleNamespace(home=Path(tmp))
            env = {"id": "request123"}
            source = ctx.home / "requests" / "sending" / env["id"] / "file123"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"attachment")
            item = {"token": source.name, "size": source.stat().st_size, "sha256": core.sha256_file(source)}
            with self.assertRaisesRegex(core.TransportError, "request attachment upload to " + NODE) as raised:
                core.upload_request_file(ctx, env, item, "127.0.0.1", 7766, NODE)
            self.assertIn(SELECTOR, str(raised.exception))

    @unittest.skipUnless(hasattr(http.client.HTTPConnection, "_wrap_ipv6"), "stdlib lacks bracketed CONNECT")
    def test_ipv6_connect_authority_is_bracketed(self):
        server = self.origin()
        proxy = self.proxy(server)
        os.environ.update({SELECTOR: PROXY_ENV, PROXY_ENV: proxy.url})
        status, _ = core.http_json("2001:db8::1", server.server_port, "GET", "/info")
        self.assertEqual(200, status)
        line, headers = proxy.seen[0]
        authority = "[2001:db8::1]:%d" % server.server_port
        self.assertEqual(["CONNECT", authority], line.decode("ascii").split()[:2])
        self.assertEqual(authority, headers["Host"])
