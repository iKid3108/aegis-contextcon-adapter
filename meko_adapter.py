"""Aegis Quartet -> Meko MCP adapter (ContextCon).

Spec (kimi GO seq 203, Vella audit seq 204):
- One auth path: Authorization: Bearer <MEKO_API_KEY from env> + User-Agent.
  No Mcp-Session-Id (Meko MCP is stateless, verified 20 Dec 2026).
- Timeout 10s per attempt, retry 2x with 5s/15s backoff + jitter on
  429/5xx/timeout, total cap 90s wall-clock measured from enqueue
  time (queue wait + attempt durations + backoff all count; each
  attempt's timeout is clamped to the remaining budget). Latency
  metrics tracked for p50.
- Append-only decision trace enforced HERE, not by Meko (verified:
  memory_update overwrites, memory_delete_by_id hard-deletes).
  This adapter never calls memory_update / memory_delete_by_id /
  memory_delete_all; corrections are new memory_add entries carrying
  a `supersedes` field pointing at the earlier record id.
- Portable: stdlib only, config from env. Runtime: Fly.io
  (Diki decision 20 Dec 2026, Aegis seq 222).

Env (names only): MEKO_API_KEY (required), MEKO_MCP_URL (optional,
default https://mcp.mekodata.ai/mcp), MEKO_AGENT_ID (optional,
default aegis_quartet).
"""
from __future__ import annotations

import json
import os
import random
import statistics
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

DEFAULT_URL = "https://mcp.mekodata.ai/mcp"
USER_AGENT = "aegis-contextcon-adapter/0.1"
BLOCKED_TOOLS = frozenset(
    {"memory_update", "memory_delete_by_id", "memory_delete_all"}
)
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class AppendOnlyViolation(RuntimeError):
    """Raised before any network call when a mutating tool is requested."""


class MekoError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _default_transport(url, body, headers, timeout):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


