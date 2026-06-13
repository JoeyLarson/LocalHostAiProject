# Architecture — LocalHostAiProject

A full-stack, **fully local** AI application. A browser UI talks to a FastAPI
backend, which orchestrates a single **local llama.cpp model server**
(GPU-accelerated via Vulkan) acting in multiple roles — Planner, Generator, and
Writer — and persists state in **PostgreSQL** managed via **pgAdmin**. **Nothing
leaves the machine and there is no per-query cost** — there are no cloud APIs. The
project is **containerized by design** (every component is a Docker Compose
service) with **one deliberate exception: the llama.cpp server runs natively on
the host** so it can use the AMD GPU — Docker on Windows cannot pass an AMD GPU
into a container (see §2.5).

- **Repo:** https://github.com/JoeyLarson/LocalHostAiProject.git
- **Status:** all build-order layers (1–9) implemented — DB, local-LLM client, Planner/Writer agents, orchestrator, FastAPI backend, and the browser frontend. The app round-trips a query end-to-end.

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
│   main.py ──► Orchestrator ──► Planner   (local LLM)         │
│                   │        ├──► Generator (local LLM)        │
│                   │        └──► Writer    (local LLM)         │
│                   ├──► LLM client  ────────────────┐         │
│                   └──► DB layer (asyncpg)           │         │
└───────────────────────┬─────────────────────────┬──┴────────┘
                         │                         │ host.docker.internal
            ┌────────────▼──────────┐   ┌──────────▼───────────┐
            │ PostgreSQL  :5432     │   │ llama.cpp     :8081   │
            │ (service: db)         │   │ (host, Vulkan/AMD GPU)│
            └────────────▲──────────┘   │ Planner/Gen/Writer    │
                         │              └──────────────────────┘
            ┌────────────┴──────────┐
            │ pgAdmin  :5050        │      No cloud APIs —
            │ (container: pgadmin)  │      100% local, $0/query
            └───────────────────────┘
```

**One local model, multiple roles — the core design idea:**

A single llama.cpp model (on the GPU) plays every role via role-specific prompts.
The orchestrator decomposes a query, fans the subtasks out to the same model, then
synthesizes the results.

| Role | Runs on | Does | Cost |
|------|---------|------|------|
| **Planner** | llama.cpp (local GPU) | Decompose the query into subtasks (JSON) | Free |
| **Generator** | llama.cpp (local GPU) | Execute each subtask | Free |
| **Writer** | llama.cpp (local GPU) | Synthesize subtask results into the answer | Free |

Everything runs on local hardware: **no cloud, no API keys, no per-query cost,
nothing leaves the machine.**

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
- **Responsibility:** the control flow that chains the roles. Pure Python, no HTTP.
- **Flow:** `plan → fan-out to local LLM → synthesize`. Testable in isolation
  with a plain script before any HTTP exists.

### 2.4 Agents (Planner, Writer)
- **Tech:** the local llama.cpp model via `llm_client.py` (the `openai` library
  pointed at `LLM_BASE_URL`). No cloud SDK.
- **Shared context:** both load `CLAUDE.md` at runtime and inject it into the
  system prompt, plus a role-specific suffix — same file, different role.
- **Planner:** query → JSON list of subtasks `[{"task","agent"}]`.
- **Writer:** query + subtask results → final markdown answer.
- **Note:** Planner and Writer call the *same* local model as the generator —
  only the prompt differs. A smaller model produces less reliable JSON than a
  frontier model, so the Planner has a non-JSON fallback (§10); a larger local
  model (14B) improves planning/synthesis quality at no extra cost.

### 2.5 Local Model (llama.cpp)
- **Tech:** `llama.cpp`'s `llama-server` with the **Vulkan** backend, serving an
  OpenAI-compatible HTTP API on `:8081`.
- **Runs on the host — the one component NOT containerized, and why.** Every
  other service is a Docker Compose container; the local LLM is the deliberate
  exception because **Docker on Windows cannot pass an AMD GPU into a container.**
  GPU access in WSL2 containers works for NVIDIA/CUDA but not for this AMD
  RX 9070 XT: ROCm has no WSL2 support for RDNA4, and Vulkan compute isn't
  available to containers there. A containerized llama.cpp would fall back to
  **CPU-only — slow** (single-digit tokens/sec for a 14B model). Running
  `llama-server` natively lets its Vulkan backend use the GPU. The Dockerized
  backend reaches it via `http://host.docker.internal:8081/v1`. *(On an NVIDIA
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
- **Default model:** `Qwen2.5-14B-Instruct` (GGUF, `Q4_K_M`, ~9 GB) — a 14B
  instruct model that fits the 16 GB VRAM and reasons well enough to plan and
  synthesize, not just generate. Swap via the `llama-server -m` flag.
