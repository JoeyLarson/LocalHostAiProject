# Architecture — LocalHostAiProject

A full-stack, locally-hosted AI application. A browser UI talks to a FastAPI
backend, which orchestrates **Claude-based agents** (the reasoning layer) and a
**local vLLM model** (the bulk-generation layer), persisting state in
**PostgreSQL** managed via **pgAdmin**. Every service except the browser runs in
Docker.

- **Repo:** https://github.com/JoeyLarson/LocalHostAiProject.git
- **Status:** greenfield (README only)

---

## 1. System Overview

```
┌─────────────┐
│  Browser UI │  static HTML/JS  (http://localhost:8080)
└──────┬──────┘
       │  HTTP/JSON  (POST /chat, GET /history)
       ▼
┌────────────────────────────────────────────────────────────┐
│  FastAPI Backend            (container: backend  :3000)      │
│                                                              │
│   main.py ──► Orchestrator ──► Planner Agent  (Claude)       │
│                   │        └──► Writer Agent   (Claude)       │
│                   │                                          │
│                   ├──► vLLM client  ───────────────┐         │
│                   └──► DB layer (asyncpg)           │         │
└───────────────────────┬─────────────────────────┬──┴────────┘
                         │                         │
            ┌────────────▼──────────┐   ┌──────────▼───────────┐
            │ PostgreSQL  :5432     │   │ vLLM OpenAI API :8000 │
            │ (service: db)         │   │ (container: vllm)     │
            └────────────▲──────────┘   └──────────────────────┘
                         │
            ┌────────────┴──────────┐
            │ pgAdmin  :5050        │   ┌──────────────────────┐
            │ (container: pgadmin)  │   │  Anthropic API (cloud)│◄── Claude agents
            └───────────────────────┘   └──────────────────────┘
```

**Two-tier inference is the core design idea:**

| Tier | Runs on | Used for | Cost |
|------|---------|----------|------|
| **Reasoning** | Claude (Anthropic API) | Planning, routing, synthesis, critique | Per-token, cloud |
| **Generation** | vLLM (local GPU) | Bulk/parallel subtask generation | Free after hardware |

Claude decides *what* to do; vLLM does the *volume* work cheaply and privately.

---

## 2. Components

### 2.1 Browser UI
- **Tech:** plain HTML + vanilla JS (`fetch`). No build step.
- **Responsibility:** capture a query, render the plan + final answer, hold a
  `session_id` in `localStorage` for conversation continuity.
- **Served by:** an `nginx` container (or opened as a static file in dev).

### 2.2 FastAPI Backend
- **Tech:** Python 3.11, FastAPI, Uvicorn (ASGI), Pydantic for validation.
- **Responsibility:** HTTP surface, request validation, orchestration entry
  point, persistence, error handling.
- **Key endpoints:**
  - `POST /chat` — run the agent pipeline for one query.
  - `GET /history/{session_id}` — return stored turns.
  - `GET /health` — liveness probe (checks DB + vLLM reachability).

### 2.3 Agent Orchestrator
- **Responsibility:** the control flow that chains agents. Pure Python, no HTTP.
- **Flow:** `plan → fan-out to vLLM → synthesize`. Testable in isolation with a
  plain script before any HTTP exists.

### 2.4 Claude Agents (Planner, Writer)
- **Tech:** `anthropic` SDK, model `claude-sonnet-4-6`.
- **Shared context:** both load `CLAUDE.md` at runtime and inject it into the
  system prompt, plus a role-specific suffix.
- **Planner:** query → JSON list of subtasks `[{"task","agent"}]`.
- **Writer:** query + subtask results → final markdown answer.

### 2.5 vLLM Local Model
- **Tech:** `vllm/vllm-openai` image, serving an OpenAI-compatible HTTP API on
  `:8000`.
- **Client:** the backend uses the **`openai` Python library purely as a local
  HTTP client**, with `base_url` set to `http://vllm:8000/v1` and a throwaway
  `api_key`. **This does NOT use OpenAI/ChatGPT, requires no OpenAI account, and
  costs nothing** — every request goes only to the local vLLM container and never
  leaves the machine. The library is just a convenient, well-tested wrapper for
  the request/response shape, streaming, and retries.
