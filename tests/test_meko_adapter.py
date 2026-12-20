import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meko_adapter import AppendOnlyViolation, MekoClient, MekoError  # noqa: E402


class FakeTransport:
    """Mock Meko MCP: records calls, can fail first N times."""

    def __init__(self, failures=()):
        self.calls = []
        self.failures = list(failures)

    def __call__(self, url, body, headers, timeout):
        payload = json.loads(body)
        self.calls.append((payload, headers, timeout))
        if self.failures:
            status = self.failures.pop(0)
            return status, "busy"
        method = payload["method"]
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26",
                      "serverInfo": {"name": "Meko MCP", "version": "3.2.4"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "memory_add"}, {"name": "memory_search"}]}
        else:
            name = payload["params"]["name"]
            args = payload["params"]["arguments"]
            if name == "conversation_create":
                data = {"conversation_id": "conv-1"}
            elif name == "memory_add":
                data = {"id": "mem-1", "stored": True}
            elif name == "memory_search":
                data = {"results": [{"id": "mem-1", "score": 0.9}]}
            else:
                data = {"ok": True}
            result = {"content": [{"type": "text", "text": json.dumps(data)}]}
        return 200, json.dumps({"jsonrpc": "2.0", "id": payload["id"],
                                "result": result})


def make_client(transport, **kw):
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("jitter", lambda: 0)
    return MekoClient(api_key="test-key", transport=transport, **kw)


class AdapterTests(unittest.TestCase):
    def test_auth_single_path_no_session_id(self):
        t = FakeTransport()
        make_client(t).initialize()
        _, headers, timeout = t.calls[0]
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertIn("User-Agent", headers)
        self.assertNotIn("Mcp-Session-Id", headers)
        self.assertEqual(timeout, 10.0)

    def test_blocked_tools_never_hit_network(self):
        t = FakeTransport()
        client = make_client(t)
        for tool in ("memory_update", "memory_delete_by_id", "memory_delete_all"):
            with self.assertRaises(AppendOnlyViolation):
                client.call_tool(tool, {})
        self.assertEqual(t.calls, [])

    def test_retry_on_429_then_success(self):
        t = FakeTransport(failures=[429, 503])
        client = make_client(t)
        self.assertEqual(client.initialize()["protocolVersion"], "2025-03-26")
        self.assertEqual(len(t.calls), 3)

    def test_no_retry_on_401(self):
        t = FakeTransport(failures=[401])
        with self.assertRaises(MekoError):
            make_client(t).initialize()
        self.assertEqual(len(t.calls), 1)

    def test_append_and_correct_with_supersedes(self):
        t = FakeTransport()
        client = make_client(t)
        first = client.append_decision("kimi", "GO adapter", seed=True)
        fixed = client.correct_decision(first["record_id"], "muse", "GO adapter v2")
        self.assertEqual(fixed["supersedes"], first["record_id"])
        add_texts = [
            c[0]["params"]["arguments"]["text"]
            for c in t.calls
            if c[0]["method"] == "tools/call"
            and c[0]["params"]["name"] == "memory_add"
        ]
        self.assertEqual(len(add_texts), 2)
        self.assertIn("seed=true", add_texts[0])
        self.assertIn(first["record_id"], add_texts[1])
        called = {c[0]["params"]["name"] for c in t.calls
                  if c[0]["method"] == "tools/call"}
        self.assertTrue(called.isdisjoint(
            {"memory_update", "memory_delete_by_id", "memory_delete_all"}))

    def test_search_and_p50(self):
        client = make_client(FakeTransport())
        out = client.search_decisions("aegis.decision GO")
        self.assertEqual(out["results"][0]["id"], "mem-1")
        self.assertIsNotNone(client.p50_ms())

    def test_cap_90s_wall_clock_includes_queue_wait(self):
        # Fake clock: request queued 70s before _rpc starts; each
        # attempt burns its full timeout, backoff sleep advances time.
        now = [1000.0]
        timeouts = []

        def transport(url, body, headers, timeout):
            timeouts.append(timeout)
            now[0] += timeout
            return 429, "busy"

        client = make_client(
            transport,
            clock=lambda: now[0],
            sleep=lambda s: now.__setitem__(0, now[0] + s),
        )
        with self.assertRaises(MekoError):
            client.initialize(enqueued_at=now[0] - 70.0)
        # attempt1: min(10, 20)=10 -> t+80; backoff 5 -> t+85;
        # attempt2 clamped to remaining 5 -> t+90; backoff 15 refused.
        self.assertEqual(timeouts, [10.0, 5.0])
        self.assertEqual(now[0], 1020.0)  # enqueued 930 + cap 90

    def test_cap_90s_expired_in_queue_never_hits_network(self):
        t = FakeTransport()
        client = make_client(t, clock=lambda: 1000.0)
        with self.assertRaises(MekoError):
            client.initialize(enqueued_at=1000.0 - 91.0)
        self.assertEqual(t.calls, [])

    def test_missing_key_rejected(self):
        old = os.environ.pop("MEKO_API_KEY", None)
        try:
            with self.assertRaises(MekoError):
                MekoClient(api_key="", transport=FakeTransport())
        finally:
            if old:
                os.environ["MEKO_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
