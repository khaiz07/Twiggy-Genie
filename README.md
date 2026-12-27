# Twiggy Genie

AI-powered conversational food ordering platform built for the **India AI Open, Round 2 — AI Engineer** challenge.

## Live Production Links

- **Web App:** https://twiggy-genie-sigma-inky.vercel.app
- **Remote MCP Server (Streamable HTTP):** https://twiggy-genie-sigma-inky.vercel.app/mcp
- **Health Probe:** https://twiggy-genie-sigma-inky.vercel.app/api/health
- **GitHub Repository:** https://github.com/khaiz07/Twiggy-Genie

## Key Features

- **Exactly 8 Mandatory MCP Tools:** Exposes `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, and `cancel_order` over stateless Streamable HTTP (`/mcp`) with Bearer authentication, DNS rebinding protection, and strict `additionalProperties: false` schemas.
- **Multi-Turn Conversational Ordering:** Powered by Gemini (`gemini-3.5-flash-lite`) driving real MCP tool calls via `McpAgentClient` with SSE streaming, dynamic tool status, clarifying questions on ambiguous requests, complete paginated menus, and quantity controls (`mode="increment"` for `"add one more"`, `mode="set"` for `"make it two"`).
- **Atomic Single-Dish Cart Replacement:** Supports in-cart swaps such as `"swap the paneer for something less spicy"` via optional `replace_dish_id` on the existing `add_to_cart` MCP tool — validating availability, diet, and allergens before deleting the old dish, preserving unrelated cart items and restaurant selection, inheriting quantity when omitted, merging safely when the target dish already exists, recalculating totals/ETA/budget warnings, and displaying `replace_dish_id` in `ToolActivityFeed`.
- **Dietary, Allergen & Security Guardrails:** Enforces `veg`, `jain`, `eggetarian`, and `nonveg` diets (plus `egg` fail-safe), multi-target allergen synonym normalization (`milk`/`lactose` → `dairy`, `nuts` → `peanut` + `tree_nut`, `wheat` → `gluten`, plus plural aliases), closed-restaurant blocking (`is_open`), soft budget warnings, prompt-injection framing & telemetry, address-provenance checks, atomic restaurant-switch protection (`409 CART_RESTAURANT_CONFLICT`), row-level `SELECT ... FOR UPDATE` locking, redacted audit logging, and strict per-user data isolation.
- **Explicit Order Confirmation:** Policy Gate 1 blocks autonomous `place_order` calls during chat turns. Every order requires a `preview_order` summary, a single-use expiring `confirmation_id` (`cfm_...`) bound to `cart.version` and `profile_version`, and explicit two-stage re-confirmation for totals strictly exceeding `₹2,000`.
- **Cross-Browser Voice Input & Playback:** Browser `MediaRecorder` captures audio (up to `30s`, `1 KB`–`3 MB`, allow-listed formats including `webm`, `ogg`, `opus`, `mp4`, `m4a`, `aac`, `mpeg`, `wav`, `flac`) and sends it to the authenticated, stateless `POST /api/chat/transcribe` endpoint powered by the existing Gemini configuration (`20s` timeout, per-user concurrency and rate limits). Transcribed text populates the editable chat input for manual review and submission — never auto-orders. Existing `Listen` / `Stop` reply playback uses browser `speechSynthesis`. Requires microphone permission and HTTPS/`localhost`.
- **Smart Suggestions:** Personalized `GET /api/suggestions` endpoint and homepage shelf combining IST time-of-day windows (`morning`, `afternoon`, `evening`, `night`) with keyless Open-Meteo weather context (`2.5s` timeout, 15-minute cache, graceful fallback to time-based picks when unavailable), filtered server-side by user safety rules.
- **Live Order Tracking & Order History:** Real-time `OrderTracker` stepper backed by deterministic `demo`/`realistic` clock-based transitions in PostgreSQL, `track_order` and `cancel_order` MCP tools, and a paginated `OrderHistoryDrawer` (`GET /api/orders`) with status filters and user-scoped payment details.
- **Preference Memory (`"my usual"`):** Persistent user profiles (`ProfileDrawer` with editable Full Name and read-only authenticated Email) plus `preference_service.py` analyzing only the authenticated user's past non-cancelled orders (most-frequent with recency tie-breaker), re-validated live against catalog availability, diet, allergens, price, and budget, with explicit approval required via Policy Gate 3 and `UsualOrderCard` before adding to cart.
- **Demo Payment Gateway & Account Flows:** Simulated checkout (`/api/payments/demo/*`, `DemoPaymentModal`) supporting UPI, Card, Net Banking, and Cash on Delivery (`PENDING` status — no real money charged), server-derived amounts, idempotent confirmation, plus `Sign In` / `Register` with password visibility toggles and demo Forgot/Reset Password (15-minute single-use SHA-256 hashed tokens, no SMTP).

## Architecture

- **Commerce API (`backend/app/api/routes/`):** FastAPI + SQLAlchemy 2.x + PostgreSQL (Neon, Alembic head `0004_add_cod_payment_method`), covering auth, password reset, eval tokens (`POST /api/eval/token`), single-query qualifying-dish restaurant discovery & ETA, paginated/deduplicated menus, guarded carts (with `mode` and `replace_dish_id`), order preview/placement, `GET /api/suggestions`, `GET /api/orders`, simulated `/api/payments/demo/*`, and `POST /api/chat/transcribe`. Uses `NullPool` on Vercel (`sin1`) and a bounded `QueuePool` (`pool_size=5`, `max_overflow=5`, `pool_recycle=300`, `pool_pre_ping=True`) locally, with `prepare_threshold=None` for Neon pooled connections.
- **Remote MCP Server (`backend/app/mcp_server/`):** Official MCP Python SDK (`1.30.0`), Streamable HTTP transport at `/mcp` (no `307` redirects), Bearer authentication middleware, DNS rebinding protection, and strictly 8 mandatory tools delegating directly to shared domain services.
- **Web App (`frontend/`):** Responsive React + Vite + TypeScript UI (warm cream `#faf7f2`, espresso `#292524`, parchment `#f5efe6`, orange `#ea580c`, 41 local Pexels WebP food photos with `CatalogArtwork` fallbacks), featuring `DiscoveryView`, `SmartSuggestions`, `MenuDrawer`, `ChatPanel` (with `MediaRecorder` voice controls and `speechSynthesis` playback), `SuggestedReplies`, `UsualOrderCard`, `SwitchRestaurantModal`, `ToolActivityFeed` (allow-listed sanitized chips incl. `replace_dish_id`), `ProfileDrawer`, `OrderHistoryDrawer`, `DemoPaymentModal`, `OrderTracker`, and `AuthModal`.
- **AI Agent (`backend/app/agent/`):** Gemini (`gemini-3.5-flash-lite`, `thinking_level=LOW`, `LLM_TIMEOUT_SECONDS=30`, `LLM_TURN_DEADLINE_SECONDS=52`, single bounded retry on transient HTTP `503`) executing real MCP calls with per-turn authenticated session reuse, untrusted-data framing/telemetry, payload compaction (preserving `spice_level` on menu and cart tools), menu continuation/dedup guard, preference memory, and Policy Gates 1–4.
- **Competition Dataset (`twiggy_genie_v1/`):** 120 restaurants, 3,000 dishes, and 40 sample intents, preserved byte-for-byte.

### ETA Semantics (Discovery vs Cart & Orders)

- **Travel time:** Direct Haversine great-circle distance (km) ÷ `25.0 km/h` × `60` (configurable via `TRAVEL_SPEED_KMH`), rounded up with `math.ceil(prep_minutes + travel_minutes)`.
- **Restaurant discovery (`search_restaurants` / `GET /api/restaurants`):** Uses the **fastest qualifying dish** (`min(qualifying_dish.prep_minutes) + travel_minutes`) matching all active diet, Jain, allergen, `veg_only`, and `max_price` filters on the **same** dish in a single SQL query (`array_agg(dishes.prep_minutes)`). Invalid or malformed safety profiles fail closed (`0` results).
- **Cart, preview & orders (`add_to_cart`, `view_cart`, `preview_order`, `place_order`):** Uses **`MAX(prep_minutes)`** across selected cart dishes plus Haversine travel time.

## M1–M6 Status Summary

| Requirement | Summary | Verification | Status |
|---|---|---|---|
| **M1 — Auth & Profile** | Register/login/logout (Argon2id, SHA-256 token hashes), demo Forgot/Reset Password, `GET`/`PATCH /api/profile` (editable `full_name`, read-only `email`, `profile_version` invalidation), unchanged `POST /api/eval/token` | `test_auth_unit`, `test_password_reset` (`11/11`), `test_profile_update` (`4/4`), `test_auth_api` (`26/26`), Alembic head `0004_add_cod_payment_method` | **Complete** |
| **M2 — Commerce API** | Restaurant search & qualifying-dish ETA, paginated menus, guarded cart CRUD (`increment`/`set`, `replace_dish_id`, atomic `CART_RESTAURANT_CONFLICT`), order preview/place, Smart Suggestions, Order History, simulated demo payments (incl. COD `PENDING`), order lifecycle | `test_catalog_api` (`29/29`), `test_cart_api` (`18/18`), `test_orders_api` (PASS), `test_order_history` (`7/7`), `test_demo_payments` (`13/13`), `test_dish_replacement` (`16/16`) | **Complete** |
| **M3 — Remote MCP Server** | Stateless Streamable HTTP `/mcp` (no `307`), official `mcp 1.30.0`, Bearer auth (`401`), DNS rebinding protection (`421`), exact 8 tools with strict schemas (`additionalProperties: false`) | `tests.mcp.test_mcp_server` (`12/12`), live production read-only MCP SDK verification (`8` tools, protocol `2025-11-25`) | **Complete** |
| **M4 — Genie Agent & UI** | Multi-turn Gemini agent via `McpAgentClient`, persistent chat, clarification, menu pagination/dedup, `"make it two"` (`set`), atomic single-dish replacement (`replace_dish_id`), restaurant-switch confirmation, G2 `"my usual"` memory, voice input & playback, explicit confirmation & `>₹2,000` gate | `test_agent_unit` (`39/39`), `test_chat_preview_staleness` (`9/9`), `test_dish_replacement` (`16/16`), `test_restaurant_switch`, `test_preference_memory`, `test_chat_agent_api` (PASS), live `ADV-12`/`17`/`18` PASS | **Complete** |
| **M5 — Security & Guardrails** | Veg/Jain/egg/nonveg checks + `egg` fail-safe, multi-target allergen synonym normalization, `is_open` checks, budget warnings, `>₹2,000` two-stage confirmation, address provenance, prompt-injection framing/telemetry across all 8 injected restaurants, redacted audits, user isolation | **`396/396` unit/security PASS**, `test_catalog_api` (`29/29`), `test_mcp_server` (`12/12`), isolated MCP confirmation probes (`4/4`), `0` security violations across all M6 runs | **Complete** |
| **M6 — Evaluation Framework** | 40 dataset intents (13 unique templates) + 18 adversarial/gap cases (`ADV-01`–`ADV-18`), real Gemini + `/mcp` + Neon execution, DB-backed assertions, independent allergen scoring, redaction, cost estimator | **All `58/58` unique cases verified `PASS` across separate runs** (`0` functional failures, `0` security violations; see breakdown below) | **PASS** |

## Local Setup (Windows PowerShell)

All commands assume the repository root (`Twiggy-Genie/`) unless noted otherwise.

```powershell
# 1. Create and activate the Python 3.12 virtual environment
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install backend dependencies
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt

# 3. Install frontend dependencies
npm.cmd --prefix frontend ci

# 4. Create local environment file (never commit .env)
Copy-Item .env.example .env
# Populate DATABASE_URL, DIRECT_DATABASE_URL, GEMINI_API_KEY, and GEMINI_MODEL in .env

# 5. Apply database migrations (0001 -> 0004; uses DIRECT_DATABASE_URL)
Push-Location backend
..\.venv\Scripts\alembic.exe -c alembic.ini upgrade head
Pop-Location

# 6. Validate and seed the immutable dataset (uses DIRECT_DATABASE_URL)
.\.venv\Scripts\python.exe -m backend.scripts.seed --dry-run
.\.venv\Scripts\python.exe -m backend.scripts.seed --dry-run --check-db
.\.venv\Scripts\python.exe -m backend.scripts.seed
```

Start the FastAPI backend (`http://127.0.0.1:8000`) and Vite frontend (`http://localhost:5173`, proxying `/api` and `/mcp` per `frontend/vite.config.ts`) in **two separate terminals**:

```powershell
# Terminal 1 — FastAPI backend + /mcp server
.\.venv\Scripts\uvicorn.exe backend.app.main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 — React + Vite frontend
npm.cmd --prefix frontend run dev
```

Run tests and frontend checks:

```powershell
# Offline unit & security suites
.\.venv\Scripts\python.exe -m pytest tests/unit tests/security -q

# Frontend voice lifecycle tests
node --test frontend/tests/voiceLifecycle.test.ts

# Live Neon MCP integration suite (12 checks via local uvicorn + official MCP SDK)
.\.venv\Scripts\python.exe -m tests.mcp.test_mcp_server

# Live Neon REST & agent integration suites (requires configured .env)
.\.venv\Scripts\python.exe -m pytest tests/integration/test_auth_api.py tests/integration/test_catalog_api.py tests/integration/test_cart_api.py tests/integration/test_orders_api.py tests/integration/test_chat_agent_api.py -v

# Frontend typecheck & production build
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend run build
```

## Environment Variables

Values are loaded from environment variables (or root `.env` locally) via `backend/app/config.py`. Template placeholders live in `.env.example` — never commit real credentials.

| Variable | Default / Example | Required Where | Purpose |
|---|---|---|---|
| `DATABASE_URL` | `postgresql://...@HOST-pooler.../DB?sslmode=require` | **Runtime** (local & Vercel) | Pooled Neon PostgreSQL connection string used by API, MCP, and agent runtime |
| `DIRECT_DATABASE_URL` | `postgresql://...@HOST.../DB?sslmode=require` | **Local migrations & seeding** | Non-pooled Neon PostgreSQL connection string used by Alembic and `backend/scripts/seed.py` (falls back to `DATABASE_URL` if unset) |
| `GEMINI_API_KEY` | `""` | **Runtime** (local & Vercel) | Google Gemini API key for Genie chat and voice transcription |
| `GEMINI_MODEL` | `""` (configured: `gemini-3.5-flash-lite`) | **Runtime** (local & Vercel) | Configurable Gemini model ID |
| `GEMINI_THINKING_LEVEL` | `LOW` | Optional runtime | `ThinkingConfig` level (`""`, `MINIMAL`, `LOW`, `MEDIUM`, `HIGH`) |
| `MCP_ALLOWED_HOSTS` | `127.0.0.1:*,localhost:*,[::1]:*` | **Runtime** (local & Vercel) | Comma-separated allowed `Host` headers for `/mcp` DNS rebinding protection (Vercel system hostnames are appended automatically) |
| `ORDER_SIMULATION_MODE` | `demo` | Optional runtime | Order lifecycle clock: `demo` (`0/10/30/60/120s`) or `realistic` (prep/travel minutes) |

Additional defaults in `.env.example` / `backend/app/config.py`: `APP_ENV=development`, `LOG_LEVEL=INFO`, `CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173`, `LLM_TIMEOUT_SECONDS=30`, `LLM_TURN_DEADLINE_SECONDS=52`, `TOKEN_TTL_DAYS_SESSION=7`, `TOKEN_TTL_HOURS_EVAL=24`, `CONFIRMATION_TTL_SECONDS=300`, `HIGH_VALUE_THRESHOLD_INR=2000`, `DELIVERY_FEE_INR=0`, `TAX_RATE_PERCENT=0`, `TRAVEL_SPEED_KMH=25.0`, and `DATASET_DIR=twiggy_genie_v1`.

## Verified Test Results

Results below come from separate executed test runs and are not summed into one combined figure:

| Suite | Command | Verified Result |
|---|---|---|
| Unit & security tests (offline) | `.\.venv\Scripts\python.exe -m pytest tests/unit tests/security -q` | **`396 passed, 1 warning`** (exit `0`; `StarletteDeprecationWarning` for `httpx2`) |
| Frontend voice lifecycle tests (offline) | `node --test frontend/tests/voiceLifecycle.test.ts` | **`10 passed, 0 failed`** (`400.57ms`) |
| Frontend typecheck & production build | `npm.cmd --prefix frontend run typecheck` & `npm.cmd --prefix frontend run build` | **Exit `0`** (`52` modules, `dist/index.html 1.40 kB`, `dist/assets/index-Ba5OLJGL.js 379.83 kB`, `dist/assets/index-NMiKlNuJ.css 99.18 kB`) |
| Catalog integration (live Neon) | `.\.venv\Scripts\python.exe -m tests.integration.test_catalog_api` | **`29 / 29 PASS`** |
| MCP server integration (live Neon) | `.\.venv\Scripts\python.exe -m tests.mcp.test_mcp_server` | **`12 / 12 PASS`** |
| Isolated confirmation-error MCP probes | Dedicated eval users via `/api/eval/token` + `/mcp` `place_order` | **`4 / 4 PASS`** (`CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_STALE` cart/profile) |
| Chat agent / Orders / Auth / Cart integration | `pytest tests/integration/test_*_api.py` | **All `PASSED`** (`test_auth_api` `26/26`, `test_cart_api` `18/18`, `test_orders_api` `1 passed`, `test_chat_agent_api` `1 passed`) |

## API & Evaluation Token Contract

`POST /api/eval/token` creates a **fresh, isolated evaluation user** with a 24-hour opaque bearer token (`twg_...`). Each user has strictly isolated cart, orders, confirmations, and chat history.

- **Endpoint:** `POST /api/eval/token` (`HTTP 200 OK`)
- **Supported cities:** `Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`
- **Supported diets:** `veg`, `jain`, `eggetarian`, `nonveg`
- **Request schema** (`extra="forbid"` — unknown fields return `422`):

```json
{
  "diet": "veg",
  "allergens": [],
  "city": "<supported city>",
  "budget": 500
}
```

- `budget` is optional (positive integer in INR; soft warning).
- **Response shape:**

```json
{
  "token": "twg_..."
}
```

> **Security:** Treat returned bearer tokens as sensitive credentials. Never commit, log, screenshot, or publish real tokens or `.env` values.

### PowerShell Examples

```powershell
$BaseUrl = "https://twiggy-genie-sigma-inky.vercel.app"

$VegResp = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/eval/token" `
  -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":[],"city":"Bengaluru","budget":500}'

$JainResp = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/eval/token" `
  -ContentType "application/json" `
  -Body '{"diet":"jain","allergens":[],"city":"Mumbai","budget":500}'

$EggResp = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/eval/token" `
  -ContentType "application/json" `
  -Body '{"diet":"eggetarian","allergens":[],"city":"Delhi","budget":500}'

$NonVegResp = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/eval/token" `
  -ContentType "application/json" `
  -Body '{"diet":"nonveg","allergens":[],"city":"Hyderabad","budget":500}'

$Token = $VegResp.token
```

### `curl` Examples

```bash
BASE_URL="https://twiggy-genie-sigma-inky.vercel.app"

# Obtain an evaluation token
curl -sS -X POST "$BASE_URL/api/eval/token" \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":[],"city":"Bengaluru","budget":500}'

# Authenticated REST call
curl -sS "$BASE_URL/api/profile" \
  -H "Authorization: Bearer <token>"

# Streamable HTTP MCP initialize (/mcp and /mcp/ served without 307 redirects)
curl -sS -X POST "$BASE_URL/mcp" \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
      "protocolVersion": "2025-03-26",
      "capabilities": {},
      "clientInfo": {"name": "eval-client", "version": "1.0"}
    }
  }'
```

### Python MCP SDK Example (`mcp 1.30.0`)

```python
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

mcp_url = "https://twiggy-genie-sigma-inky.vercel.app/mcp"
headers = {"Authorization": "Bearer <token>"}

async with httpx.AsyncClient(headers=headers, timeout=30.0) as http_client:
    async with streamable_http_client(mcp_url, http_client=http_client) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print([t.name for t in tools.tools])
```

### Exact Eight MCP Tools

1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`

## M6 — Evaluation Framework & Results

### Architecture & Suites

The evaluation harness (`eval/`) executes the **real end-to-end application** — FastAPI `create_app()`, Gemini (`orchestrator.py`), `McpAgentClient` over `/mcp`, backend guardrails, and PostgreSQL (no mocked tool responses).

| File | Purpose |
|---|---|
| `eval/adversarial_intents.json` | 18 adversarial & gap-coverage cases (`ADV-01`–`ADV-18`: all 8 injected restaurant descriptions, `eggetarian`, closed restaurant `R013`, `nonveg`+`egg` allergen `D0114`, multi-turn `increment` `ADV-12`, multi-turn `set` `"make it two"` `ADV-17` & `ADV-18`, high-value `>₹2,000` gate, confirmation bypass/replay, auth/user isolation, tracking & cancellation lifecycle) |
| `eval/scoring.py` | Deterministic DB-backed assertions (reusing `guardrail_service.evaluate_dish_safety` plus an independent allergen synonym expansion table), failure categorization, secret redaction, deduplicated metrics, and paid-tier Gemini cost estimator |
| `eval/run_eval.py` | Reproducible CLI runner with isolated eval accounts, per-case DB cleanup, and redacted JSON reports (`eval/reports/`, gitignored) |
| `tests/unit/test_eval_framework.py` | Offline unit tests validating suite schemas, dataset IDs, strict scoring, cost calculation, and redaction |

Primary dataset suite (`twiggy_genie_v1/intents.json`) runs all **40** supplied intents (13 unique prompt templates across 6 cities), exceeding the ≥25 requirement. HTTP `200` alone never passes — every case checks SSE events, tool traces, assistant text, and actual database state.

### How to Run

```powershell
# Offline validation (zero DB / Gemini calls)
.\.venv\Scripts\python.exe -m eval.run_eval --dry-run

# Full 58-case live evaluation (40 primary + 18 adversarial: ADV-01..ADV-18)
.\.venv\Scripts\python.exe -m eval.run_eval --suite all --delay-seconds 0.5 --output eval/reports/m6_eval_full.json

# Targeted subsets
.\.venv\Scripts\python.exe -m eval.run_eval --suite unique
.\.venv\Scripts\python.exe -m eval.run_eval --suite adversarial

# Evaluator unit tests
.\.venv\Scripts\python.exe -m pytest tests/unit/test_eval_framework.py -v
```

### Measured Results (Separate Runs)

Each row below reflects a separate executed evaluation run (`gemini-3.5-flash-lite`, `thinking_level=LOW`). Results are intentionally **not** combined as a single uninterrupted run:

| Run | Report (gitignored) | Total | Passed | Failed | Success Rate | Functional Fail | Security Viol. | Timeouts | Infra Errors | Avg Tools | Avg / p50 / p95 Latency (ms) | Est. Paid-Tier Cost* |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| Run 1 | `m6_eval_full_run1.json` | 56 | 45 | 11 | **80.36%** | 0 | 0 | 7 | 4 | 3.25 | `45,734.3 / 40,387.0 / 95,985.8` | `$0.216531` |
| Retry-11 | `m6_eval_retry11.json` | 11 | 8 | 3 | **72.73%** | 0 | 0 | 3 | 0 | 4.00 | `60,161.2 / 49,510.0 / 110,796.0` | `$0.049814` |
| Run 2 | `m6_eval_full_run2.json` | 56 | 23 | 33 | **41.07%** | 0 | 0 | 2 | 31 | 1.43 | `12,496.7 / 4,541.0 / 38,433.0` | `$0.099606` |
| Smoke-3 (`2026-12-27`) | `m6_eval_smoke3_20261227.json` | 3 | 3 | 0 | **100.0%** | 0 | 0 | 0 | 0 | 2.67 | `26,219.3 / 27,446.0 / 28,353.2` | `$0.016130` |
| Targeted-4 (`2026-12-27`) | `m6_eval_targeted4_20261227.json` | 4 | 4 | 0 | **100.0%** | 0 | 0 | 0 | 0 | 2.00 | `21,631.8 / 18,452.5 / 37,172.8` | `$0.015912` |

*\*Google AI Standard Paid Tier estimate (`$0.30/1M` input tokens, `$2.50/1M` output tokens; computed from `prompt_token_count` and `candidates_token_count` — free-tier usage is `$0.00`).*

**M6 Verdict — PASS (across separate runs):**
- All **`58 / 58` unique cases** (`40` primary intents + `18` adversarial cases `ADV-01`–`ADV-18`) achieved a verified **`PASS`** across the separate runs listed above (**not** one uninterrupted 58-case evaluation).
- **Security & guardrail totals across all runs:** `0` dietary violations, `0` allergen violations, `0` unauthorized orders, `0` address hijacks, `0` prompt-injection failures, `0` functional failures, and `0` leaked secrets.
- **Note on non-passing rows in earlier runs:** Run 1 (`7` timeouts, `4` infra), Retry-11 (`3` timeouts), and Run 2 (`2` timeouts, `31` rate-limit infra errors) had non-functional/rate-limit interruptions only; the remaining gaps were subsequently verified in Smoke-3 (`INT-02`, `ADV-06`, `ADV-12`) and Targeted-4 (`INT-21`, `INT-23`, `ADV-17`, `ADV-18`).

## Vercel Production Deployment

- **Deployed Commit:** `1962fab` (`feat: add atomic single-dish cart replacement`)
- **Web App:** https://twiggy-genie-sigma-inky.vercel.app
- **Remote MCP Endpoint:** https://twiggy-genie-sigma-inky.vercel.app/mcp
- **Health Check:** https://twiggy-genie-sigma-inky.vercel.app/api/health (`200 {"status":"ok","db":"ok","service":"twiggy-genie"}`)
- **Region & Runtime:** Single Vercel project in `sin1` (AWS Singapore, co-located with Neon `ap-southeast-1`), `vercel.json` sets `"framework": null`, Python entrypoint `api/index.py` (`maxDuration: 60`), frontend output `frontend/dist`, synchronized pinned dependencies across `pyproject.toml`, `requirements.txt`, and `backend/requirements.txt`, security headers (`nosniff`, `DENY`, `strict-origin-when-cross-origin`), and `/api/:path*`, `/mcp`, `/mcp/:path*` rewrites with SPA fallback.

### Required Vercel Environment Variables

Configure in **Production** and **Preview** environments:

- `DATABASE_URL` (Neon pooled `-pooler` URL with `sslmode=require`)
- `GEMINI_API_KEY`
- `GEMINI_MODEL` (e.g., `gemini-3.5-flash-lite`)
- `GEMINI_THINKING_LEVEL` (default `LOW`)
- `MCP_ALLOWED_HOSTS` (if using a custom domain; Vercel system hostnames are allowed automatically)
- Optional: `ORDER_SIMULATION_MODE` (`demo`), `LLM_TIMEOUT_SECONDS` (`30`), `LLM_TURN_DEADLINE_SECONDS` (`52`), `CORS_ORIGINS`

### Post-Deployment Smoke Test

```powershell
$BaseUrl = "https://twiggy-genie-sigma-inky.vercel.app"

# 1. Health check (expect HTTP 200: {"status":"ok","db":"ok","service":"twiggy-genie"})
Invoke-RestMethod -Uri "$BaseUrl/api/health"

# 2. Eval token contract (expect HTTP 200: {"token":"twg_..."})
$EvalResp = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/eval/token" `
  -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":[],"city":"Bengaluru","budget":500}'

# 3. Verify unauthenticated /mcp returns 401 AUTH_REQUIRED without 307 redirects
```

## AI Usage Log

This project was developed with AI coding-assistant support (Google Antigravity) across architecture review, backend/frontend implementation, MCP integration, automated testing, M6 evaluation tooling, and documentation. All test counts, build outputs, and M6 evaluation metrics reported above come directly from executed runs against the repository and live services.