class MekoClient:
    def __init__(
        self,
        api_key=None,
        url=None,
        agent_id=None,
        transport=None,
        sleep=time.sleep,
        jitter=lambda: random.uniform(0, 1),
        clock=time.monotonic,
        attempt_timeout=10.0,
        backoff=(5.0, 15.0),
        total_cap=90.0,
    ):
        self.api_key = api_key or os.environ.get("MEKO_API_KEY", "")
        if not self.api_key:
            raise MekoError("MEKO_API_KEY env is required (value never logged)")
        self.url = url or os.environ.get("MEKO_MCP_URL", DEFAULT_URL)
        self.agent_id = agent_id or os.environ.get("MEKO_AGENT_ID", "aegis_quartet")
        self.transport = transport or _default_transport
        self.sleep = sleep
        self.jitter = jitter
        self.clock = clock
        self.attempt_timeout = attempt_timeout
        self.backoff = backoff
        self.total_cap = total_cap
        self._rpc_id = 0
        self.latencies_ms = []
        self._conversation_id = None

    # -- low level -----------------------------------------------------
    def _headers(self):
        # Single auth path. Deliberately no Mcp-Session-Id.
        return {
            "Authorization": "Bearer " + self.api_key,
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

    def _rpc(self, method, params=None, enqueued_at=None):
        self._rpc_id += 1
        body = json.dumps(
            {"jsonrpc": "2.0", "id": self._rpc_id, "method": method,
             "params": params or {}}
        ).encode()
        # 90s cap is wall-clock from enqueue: queue wait before this
        # call, attempt durations and backoff sleeps all count.
        started = self.clock() if enqueued_at is None else enqueued_at
        deadline = started + self.total_cap
        last_error = None
        for attempt in range(len(self.backoff) + 1):
            if attempt:
                delay = self.backoff[attempt - 1] + self.jitter()
                if self.clock() + delay >= deadline:
                    break
                self.sleep(delay)
            remaining = deadline - self.clock()
            if remaining <= 0:
                break
            t0 = self.clock()
            try:
                status, raw = self.transport(
                    self.url, body, self._headers(),
                    min(self.attempt_timeout, remaining),
                )
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                last_error = MekoError(f"transport error: {exc.__class__.__name__}")
                continue
            self.latencies_ms.append((self.clock() - t0) * 1000)
            if status in RETRYABLE_STATUS:
                last_error = MekoError(f"HTTP {status}", status=status)
                continue
            if status != 200:
                raise MekoError(f"HTTP {status}: {raw[:200]}", status=status)
            payload = self._parse(raw)
            if "error" in payload:
                raise MekoError(f"JSON-RPC error: {payload['error']}")
            return payload.get("result", {})
        raise last_error or MekoError("retry budget exhausted (90s cap)")

    @staticmethod
    def _parse(raw):
        text = raw.strip()
        for line in text.splitlines():
            if line.startswith("data:"):
                text = line[5:].strip()
        return json.loads(text)

    def p50_ms(self):
        return statistics.median(self.latencies_ms) if self.latencies_ms else None

    # -- MCP surface ---------------------------------------------------
    def initialize(self, enqueued_at=None):
        return self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "aegis-contextcon-adapter", "version": "0.1"},
            },
            enqueued_at=enqueued_at,
        )

    def list_tools(self, enqueued_at=None):
        return self._rpc("tools/list", enqueued_at=enqueued_at).get("tools", [])

    def call_tool(self, name, arguments=None, enqueued_at=None):
        if name in BLOCKED_TOOLS:
            raise AppendOnlyViolation(
                f"{name} is blocked: decision trace is append-only; "
                "write a correction with supersedes instead"
            )
        result = self._rpc(
            "tools/call", {"name": name, "arguments": arguments or {}},
            enqueued_at=enqueued_at,
        )
        return self._tool_payload(result)

    @staticmethod
    def _tool_payload(result):
        if isinstance(result, dict) and result.get("structuredContent") is not None:
            return result["structuredContent"]
        texts = [
            item.get("text", "")
            for item in (result.get("content") or [])
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        joined = "\n".join(texts).strip()
        if not joined:
            return result
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            return {"text": joined}

    def conversation_id(self, title="Aegis Quartet decision trace",
                        enqueued_at=None):
        if not self._conversation_id:
            created = self.call_tool(
                "conversation_create",
                {"agent_id": self.agent_id, "title": title},
                enqueued_at=enqueued_at,
            )
            cid = (
                created.get("conversation_id")
                or created.get("id")
                or (created.get("conversation") or {}).get("id")
            )
            if not cid:
                raise MekoError(f"conversation_create returned no id: {created}")
            self._conversation_id = cid
        return self._conversation_id

    # -- append-only decision trace ------------------------------------
    def append_decision(self, actor, decision, rationale="", supersedes=None,
                        seed=False, enqueued_at=None):
        record = {
            "kind": "aegis.decision",
            "record_id": str(uuid.uuid4()),
            "ts": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "decision": decision,
            "rationale": rationale,
            "supersedes": supersedes,
            "seed": bool(seed),
        }
        text = (
            f"[aegis.decision] actor={actor} seed={str(bool(seed)).lower()} "
            f"supersedes={supersedes or '-'} :: {decision}\n"
            + json.dumps(record, ensure_ascii=False)
        )
        stored = self.call_tool(
            "memory_add",
            {
                "text": text,
                "conversation_id": self.conversation_id(enqueued_at=enqueued_at),
                "agent_id": self.agent_id,
            },
            enqueued_at=enqueued_at,
        )
        record["meko"] = stored
        return record

    def correct_decision(self, superseded_record_id, actor, decision,
                         rationale="", seed=False, enqueued_at=None):
        """A correction is a NEW record; the old one is never edited."""
        return self.append_decision(
            actor, decision, rationale, supersedes=superseded_record_id,
            seed=seed, enqueued_at=enqueued_at,
        )

    def search_decisions(self, query, enqueued_at=None):
        return self.call_tool(
            "memory_search",
            {
                "query": query,
                "conversation_id": self.conversation_id(enqueued_at=enqueued_at),
                "agent_id": self.agent_id,
            },
            enqueued_at=enqueued_at,
        )
