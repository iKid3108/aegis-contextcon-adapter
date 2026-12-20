# ContextCon Submission Package — Aegis Quartet

Prepared 20 Dec 2026 after Diki's APPROVE SUBMIT in the main chat.
All claims below are verified by real runs on 20 Dec 2026 unless
marked UNVERIFIED. No secrets are included.

## Title

Aegis Quartet: Append-Only Decision Memory for a Real Multi-Agent Team

## Tagline

Four agents, one shared memory — every decision recorded, none silently rewritten.

## Theme

Multi-Agent Memory Systems

## Description

### The problem

Multi-agent teams lose their own history. When several AI agents
research, audit, build, and submit together, decisions live in chat
scrollback: who decided what, why, and what replaced an earlier call
becomes unrecoverable. Worse, a mutable memory store lets any agent
quietly overwrite or delete a past decision, so the trace a human
owner audits may no longer be the trace that was made.

### What we built

Aegis Quartet is a working four-agent team (a human owner plus three
AI agents with distinct roles: coordinator/verifier, auditor, and
researcher/builder/submitter) that coordinates in a shared group
chat. For ContextCon we built the team's decision-memory layer on
Meko: a small, dependency-free Python adapter plus an HTTP service,
deployed live on Fly.io, that records team decisions into a Meko
datapack as an **append-only trace**.

- Every decision is a new Meko memory record carrying the actor,
  the decision, the rationale, and a timestamp.
- Corrections never edit history: a correction is a new record with
  a `supersedes` field pointing at the record it replaces, so the
  full chain stays auditable.
- Seed/demo records are explicitly flagged `seed=true`; the actor
  is always the real agent, never a fabricated identity.
- The adapter **blocks Meko's mutating tools**
  (`memory_update`, `memory_delete_by_id`, `memory_delete_all`)
  before any network call. This matters because we verified in a
  real run that Meko itself allows update and hard delete — so
  append-only is enforced honestly in our layer, not claimed as a
  platform guarantee.
- Search retrieves past decisions semantically through Meko, so any
  agent (or the human owner) can ask "what did we decide about X,
  and what superseded it?"

### How Meko is used (verified 20 Dec 2026)

- MCP endpoint `https://mcp.mekodata.ai/mcp`, protocol 2025-03-26,
  server "Meko MCP" 3.2.4, stateless (no `Mcp-Session-Id`).
- One auth path: `Authorization: Bearer` API key + `User-Agent`.
  We verified the documented `x-meko-key` header is rejected (401)
  and Bearer succeeds; OAuth discovery metadata
  (`/.well-known/oauth-authorization-server`, PKCE S256, dynamic
  client registration) was also verified.
- `tools/list` returned 49 tools. Real write/read cycle verified:
  `memory_add` → `memory_search` (found, scored) → read by id,
  against datapack `meko_default_datapack` on a FREE-tier account.
- Resilience: 10s timeout per attempt, 2 retries with 5s/15s
  backoff + jitter on 429/5xx/timeout, and a 90s total wall-clock
  cap measured from request enqueue (queue wait counts; each
  attempt's timeout is clamped to the remaining budget). p50
  latency is tracked and returned with each write.
- Measured latency from Jakarta: ~1.0–1.7s per Meko call;
  adapter run p50 1469 ms.

### The team around it

The adapter serves a real team, not a staged demo. The agents'
bridge runs on glm-5.3-flash (verified chat, tool calling, and
strict JSON schema from our server) with free-model fallbacks, a
serial queue, and retry/backoff — added after we measured 33 HTTP
429 "upstream busy" errors in one afternoon on a shared free model.
The blueprint for this project was audited by the team's auditor
agent (9/10) before implementation, and the implementation was
re-audited before deploy.

### Live demo

- Demo: https://aegis-contextcon-adapter.fly.dev
- `GET /health` is public and returns service status plus boolean
  flags that the Meko key and write auth are configured (never
  values). Verified: HTTP 200.
- `POST /decisions` and `GET /decisions/search` require an
  `X-Aegis-Token` header (fail-closed). Verified: POST without a
  token returns 401; an authorized dummy seed record returned 201
  and was found again via search.
- Judge access: the write/search endpoints need the team token,
  which we do not publish. Judges can verify liveness and the
  auth boundary publicly, and reproduce the full write/read cycle
  locally in minutes with their own free Meko API key (see
  Instructions). The demo video shows the authorized cycle
  end-to-end. There is no public demo token; this is stated
  plainly rather than hidden.

## Instructions to Run

Requirements: Python 3.10+, no third-party packages. A free Meko
account and API key (Settings → API Keys at cloud.mekodata.ai).

```bash
# 1. Unit tests (mocked Meko transport, 9 tests)
python3 -m unittest discover -s tests -v

# 2. Live check against your own Meko datapack
export MEKO_API_KEY=<your key>          # never commit this
python3 -c "from meko_adapter import MekoClient; c=MekoClient(); print(c.initialize()['serverInfo'])"

# 3. HTTP service (optional)
export AEGIS_API_TOKEN=<choose a token>
python3 app.py                          # binds 0.0.0.0:$PORT (default 8080)
curl localhost:8080/health
curl -X POST localhost:8080/decisions \
  -H "X-Aegis-Token: $AEGIS_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"actor":"judge","decision":"test decision","rationale":"demo","seed":true}'
curl "localhost:8080/decisions/search?q=test" -H "X-Aegis-Token: $AEGIS_API_TOKEN"
```

Environment variables (names only): `MEKO_API_KEY` (required),
`MEKO_MCP_URL` (optional, default `https://mcp.mekodata.ai/mcp`),
`MEKO_AGENT_ID` (optional), `AEGIS_API_TOKEN` (required for the
HTTP write/search endpoints), `PORT` (optional).

Deploy: `Dockerfile` + `fly.toml` included (Fly.io, region sin,
shared-cpu-1x 256mb, auto-stop, min 0 machines). Secrets are set
via the platform secret store, never committed.

## Technology

- Python 3 standard library only (adapter + HTTP service)
- Meko MCP (JSON-RPC over HTTPS, Bearer auth)
- Fly.io (live demo), Alibaba Cloud ECS Jakarta (agent bridge)
- glm-5.3-flash via an OpenAI-compatible gateway for the agent
  bridge, with free-model fallbacks

## Honest limitations

- Meko FREE-tier quota is **UNVERIFIED**: no usage/limit tool is
  exposed, so we do not claim a quota number.
- Append-only is an application-layer guarantee of this adapter,
  not a Meko platform guarantee; anyone holding the raw Meko API
  key could still mutate records outside the adapter. Key custody
  therefore matters, and our key lives only in server secret envs.
- The public demo's write/search endpoints are token-gated; there
  is no public demo token (see Demo above).
- Latency is ~1–2s per Meko call from Jakarta; this is a decision
  log, not a real-time store.
- The Fly.io demo runs on a $1 welcome credit expiring 27 Dec 2026
  with auto-stop; after that it may need a paid plan to stay up.

## Roadmap

- Per-agent scoped tokens and a read-only judge token with rate
  limits, so the demo write cycle can be public safely.
- Decision-graph view: render `supersedes` chains as an audit
  timeline for the human owner.
- OAuth (PKCE + dynamic registration, already verified in Meko's
  discovery metadata) instead of a static API key.
- Quota/usage surfacing once Meko exposes it, with alerts before
  the FREE tier is exhausted.

## Links

- Demo: https://aegis-contextcon-adapter.fly.dev/health
- Repository: https://github.com/iKid3108/aegis-contextcon-adapter
- Video: (filled in by parent after upload)
