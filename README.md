# HubSpot Integration for VectorShift

OAuth 2.0 + CRM item fetch for HubSpot, built to slot into the same shape as the existing Notion and Airtable integrations in this scaffold. Implements the assessment spec and adds the production concerns a real integrations layer needs: encrypted token storage, automatic refresh, rate-limit handling, an MCP tool surface, and a per-connection health endpoint.

## Highlights

- Encrypted token vault — Fernet (AES) at rest in Redis. No plaintext OAuth tokens.
- HMAC-signed state tokens — stateless CSRF verification with a single-use Redis replay guard.
- Auto refresh with distributed lock — concurrent callers issue one refresh, not N.
- Rate-limit aware HTTP client — `Retry-After` honored, exponential backoff with jitter on 5xx.
- `postMessage` popup handoff — eliminates the polling race in the reference Airtable/Notion flow.
- MCP tool surface — exposes HubSpot as five callable tools for workflow nodes / agents.
- `/health` endpoint — token expiry, scopes, `hub_id`, sample item counts.
- `verify.py` — 21 end-to-end checks reviewers can run with one command.

## Quick start

### 1. Redis

```bash
# Any of these works:
redis-server                       # native
docker run -p 6379:6379 redis      # Docker
# Memurai works on Windows too
```

### 2. Backend

```bash
cd integrations_technical_assessment/backend

cp .env.example .env
# Then fill in:
#   HUBSPOT_CLIENT_ID, HUBSPOT_CLIENT_SECRET   (developers.hubspot.com)
#   TOKEN_ENCRYPTION_KEY                       (python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
#   STATE_SIGNING_SECRET                       (python -c "import secrets; print(secrets.token_urlsafe(48))")

pip install -r requirements.txt
uvicorn main:app --reload
```

### 3. Frontend

```bash
cd integrations_technical_assessment/frontend
npm install
npm run start
```

Open `http://localhost:3000` → choose **HubSpot** → **Connect to HubSpot** → authorize → **Load Data**. Contacts, companies, and deals appear in the textarea and are also printed to the backend console (per spec).

### 4. HubSpot app setup

At `https://developers.hubspot.com`:

1. Create a developer account, then a test account inside it.
2. Create a Public App.
3. **Auth tab → Redirect URL:** `http://localhost:8000/integrations/hubspot/oauth2callback`
4. **Scopes** (must match `HUBSPOT_SCOPES` in `.env` exactly):
   - `oauth`
   - `crm.objects.contacts.read`
   - `crm.objects.companies.read`
   - `crm.objects.deals.read`
5. Copy Client ID and Secret into `.env`.
6. Install the app onto your test account.

### 5. Verify

```bash
cd integrations_technical_assessment/backend
python verify.py
```

Expect 21/21 green.

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    React Frontend (3000)                     │
│   integration-form  ─►  HubspotIntegration                   │
│                          │   open popup                      │
│                          │   listen postMessage              │
│                          ▼                                   │
│                   data-form.js  ─►  POST /load               │
└────────────────────────────┬─────────────────────────────────┘
                             │
                             ▼
┌──────────────────────────────────────────────────────────────┐
│                   FastAPI Backend (8000)                     │
│  /authorize → /oauth2callback → /credentials → /load         │
│                                  │                           │
│  /health   /mcp/tools   /mcp/call ─── exposes HubSpot as     │
│                                       agent-callable tools   │
└──┬──────────────┬─────────────┬──────────────────────────────┘
   │              │             │
   ▼              ▼             ▼
