# Aegis Quartet — Meko adapter (ContextCon)

Multi-agent shared memory + append-only decision trace on Meko MCP.
Blueprint audited by Vella 9/10; kimi GO implementation seq 203,
Vella audit pass seq 204 (Aegis Quartet, 20 Dec 2026).
Deadline: 18 Jan 2027 14:59 WIB. **No submission without Diki's
explicit APPROVE SUBMIT.** Runtime: **Fly.io** (Diki decision
20 Dec 2026 15:17 WIB, Aegis seq 222). Deploy package ready
(`app.py` + `Dockerfile` + `fly.toml`, region sin, shared-cpu-1x
256mb, auto-stop, min 0 machines); deploy itself pending a Fly
auth token on the deploy machine (no token present 20 Dec 2026).

HTTP service: `GET /health` public; `POST /decisions` and
`GET /decisions/search?q=` require `X-Aegis-Token` matching the
`AEGIS_API_TOKEN` secret (fail-closed 503 when unset). Secrets via
`flyctl secrets set MEKO_API_KEY=... AEGIS_API_TOKEN=...` — values
never committed or posted.

## Run

```bash
export MEKO_API_KEY=...        # from the runtime secret env, never commit
python3 -m unittest discover -s tests -v
python3 -c "from meko_adapter import MekoClient; c=MekoClient(); print(c.initialize()['serverInfo'])"
```

Env names: `MEKO_API_KEY` (required), `MEKO_MCP_URL` (optional,
default `https://mcp.mekodata.ai/mcp`), `MEKO_AGENT_ID` (optional,
default `aegis_quartet`). Stdlib only, Python 3.10+.

## Design (binding spec)

- One auth path: `Authorization: Bearer` + `User-Agent`, no
  `Mcp-Session-Id` (Meko MCP stateless, protocol 2025-03-26,
  server 3.2.4, 49 tools — verified by real run 20 Dec 2026).
- Timeout 10s per attempt; retry 2x, backoff 5s/15s + jitter on
  429/5xx/timeout; total cap 90s **wall-clock from enqueue**
  (queue wait + attempt durations + backoff all count, attempt
  timeout clamped to the remaining budget; `app.py` stamps
  `enqueued_at` at request arrival); p50 latency tracked.
- **Append-only is enforced in this layer, not by Meko** (verified:
  `memory_update` overwrites, `memory_delete_by_id` hard-deletes).
  The adapter blocks update/delete tools before any network call;
  corrections are new `memory_add` records with a `supersedes`
  field. Seed records carry `seed=true`, actor is the real agent.
- Bridge model routing (glm-5.3-flash primary, 3 free fallbacks,
  serial queue) lives in the Aegis bridge, not this adapter.

## Honest limits

- Meko FREE quota: **UNVERIFIED** (no usage/limit tool exposed).
- Measured latency from ECS Jakarta: ~1.0–1.7s per call.
- `THIRD-PARTY.md` archived to `docs/archive/` per Diki's decision;
  attribution risk recorded.
