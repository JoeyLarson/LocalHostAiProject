# Architecture — LocalHostAiProject

A full-stack, locally-hosted AI application. A browser UI talks to a FastAPI
backend, which orchestrates **Claude-based agents** (the reasoning layer) and a
**local llama.cpp model server** (the bulk-generation layer, GPU-accelerated via
Vulkan), persisting state in **PostgreSQL** managed via **pgAdmin**. The project
is **containerized by design** (every component is a Docker Compose service) with
**one deliberate exception: the llama.cpp server runs natively on the host** so it
can use the AMD GPU — Docker on Windows cannot pass an AMD GPU into a container
(see §2.5).

- **Repo:** https://github.com/JoeyLarson/LocalHostAiProject.git
- **Status:** greenfield; database layer (build-order layers 1–3) implemented.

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
│                   ├──► LLM client  ────────────────┐         │
│                   └──► DB layer (asyncpg)           │         │
└───────────────────────┬─────────────────────────┬──┴────────┘
                         │                         │ host.docker.internal
            ┌────────────▼──────────┐   ┌──────────▼───────────┐
            │ PostgreSQL  :5432     │   │ llama.cpp     :8080   │
            │ (service: db)         │   │ (host, Vulkan/AMD GPU)│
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
| **Generation** | llama.cpp (local GPU, Vulkan) | Bulk/parallel subtask generation | Free after hardware |

Claude decides *what* to do; llama.cpp does the *volume* work cheaply and privately.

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
  - `GET /health` — liveness probe (checks DB + LLM server reachability).

### 2.3 Agent Orchestrator
- **Responsibility:** the control flow that chains agents. Pure Python, no HTTP.
- **Flow:** `plan → fan-out to local LLM → synthesize`. Testable in isolation
  with a plain script before any HTTP exists.

### 2.4 Claude Agents (Planner, Writer)
- **Tech:** `anthropic` SDK, model `claude-sonnet-4-6`.
- **Shared context:** both load `CLAUDE.md` at runtime and inject it into the
  system prompt, plus a role-specific suffix.
- **Planner:** query → JSON list of subtasks `[{"task","agent"}]`.
- **Writer:** query + subtask results → final markdown answer.

### 2.5 Local Model (llama.cpp)
- **Tech:** `llama.cpp`'s `llama-server` with the **Vulkan** backend, serving an
  OpenAI-compatible HTTP API on `:8080`.
- **Runs on the host — the one component NOT containerized, and why.** Every
  other service is a Docker Compose container; the local LLM is the deliberate
  exception because **Docker on Windows cannot pass an AMD GPU into a container.**
  GPU access in WSL2 containers works for NVIDIA/CUDA but not for this AMD
  RX 9070 XT: ROCm has no WSL2 support for RDNA4, and Vulkan compute isn't
  available to containers there. A containerized llama.cpp would fall back to
  **CPU-only — slow for a 7B model** (single-digit tokens/sec). Running
  `llama-server` natively lets its Vulkan backend use the GPU. The Dockerized
  backend reaches it via `http://host.docker.internal:8080/v1`. *(On an NVIDIA
  host it could be a normal GPU container; `LLM_BASE_URL` makes that swap a
  one-liner, so the design stays portable.)*
- **Client:** the backend uses the **`openai` Python library purely as a local
  HTTP client**, with `base_url` set to the URL above and a throwaway `api_key`.
  **This does NOT use OpenAI/ChatGPT, requires no OpenAI account, and costs
  nothing** — every request stays on the machine. The library is just a
  convenient, well-tested wrapper for the request/response shape and retries.
- **Why llama.cpp (not vLLM)?** vLLM is CUDA-only; this machine has an AMD
  RX 9070 XT. llama.cpp's Vulkan backend is the reliable way to use that GPU on
  Windows. The client code is identical either way — only the server + URL change.