┌────────┐  ┌──────────────┐  ┌─────────────────┐
│ Redis  │  │ TokenVault   │  │  HubSpot API    │
│ state  │  │ Fernet enc.  │  │  /crm/v3/...    │
│ replay │  │ refresh w/   │  │  /oauth/v1/...  │
│ lock   │  │ redis lock   │  │                 │
│ creds* │  └──────────────┘  └─────────────────┘
└────────┘
*creds stored encrypted via TokenVault — Redis only ever sees ciphertext.
```

## OAuth flow

1. Frontend `POST /authorize` → backend mints an HMAC-signed state token, sets a Redis replay-guard key, returns the HubSpot authorize URL.
2. Frontend opens it in a popup; user grants scopes.
3. HubSpot redirects to `/oauth2callback?code=...&state=...`.
4. Backend verifies the HMAC and atomically deletes the replay-guard key — if `DEL` returns 0 the state was already redeemed and we reject.
5. Backend exchanges the code for tokens, introspects the access token to capture `hub_id` + scopes, encrypts the credentials with Fernet, and writes them to Redis (24 h TTL).
6. Callback HTML calls `window.opener.postMessage({source: "vectorshift-oauth", provider: "hubspot", status: "ok"}, FRONTEND_ORIGIN)` and closes.
7. Frontend's `message` listener fires → `POST /credentials` → returns the public view of the credentials (no refresh token).

### Token refresh

Every read of credentials checks `expires_at_epoch`. If less than 5 minutes remain:

1. Acquire a Redis SETNX lock keyed by `(org_id, user_id)`.
2. Re-read credentials inside the lock — another worker may have just refreshed.
3. If still stale, POST to HubSpot's token endpoint with `grant_type=refresh_token`.
4. Re-encrypt and store. Release the lock with an atomic Lua-script unlock so only the holder can release.

Concurrent callers (e.g. 50 workflow nodes invoking the MCP surface at once) result in one HubSpot refresh request, not 50.

## API surface

| Method | Path | Purpose |
|---|---|---|
| POST | `/integrations/hubspot/authorize` | Build authorize URL, set state replay guard |
| GET  | `/integrations/hubspot/oauth2callback` | Verify state, exchange code, encrypt + store |
| POST | `/integrations/hubspot/credentials` | Public view of credentials (refresh token never leaves server) |
| POST | `/integrations/hubspot/load` | List contacts + companies + deals as `IntegrationItem`s |
| POST | `/integrations/hubspot/get_hubspot_items` | Alias of `/load` (matches the original `main.py` route name) |
| POST | `/integrations/hubspot/health` | Per-connection telemetry (token expiry, scopes, hub_id, sample counts) |
| GET  | `/integrations/hubspot/mcp/tools` | List MCP tool definitions |
| POST | `/integrations/hubspot/mcp/call` | Invoke a tool by name (form: `tool`, `arguments` JSON) |

### MCP tools

| Tool | What it does |
|---|---|
| `hubspot_search_contacts` | Free-text search via `/crm/v3/objects/contacts/search` |
| `hubspot_get_contact` | Fetch one contact with rich properties |
| `hubspot_list_companies` | Paginated company list |
| `hubspot_search_deals_by_stage` | Filter deals by `dealstage` |
| `hubspot_get_company_with_associations` | Company + associated contacts + deals (account-level LLM context) |

A workflow node binds to a tool name, the platform calls it, gets JSON back. The OAuth + token vault + rate-limit machinery underneath is identical to the `/load` path — this is just a thinner projection.

## Why these choices

**Fernet instead of raw AES-GCM.** Fernet is a vetted authenticated-encryption format with built-in IV, version byte, and HMAC. Same security guarantees as raw AES-GCM, less surface area for bugs.

**HMAC-signed state with a Redis replay guard, not Redis-stored state.** The signature lets the callback verify validity statelessly. Redis is consulted only to enforce single-use. If Redis is briefly unavailable mid-flow, we don't accidentally accept a forged state.

**Redis for token storage despite encrypting it.** The assessment ships Redis, not Postgres. The encryption + lock pattern transfers identically when credentials move to Postgres in production — only the storage layer changes.

**Synthetic group `IntegrationItem`s for Contacts / Companies / Deals.** Mirrors the Airtable Base→Table hierarchy already in the reference. The data model supports tree shape via `parent_id`; we use it.

**`postMessage` instead of `popup.closed` polling.** Stripe Connect, Shopify, Slack OAuth all do this. It eliminates a real race: the user closes the popup before the token row lands in Redis. Polling is kept as a fallback for environments where COOP headers strip `window.opener`.

**Token introspection on token exchange.** A single `GET /oauth/v1/access-tokens/{token}` gives us `hub_id`, scopes, and the user's email — exactly what `/health` and the MCP tool URL templates need.

## Trade-offs and what's deferred

These are intentionally not in this submission. Each is documented because a senior submission names what it skipped and why.

| Skipped | Why | Effort to add |
|---|---|---|
| Postgres for connections + items | Redis ships in the assessment scaffold; introducing a second datastore exceeds scope | 0.5 day, SQLAlchemy + Alembic + migration |
| pgvector co-location + hybrid search | Requires Postgres | 1 day on top of Postgres |
| Arq workers for sync | Sync is in-request here; works for the assessment, not for 100k-row HubSpot accounts | 1 day, move `get_items_hubspot` body into an Arq task and return 202 |
| Provider plugin protocol across all 3 providers | Refactoring Notion + Airtable risks breaking working reference code; HubSpot is internally structured to fit a plugin shape | 0.5 day |
| Webhook receiver for delta sync | Polling is sufficient at assessment scale | 1 day, HMAC-verify + queue |
| SSE for live sync progress | Nice UX, low signal | 0.5 day |
| Per-tenant KMS-backed DEKs | Single-tenant assessment scope. The single `TOKEN_ENCRYPTION_KEY` is envelope-encryption-ready — swap `_fernet()` for a KMS call | 1 day per KMS backend |
| Audit log of token uses | Compliance, not functional | 2 h, add `audit_log` table |

## Production notes

If this work were going into VectorShift's product, four extensions matter most:

**Postgres for credentials + items.** Redis is fine for transient state but durability and queryability belong in a relational store. The Fernet vault + distributed-lock refresh pattern is unchanged — the SQLAlchemy model replaces the Redis SET/GET.

**pgvector co-located with synced items.** Sync writes the canonical row *and* the embedding in one transaction so retrieval nodes can do hybrid search (`tsvector @@` + cosine) over HubSpot data without a second pipeline.

**Arq workers for sync.** Move `get_items_hubspot` off the request path. The route returns 202 with a job id; an asyncio-native worker reuses the same `httpx` client + token vault. Per-`hub_id` token-bucket rate limits live in Redis so concurrent connections don't compete.

**Provider plugin protocol.** `_OBJECT_SPECS` in `hubspot.py` is already the shape of a plugin: each provider declares its objects, mapping, and OAuth quirks once. Notion and Airtable are deliberately not refactored because doing so would risk the working reference code with no scope-relevant benefit.

## File-level diff

Changes vs. the original assessment scaffold:

```
backend/
  config.py                          NEW   env loader, no hardcoded secrets
  .env.example                       NEW   secrets template (real .env gitignored)
  redis_client.py                    EDIT  + redis_lock(), set_if_not_exists()
  verify.py                          NEW   21-check end-to-end smoke test
  integrations/
    _security.py                     NEW   HMAC state + Fernet token vault
    _http.py                         NEW   shared httpx + retry + Retry-After
    hubspot.py                       FILL  full implementation
    hubspot_mcp.py                   NEW   MCP tool surface
  main.py                            EDIT  + /health, /mcp/tools, /mcp/call routes