- **Responsibility:** serve all three roles (Planner, Generator, Writer). Subtask
  requests are dispatched **concurrently** via `asyncio.gather`, but with the
  default single-slot `llama-server` they **decode serially on the GPU** — there is
  one model instance and one compute stream, so `gather` overlaps the request *I/O*,
  not the token generation. Fan-out wall-clock is therefore roughly the **sum** of
  the subtasks, not the slowest. True parallel decode needs llama.cpp **continuous
  batching** — multiple slots via `llama-server --parallel N` — which trades VRAM
  and per-stream throughput per slot. We keep one slot and accept the serial
  fan-out; the win from decompose → fan-out is answer *quality*, not latency.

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
     a. Planner (local LLM) reads CLAUDE.md → returns subtasks JSON
     b. asyncio.gather → subtask requests dispatched concurrently, but the single
        llama.cpp slot decodes them serially on the GPU (§2.5)
     c. Writer (local LLM) reads CLAUDE.md → synthesizes final answer
4. DB layer persists: user turn, agent_run (plan+answer), assistant turn
5. FastAPI returns {plan, answer, session_id}
6. Browser renders plan + answer, stores session_id
```

**Latency note:** every step runs on the local GPU, which serves one request at a
time. 3a, 3b, and 3c are effectively **sequential on the GPU**: 3b dispatches the
subtasks concurrently, but the single-slot server decodes them one after another
(§2.5). So total latency ≈ the **sum** of tokens generated across plan + every
subtask + write — adding subtasks adds wall-clock, it does not hide behind
parallelism. Multi-slot continuous batching (§2.5) is the lever if the fan-out
needs to actually overlap.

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
committed; `.env` is gitignored and a `.env.example` documents the keys. (There
are no cloud credentials — the stack is fully local.)

| Variable | Used by | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | backend | `postgresql://admin:secret@db:5432/aiapp` |
| `LLM_BASE_URL` | backend | `http://host.docker.internal:8081/v1` (host llama.cpp) |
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
| llama.cpp (host) | — | 8081 | backend via `host.docker.internal` (+ curl debug) |
| postgres | 5432 | 5432 | backend, pgAdmin |
| pgadmin | 80 | 5050 | browser (operator) |

These host ports are the **committed defaults** — they're collision-free, so a
fresh clone runs with no changes. Note that **llama.cpp uses 8081, not its native
8080**, deliberately: the frontend already publishes on 8080, and both bind a host
port, so they'd otherwise clash. Every host port is overridable via `.env`
(`FRONTEND_PORT`, `BACKEND_PORT`, `POSTGRES_PORT`, `PGADMIN_PORT`) or, for the LLM,
`LLM_BASE_URL`.

> **This developer's machine** overrides `FRONTEND_PORT=8090` and
> `POSTGRES_PORT=5433` in its `.env` because a native Apache (8080) and a native
> Postgres (5432) already occupy those defaults. The container-internal ports are
> unchanged, so nothing else moves. On a clean machine you need no overrides.

In production you'd drop most host port mappings and keep only the frontend +
backend public.

