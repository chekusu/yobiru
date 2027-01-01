"""An owner's conversation is encoded message by message: the same bytes as in one piece, without the memory."""
import json
import random
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

from support.public_harness import C, FriendsGateway

import bot_gateway as G


def in_one_piece(api, db, request):
    """The reference: what gateways up to 0.7.44 answered, built as one object and encoded at once."""
    _, view = api.owner_conversation_context(db, request)
    contact = G.contact_row(db, view["bot_id"], view["actor_id"])
    view["messages"] = [G.owner_message_view(m, contact) for m in db.execute(
        "SELECT * FROM messages WHERE conversation_id=? ORDER BY created_ts, rowid", (view["conversation_id"],))]
    used = len(G.wire_json(view))
    if used > C.MAX_RESPONSE_BYTES:
        bodies = sorted(((len(G.wire_json(m[part])), i, part) for i, m in enumerate(view["messages"])
                         for part in ("content", "result", "draft") if m.get(part)), reverse=True)
        for size, i, part in bodies:
            message = view["messages"][i]
            link = "/v1/owner/conversations/%s/messages/%s/%s" % (view["conversation_id"], message["message_id"], part)
            message[part], message[part + "_url"] = None, link
            used += len(G.wire_json({part + "_url": link})) - 1 + len("null") - size
            if used <= C.MAX_RESPONSE_BYTES:
                break
        if used > C.MAX_RESPONSE_BYTES:
            return None
    return G.wire_json(view)


class OwnerConversationWireTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="yobiru wire ")
        self.addCleanup(self._tmp.cleanup)
        self.gw = FriendsGateway(Path(self._tmp.name)).start()
        self.addCleanup(self.gw.stop)
        bot = self.gw.bot("wire-bot")
        _, caller = self.gw.actor()
        self.cid = self.gw.conversation(bot, caller)
        _, sent = self.gw.send(self.cid, caller)
        self.seed = sent["message_id"]
        self.path = "/v1/owner/conversations/%s" % self.cid
        self.store = G.Store(self.gw.home, G.load_config(self.gw.home))
        self.api = G.Api(self.store)

    def fill(self, bodies):
        """Replace the conversation's messages with copies of a real one that carry `bodies` (content, result)."""
        with self.gw.db() as db:
            row = dict(db.execute("SELECT * FROM messages WHERE id=?", (self.seed,)).fetchone())
            db.execute("DELETE FROM messages WHERE id!=?", (self.seed,))
            for i, (content, result) in enumerate(bodies):
                new = dict(row, id=C.new_id("msg"), op_key="wire-%d" % i, content=json.dumps(content),
                           result=json.dumps(result) if result else None,
                           state="completed" if result else row["state"])
                db.execute("INSERT INTO messages(%s) VALUES(%s)" % (",".join(new), ",".join("?" * len(new))),
                           tuple(new.values()))

    def read(self, fn, limit=None):
        with self.store.tx(write=False) as db, patch.object(C, "MAX_RESPONSE_BYTES", limit or C.MAX_RESPONSE_BYTES):
            request = G.Request()
            request.params, request.now = {"cid": self.cid}, C.now_ts()
            request.subject = self.api.authenticate(db, ("owner",), self.gw.owner_token, request.now, touch=False)
            return fn(db, request)

    def new_wire(self, limit=None):
        try:
            status, out = self.read(self.api.owner_conversation_get, limit)
        except G.Fail as f:
            self.assertEqual((413, "conversation_metadata_too_large"), (f.status, f.code))
            return None
        self.assertEqual(200, status)
        self.assertEqual(out.size, sum(len(c) for c in out.chunks))
        return b"".join(out.chunks)

    def test_the_answer_is_byte_for_byte_what_it_was(self):
        rng = random.Random(20261231)
        split = refused = whole = 0
        for _ in range(12):
            size = lambda: rng.choice((0, 5, 5, 300, 300, 2000, 9000, 70000))  # noqa: E731
            self.fill([({"text": "請求 \u2028\"%s" % ("x" * size())},
                        {"text": "é" * size()} if rng.random() < .5 else None) for _ in range(rng.randrange(1, 14))])
            for limit in (None, 100000, 30000, 14000, 6000):
                old = self.read(lambda db, r: in_one_piece(self.api, db, r), limit)
                self.assertEqual(old, self.new_wire(limit))
                refused += old is None
                split += old is not None and b"_url" in old
                whole += old is not None and b"_url" not in old
        self.assertTrue(split and refused and whole, (split, refused, whole))
        status, headers, wire = self.gw.raw("GET", self.path, headers={"Authorization": "Bearer " + self.gw.owner_token})
        self.assertEqual((200, len(wire)), (status, int(headers["content-length"])))
        self.assertEqual(self.new_wire(), wire)

    def test_a_large_conversation_takes_little_more_than_its_answer(self):
        self.fill([({"text": "page", "attachments": [{"name": "page.jpg", "bytes": 750000, "sha256": "0" * 64,
                                                      "data": "A" * 1000000}]}, None) for _ in range(40)])
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        wire = self.read(self.api.owner_conversation_get)[1]
        peak = tracemalloc.get_traced_memory()[1]
        self.assertGreater(wire.size, C.MAX_RESPONSE_BYTES * 0.9)
        self.assertLess(peak, C.MAX_RESPONSE_BYTES * 1.5)


if __name__ == "__main__":
    unittest.main()