- **Default model:** `mistralai/Mistral-7B-Instruct-v0.2`.
- **Responsibility:** execute each planner subtask, run in parallel via
  `asyncio.gather`.

### 2.6 PostgreSQL
- **Tech:** `postgres:16`, accessed via `asyncpg` connection pool.
- **Responsibility:** durable store for conversation turns and agent runs.
- **Init:** `init.sql` mounted into `/docker-entrypoint-initdb.d/`.

### 2.7 pgAdmin
- **Tech:** `dpage/pgadmin4` web UI on `:5050`.
- **Responsibility:** human inspection of the DB. Not on the request path.

---

## 3. Request Lifecycle (`POST /chat`)

```
1. Browser POSTs {message, session_id?} to /chat
2. FastAPI validates with Pydantic; mints session_id if absent and ensures a
   `sessions` row exists (insert-if-missing) before any child rows are written
3. Orchestrator.run(query):
     a. Planner (Claude) reads CLAUDE.md → returns subtasks JSON
     b. asyncio.gather → vLLM generates each subtask result in parallel
     c. Writer (Claude) reads CLAUDE.md → synthesizes final answer
4. DB layer persists: user turn, agent_run (plan+answer), assistant turn
5. FastAPI returns {plan, answer, session_id}
6. Browser renders plan + answer, stores session_id
```

**Latency note:** steps 3a and 3c are sequential cloud calls; 3b is parallel
local calls. Expect the two Claude round-trips to dominate wall-clock time.

---

## 4. Data Model

```sql
-- Parent table: one row per conversation thread.
sessions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title       TEXT,                  -- optional human label
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()   -- bumped by trigger
)

-- One row per message turn (user or assistant).
conversations (
    id          BIGSERIAL PRIMARY KEY,
    session_id  UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role        TEXT NOT NULL,         -- CHECK: 'user' | 'assistant'
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
)

-- One row per orchestrator invocation (audit/debug of agent behavior).
agent_runs (
    id          BIGSERIAL PRIMARY KEY,
    session_id  UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    user_query  TEXT NOT NULL,         -- the query that triggered the run
    plan        JSONB,                 -- planner output (subtasks)
    subtask_io  JSONB,                 -- vLLM inputs/outputs per subtask
    answer      TEXT,                  -- writer output
    error       TEXT,                  -- non-null if the run failed
    duration_ms INTEGER,               -- wall-clock time of the run
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
```

`sessions` is the parent; both child tables reference it by `UUID` foreign key
with `ON DELETE CASCADE`, so a session row must exist before its turns/runs are
inserted. Indexes: `conversations(session_id, created_at)` and
`agent_runs(session_id, created_at)` for reads, plus a GIN index on
`agent_runs(plan)` for querying inside the JSONB. The canonical schema is
`backend/db/init.sql`.

---

## 5. Configuration & Secrets

All config flows through environment variables (12-factor). Nothing secret is
committed; `.env` is gitignored and a `.env.example` documents the keys.