frontend/src/
  integrations/hubspot.js            NEW   replaces empty slack.js, postMessage handoff
  integrations/slack.js              DEL   was empty
  integration-form.js                EDIT  register HubspotIntegration
  data-form.js                       EDIT  endpoint mapping + readable list rendering
```

No changes to `notion.py`, `airtable.py`, or any other reference file.

## Manual smoke test

After Redis + backend + frontend are running:

1. **Connect:** dropdown → HubSpot → Connect → grant scopes → "HubSpot Connected" badge appears within ~1s of popup closing (no `setInterval` lag).
2. **Health:**
   ```bash
   curl -X POST http://localhost:8000/integrations/hubspot/health \
        -F user_id=TestUser -F org_id=TestOrg
   ```
   Expect `{ "connected": true, "token_expires_in_seconds": ~1799, ... }`.
3. **Load:** click **Load Data**. Textarea fills with `[Contact] ...`, `[Company] ...`, `[Deal] ...` rows. Backend console prints the same.
4. **MCP tools list:**
   ```bash
   curl http://localhost:8000/integrations/hubspot/mcp/tools
   ```
5. **MCP tool call:**
   ```bash
   curl -X POST http://localhost:8000/integrations/hubspot/mcp/call \
        -F user_id=TestUser -F org_id=TestOrg \
        -F tool=hubspot_search_contacts \
        -F arguments='{"query":"acme","limit":5}'
   ```
6. **Refresh:** wait 25 minutes, hit `/load` again. The next call transparently refreshes the token.

## References

- [HubSpot OAuth Quickstart](https://developers.hubspot.com/docs/apps/legacy-apps/authentication/oauth-quickstart-guide)
- [HubSpot CRM v3 API Reference](https://developers.hubspot.com/docs/api-reference/crm-companies-v3/guide)
- [Model Context Protocol spec](https://modelcontextprotocol.io/)
- [Singer / tap-hubspot — incremental sync state model](https://github.com/singer-io/tap-hubspot)