**Reaching it from another device on the LAN.** The host ports bind to `0.0.0.0`,
so other devices on the same network can connect using the host's **LAN IP**
(`http://<LAN-IP>:<FRONTEND_PORT>`) rather than `localhost`. The frontend derives
its backend URL from `location.hostname`, so loading via the LAN IP routes API
calls to the same host with no config — but the **backend port must be reachable
too**, which means opening both ports in the host firewall. See the *Reaching it
from your phone* section in the [README](README.md) for the full walkthrough.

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
│   │   ├── orchestrator.py    ← chains the roles
│   │   ├── planner.py         ← Planner agent (local LLM)
│   │   ├── writer.py          ← Writer agent (local LLM)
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
| 4 | `agents/llm_client.py` (prereq: local LLM server reachable) | ✅ done | 3 probe tests pass against live llama.cpp on the GPU |
| 5 | `CLAUDE.md` | ✅ done | agent persona + rules written |
| 6 | `agents/planner.py`, `agents/writer.py` | ✅ done | 16 tests pass (14 unit + 2 live probes); each returns sane output standalone via the local LLM |
| 7 | `agents/orchestrator.py` | ✅ done | 6 tests pass (5 unit + 1 live); a script runs full plan→generate→write |
| 8 | `backend/main.py` + `Dockerfile` | ✅ done | 7 endpoint tests pass; `POST /chat` verified end-to-end in Docker (DB + host LLM) |
| 9 | `frontend/` | ✅ done | browser round-trips a query end-to-end; chat switcher + auto-titles; ad-blocker-resilient |

---

## 9. Key Design Decisions

- **Why fully local (no Claude / no cloud)?** Zero per-query cost, complete
  privacy (nothing leaves the machine), and it works offline. The tradeoff is
  lower reasoning quality than a frontier model — mitigated by a capable local
  model (14B) and a Planner JSON fallback. Because the client is
  OpenAI-compatible, a cloud model *could* be reintroduced later by changing
  `LLM_BASE_URL` alone, if higher quality is ever worth a per-token cost.
- **Why one model in multiple roles?** Simplicity and cost: the same llama.cpp
  server plans, generates, and synthesizes via role-specific prompts. The
  decompose → fan-out → synthesize pattern improves output even on a single model.
- **Why `CLAUDE.md` at runtime, not hardcoded prompts?** Single source of truth
  for agent behavior; editable without code changes; mounted as a volume so the
  container picks up edits on restart. (The filename is also the convention the
  Claude Code coding agent reads — it serves both purposes.)
- **Why orchestrator separate from FastAPI?** Lets the whole agent pipeline be
  unit-tested as plain Python, no HTTP/ASGI scaffolding.
- **Why asyncpg pool over an ORM?** Thin, async-native, low overhead; the schema
  is small enough not to need an ORM.
- **Why llama.cpp (not vLLM)?** vLLM is CUDA-only and this machine has an AMD
  RX 9070 XT; llama.cpp's Vulkan backend uses that GPU reliably on Windows.
  Because it runs on the host (Docker GPU passthrough isn't viable for AMD on
  Windows), the backend reaches it via `host.docker.internal`.
- **Why the `openai` library (not raw HTTP)?** llama.cpp exposes an
  OpenAI-compatible API, so the `openai` library is a thin, well-tested client —
  pointed at a local URL with a dummy key. No OpenAI account, no cost.

---

## 10. Failure Modes & Handling

| Failure | Detection | Response |
|---------|-----------|----------|
| llama.cpp server not running / model loading | connection refused | backend retries with backoff; `/health` reports degraded |
| Local LLM error / timeout | client exception | surface a clean error to the UI; log; do not persist a partial run |
| Planner returns non-JSON | `json.loads` raises | fallback: treat the whole query as a single subtask |
| Postgres unavailable at boot | pool creation fails | backend `depends_on` + retry loop in lifespan startup |
| GPU / Vulkan unavailable | llama.cpp logs no Vulkan device, runs on CPU (slow) | use a smaller / more-quantized GGUF, or accept CPU speeds for dev |

---

## 11. Future Extensions

- **Streaming:** `stream=True` on the local model, `StreamingResponse` from
  FastAPI, incremental render in the UI.
- **More agents:** Researcher, Critic, Router — add a file in `agents/` and a role
  block in `CLAUDE.md`.
- **Auth:** put the backend behind an API key or session auth before exposing.
- **Observability:** structured logs + per-agent timing into `agent_runs`.
- **Hybrid / model routing (optional):** reintroduce a cloud model (e.g. Claude)
  for hard subtasks via `LLM_BASE_URL`, or a Router agent that picks per subtask
  by difficulty — at the cost of per-token billing and data leaving the machine.
```