- **Default model:** a GGUF instruct model, e.g.
  `Mistral-7B-Instruct` quantized to `Q4_K_M` (good size/quality balance).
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
     b. asyncio.gather → local LLM generates each subtask result in parallel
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
    subtask_io  JSONB,                 -- local-model inputs/outputs per subtask
    answer      TEXT,                  -- writer output
    error       TEXT,                  -- non-null if the run failed
    duration_ms INTEGER,               -- wall-clock time of the run
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
```

`sessions` is the parent; both child tables reference it by `UUID` foreign key
with `ON DELETE CASCADE`, so a session row must exist before its turns/runs are
inserted. Indexes: `conversations(session_id, id)` and
`agent_runs(session_id, created_at)` for reads, plus a GIN index on
`agent_runs(plan)` for querying inside the JSONB. (History is ordered by `id`,
the monotonic insertion sequence, so it can't be scrambled by clock skew.) The
canonical schema is `backend/db/init.sql`.

---

## 5. Configuration & Secrets

All config flows through environment variables (12-factor). Nothing secret is
committed; `.env` is gitignored and a `.env.example` documents the keys.

| Variable | Used by | Purpose |
|----------|---------|---------|
| `ANTHROPIC_API_KEY` | backend | Claude agent auth |
| `DATABASE_URL` | backend | `postgresql://admin:secret@db:5432/aiapp` |
| `LLM_BASE_URL` | backend | `http://host.docker.internal:8080/v1` (host llama.cpp) |
| `LLM_MODEL` | backend | model name sent in requests (arbitrary for llama.cpp, e.g. `local`) |
| `PGADMIN_EMAIL` / `PGADMIN_PASSWORD` | pgadmin | pgAdmin login (Compose maps these to the container's `PGADMIN_DEFAULT_*`) |

**Internal DNS:** containers reach each other by service name (e.g. `db`) over
the Compose network — not `localhost`. The Postgres service is named `db` in
`docker-compose.yml`. The llama.cpp server is **not** a Compose service (it runs
on the host); the backend reaches it via `host.docker.internal`.

---

## 6. Networking & Ports

| Service | Container port | Host port | Exposed to |
|---------|----------------|-----------|------------|
| frontend (nginx) | 80 | 8080 | browser |
| backend (FastAPI) | 3000 | 3000 | browser |
| llama.cpp (host) | — | 8080 | backend via `host.docker.internal` (+ curl debug) |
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
│   │   └── llm_client.py      ← local model calls (llama.cpp via openai lib)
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
**Status legend:** ✅ done · 🔜 next · ⬜ not started.

| # | Layer | Status | Verified by |
|---|-------|--------|-------------|
| 1 | `docker-compose.yml` + `.env.example` + `.gitignore` | ✅ done | `docker compose up` starts postgres/pgadmin |
| 2 | `db/init.sql` | ✅ done | pgAdmin shows all three tables |
| 3 | `db/models.py` | ✅ done (PR #1) | 8 integration tests pass; script inserts + reads |
| 4 | `agents/llm_client.py` (prereq: local LLM server reachable) | 🔜 next | `curl`/script gets a completion from the local server |
| 5 | `CLAUDE.md` | ✅ done | agent persona + rules written |
| 6 | `agents/planner.py`, `agents/writer.py` | ⬜ not started | each returns sane output standalone |
| 7 | `agents/orchestrator.py` | ⬜ not started | a script runs full plan→generate→write |
| 8 | `backend/main.py` + `Dockerfile` | ⬜ not started | `POST /chat` works end-to-end |
| 9 | `frontend/` | ⬜ not started | browser round-trips a query |

---

## 9. Key Design Decisions

- **Why split Claude vs a local LLM?** Keep reasoning quality high (Claude) while
  keeping per-query token cost and data exposure low (local llama.cpp for the bulk).
- **Why `CLAUDE.md` at runtime, not hardcoded prompts?** Single source of truth
  for agent behavior; editable without code changes; mounted as a volume so the
  container picks up edits on restart.
- **Why orchestrator separate from FastAPI?** Lets the whole agent pipeline be
  unit-tested as plain Python, no HTTP/ASGI scaffolding.
- **Why asyncpg pool over an ORM?** Thin, async-native, low overhead; the schema
  is small enough not to need an ORM.
- **Why llama.cpp (not vLLM)?** vLLM is CUDA-only and this machine has an AMD
  RX 9070 XT; llama.cpp's Vulkan backend uses that GPU reliably on Windows.
  Because it runs on the host (Docker GPU passthrough isn't viable for AMD on
  Windows), the backend reaches it via `host.docker.internal`.
- **Why the `openai` library for the local LLM (not OpenAI itself)?** llama.cpp
  exposes an OpenAI-compatible API, so the `openai` library works as a thin,
  well-tested client — less code than hand-rolling HTTP, with retries built in.
  It is pointed at `http://host.docker.internal:8080/v1` (local only) with a
  dummy key; **no OpenAI account, no ChatGPT, no cost, nothing leaves the
  machine.** Swap models or servers with one env var (`LLM_BASE_URL`).
- **The only paid/cloud dependency is Claude.** Generation runs locally on
  llama.cpp at no per-token cost; the only external billed service is the
  Anthropic API, which you already pay for.

---

## 10. Failure Modes & Handling

| Failure | Detection | Response |
|---------|-----------|----------|
| llama.cpp server not running / model loading | connection refused | backend retries with backoff; `/health` reports degraded |
| Claude API error / rate limit | SDK exception | surface a clean error to UI; log; do not persist a partial run |
| Planner returns non-JSON | `json.loads` raises | fallback: treat whole query as a single subtask |
| Postgres unavailable at boot | pool creation fails | backend `depends_on` + retry loop in lifespan startup |
| GPU / Vulkan unavailable | llama.cpp logs no Vulkan device, runs on CPU (slow) | use a smaller / more-quantized GGUF, or accept CPU speeds for dev |

---

## 11. Future Extensions

- **Streaming:** `stream=True` on Claude + llama.cpp, `StreamingResponse` from
  FastAPI, incremental render in UI.
- **More agents:** Researcher, Critic, Router — add a file in `agents/` and a role
  block in `CLAUDE.md`.
- **Auth:** put the backend behind an API key or session auth before exposing.
- **Observability:** structured logs + per-agent timing into `agent_runs`.
- **Model routing:** Router agent picks Claude vs local LLM per subtask by difficulty.
```