| Variable | Used by | Purpose |
|----------|---------|---------|
| `ANTHROPIC_API_KEY` | backend | Claude agent auth |
| `HF_TOKEN` | vllm | gated model downloads |
| `DATABASE_URL` | backend | `postgresql://admin:secret@db:5432/aiapp` |
| `VLLM_URL` | backend | `http://vllm:8000/v1` |
| `PGADMIN_EMAIL` / `PGADMIN_PASSWORD` | pgadmin | pgAdmin login (Compose maps these to the container's `PGADMIN_DEFAULT_*`) |

**Internal DNS:** containers reach each other by service name (`db`,
`vllm`) over the Compose network — not `localhost`. The Postgres service is
named `db` in `docker-compose.yml`.

---

## 6. Networking & Ports

| Service | Container port | Host port | Exposed to |
|---------|----------------|-----------|------------|
| frontend (nginx) | 80 | 8080 | browser |
| backend (FastAPI) | 3000 | 3000 | browser |
| vllm | 8000 | 8000 | backend (+ curl debugging) |
| postgres | 5432 | 5432 | backend, pgAdmin |
| pgadmin | 80 | 5050 | browser (operator) |

In production you'd drop most host port mappings and keep only the frontend +
backend public.

---

## 7. Repository Layout

```
LocalHostAiProject/
├── README.md
├── ARCHITECTURE.md            ← this file
├── CLAUDE.md                  ← agent instructions (loaded at runtime)
├── docker-compose.yml
├── .env.example
├── .gitignore
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py                ← FastAPI app + routes
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── orchestrator.py    ← chains the agents
│   │   ├── planner.py         ← Claude planner
│   │   ├── writer.py          ← Claude writer
│   │   └── vllm_client.py     ← local model calls
│   └── db/
│       ├── init.sql           ← schema, mounted into postgres
│       └── models.py          ← asyncpg pool + queries
└── frontend/
    ├── Dockerfile             ← nginx static serve
    ├── index.html
    └── app.js
```

---

## 8. Build Order (agentic coding)

Each layer is independently verifiable before the next is built.

| # | Layer | Done when… |
|---|-------|-----------|
| 1 | `docker-compose.yml` + `.env.example` + `.gitignore` | `docker compose up` starts postgres/pgadmin/vllm |
| 2 | `db/init.sql` | pgAdmin shows both tables |
| 3 | `db/models.py` | a script can insert + read a row |
| 4 | `agents/vllm_client.py` | `curl`/script gets a completion from vLLM |
| 5 | `CLAUDE.md` | agent persona + rules written |
| 6 | `agents/planner.py`, `agents/writer.py` | each returns sane output standalone |
| 7 | `agents/orchestrator.py` | a script runs full plan→generate→write |
| 8 | `backend/main.py` + `Dockerfile` | `POST /chat` works end-to-end |
| 9 | `frontend/` | browser round-trips a query |

---

## 9. Key Design Decisions

- **Why split Claude vs vLLM?** Keep reasoning quality high (Claude) while
  keeping per-query token cost and data exposure low (local vLLM for the bulk).
- **Why `CLAUDE.md` at runtime, not hardcoded prompts?** Single source of truth
  for agent behavior; editable without code changes; mounted as a volume so the
  container picks up edits on restart.
- **Why orchestrator separate from FastAPI?** Lets the whole agent pipeline be
  unit-tested as plain Python, no HTTP/ASGI scaffolding.
- **Why asyncpg pool over an ORM?** Thin, async-native, low overhead; the schema
  is small enough not to need an ORM.
- **Why the `openai` library for vLLM (not OpenAI itself)?** vLLM exposes an
  OpenAI-compatible API, so the `openai` library works as a thin, well-tested
  client — less code than hand-rolling HTTP, with streaming/retries built in.
  It is pointed at `http://vllm:8000/v1` (local only) with a dummy key; **no
  OpenAI account, no ChatGPT, no cost, nothing leaves the machine.** Swap models
  or hosts with one env var (`VLLM_URL`).
- **The only paid/cloud dependency is Claude.** Generation runs locally on vLLM
  at no per-token cost; the only external billed service is the Anthropic API,
  which you already pay for.

---

## 10. Failure Modes & Handling

| Failure | Detection | Response |
|---------|-----------|----------|
| vLLM not ready (model still loading) | connection refused / 503 | backend retries with backoff; `/health` reports degraded |
| Claude API error / rate limit | SDK exception | surface a clean error to UI; log; do not persist a partial run |
| Planner returns non-JSON | `json.loads` raises | fallback: treat whole query as a single subtask |
| Postgres unavailable at boot | pool creation fails | backend `depends_on` + retry loop in lifespan startup |
| GPU absent | vLLM fails to start | document CPU/quantized fallback (`--quantization awq`) |

---

## 11. Future Extensions

- **Streaming:** `stream=True` on Claude + vLLM, `StreamingResponse` from FastAPI,
  incremental render in UI.
- **More agents:** Researcher, Critic, Router — add a file in `agents/` and a role
  block in `CLAUDE.md`.
- **Auth:** put the backend behind an API key or session auth before exposing.
- **Observability:** structured logs + per-agent timing into `agent_runs`.
- **Model routing:** Router agent picks Claude vs vLLM per subtask by difficulty.
```