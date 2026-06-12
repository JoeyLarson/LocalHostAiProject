# CLAUDE.md — LocalHostAiProject

This file is read in two contexts:
1. **Claude Code (agentic coding):** loaded automatically each session to brief the coding agent on project structure, conventions, and build order.
2. **Runtime agents (Planner, Writer):** injected as the base system prompt at the start of every orchestrator invocation, before a role-specific suffix is appended.

---

## Project Overview

**LocalHostAiProject** is a locally-hosted, full-stack AI application.

- A browser UI talks to a **FastAPI** backend over HTTP.
- The backend orchestrates a **local llama.cpp model server** acting as Planner, Generator, and Writer.
- State is persisted in **PostgreSQL** (managed via pgAdmin).
- Most services run in **Docker Compose**; the llama.cpp server runs natively on the host (for GPU access).

**Fully local — one model, multiple roles (the core design):**
- A single local llama.cpp model (GPU via Vulkan; default `Qwen2.5-14B-Instruct` GGUF — swappable for any instruct/chat GGUF, since the backend never hardcodes the model) plays every role — Planner, Generator, Writer — via role-specific prompts.
- **No cloud, no API keys, no per-query cost, nothing leaves the machine.**

Repo: https://github.com/JoeyLarson/LocalHostAiProject.git  
Status: greenfield; DB layer (build-order layers 1–3) implemented.

---

## Stack

| Layer | Technology |
|-------|-----------|
| Frontend | Plain HTML + vanilla JS, served by nginx |
| Backend | Python 3.11, FastAPI, Uvicorn, Pydantic |
| Agents | the local model via `llm_client.py` — no cloud SDK |
| Local LLM | llama.cpp `llama-server` (Vulkan) on host; default model `Qwen2.5-14B-Instruct` (GGUF Q4_K_M) — any instruct GGUF works |
| LLM client | `openai` Python library pointed at `LLM_BASE_URL` (`http://host.docker.internal:8081/v1`) |
| Database | PostgreSQL 16, `asyncpg` connection pool |
| DB admin | pgAdmin 4 |
| Orchestration | Docker Compose |

---

## Repository Layout

```
LocalHostAiProject/
├── CLAUDE.md                      ← this file
├── ARCHITECTURE.md
├── README.md
├── docker-compose.yml
├── .env.example
├── .gitignore
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py                    ← FastAPI app + routes
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── orchestrator.py        ← chains agents
│   │   ├── planner.py             ← Planner agent (local LLM)
│   │   ├── writer.py              ← Writer agent (local LLM)
│   │   └── llm_client.py          ← local model calls (llama.cpp)
│   └── db/
│       ├── init.sql               ← schema (mounted into postgres container)
│       └── models.py              ← asyncpg pool + queries
└── frontend/
    ├── Dockerfile                 ← nginx static serve
    ├── index.html
    └── app.js
```

---

## Environment & Running

**Platform: Windows only.** This project supports Windows 10/11 and is not
supported on Linux or macOS — the model-server tooling (`scripts/*.ps1`, the VS
Code tasks) and the setup/LAN/firewall instructions are Windows-specific.

**Start all services:**
```bash
cp .env.example .env   # fill in secrets
docker compose up
```
The llama.cpp server is **not** part of Compose — start `llama-server` natively
on the host so it can use the GPU (see ARCHITECTURE.md §2.5).

**Service URLs (local, default ports):** all overridable in `.env`. llama.cpp uses
8081 (not its native 8080) so it doesn't collide with the frontend on 8080. _This
machine_ overrides `FRONTEND_PORT=8090` and `POSTGRES_PORT=5433` (a native Apache
and Postgres hold 8080/5432); a clean machine needs no overrides.
- Frontend: http://localhost:8080
- Backend API: http://localhost:3000
- llama.cpp (host): http://localhost:8081
- pgAdmin: http://localhost:5050

**Health check:**
```bash
curl http://localhost:3000/health
```

**Run backend locally (outside Docker) for development:**
```bash
cd backend
pip install -r requirements.txt
uvicorn main:app --reload --port 3000
```

---

## Build Order

Build and verify each layer before starting the next. See ARCHITECTURE.md §8 for the full table.

1. `docker-compose.yml` + `.env.example` + `.gitignore` — `docker compose up` starts postgres/pgadmin
2. `db/init.sql` — pgAdmin shows all three tables (`sessions`, `conversations`, `agent_runs`)
3. `db/models.py` — a standalone script can insert and read a row
4. `agents/llm_client.py` — curl/script gets a completion from the local llama.cpp server (prereq: `llama-server` running on host)
5. **`CLAUDE.md`** — agent persona and rules written (this file)
6. `agents/planner.py`, `agents/writer.py` — each returns sane output standalone
7. `agents/orchestrator.py` — a standalone script runs full plan → generate → write
8. `backend/main.py` + `Dockerfile` — `POST /chat` works end-to-end
9. `frontend/` — browser round-trips a query

---

## Coding Conventions

- **Python:** 3.11+. Use `async`/`await` throughout the backend — no blocking I/O on the event loop.
- **Pydantic:** use for all FastAPI request/response models.
- **asyncpg:** use the connection pool from `db/models.py`; do not open raw connections elsewhere.
- **LLM client:** always use the `openai` library pointed at `LLM_BASE_URL`. Never hardcode the host/port.
- **No ORM:** raw SQL via asyncpg only. Schema lives in `db/init.sql`.
- **Config:** all secrets and URLs via environment variables. Never hardcode credentials. Follow `.env.example`.
- **Agents:** both Planner and Writer load this file at runtime and inject it as the base system prompt. Keep agent logic in `agents/`; keep HTTP in `main.py`.
- **Orchestrator:** must be testable as plain Python with no HTTP/ASGI setup.
- **Docker:** containers refer to each other by service name (`db`, `backend`) — never `localhost`. The Postgres service is named `db` in `docker-compose.yml`. The llama.cpp server runs on the host, reached via `host.docker.internal`.
- **Error handling:** local-LLM errors (connection refused, timeouts) must be caught and surfaced cleanly; never persist a partial agent run.

---

## Key API Contracts

**POST /chat**
```json
// Request
{ "message": "string", "session_id": "string (optional)" }

// Response
{ "plan": [...], "answer": "string", "session_id": "string" }
```

**GET /history/{session_id}**  
Returns stored conversation turns for a session.

**GET /health**  
Returns liveness status; checks DB + LLM server reachability.

---

## Data Model (summary)

```sql
sessions      (id UUID PK, title, created_at, updated_at)
conversations (id, session_id UUID→sessions, role, content, created_at)
agent_runs    (id, session_id UUID→sessions, user_query, plan JSONB,
               subtask_io JSONB, answer, error, duration_ms, created_at)
```

`sessions` is the parent table: both `conversations.session_id` and
`agent_runs.session_id` are `UUID` foreign keys referencing `sessions(id)` with
`ON DELETE CASCADE`. **A `sessions` row must exist before** inserting any
conversation or agent_run for that session. The canonical schema lives in
[`backend/db/init.sql`](backend/db/init.sql) — treat it as the source of truth.

Index on `conversations(session_id, id)`; history is ordered by `id` (the
monotonic insertion sequence), not `created_at`.

---

## Agent Behavior (runtime system prompt content)

> The following applies when this file is loaded by the Planner or Writer agent at runtime.

You are an AI agent inside LocalHostAiProject, a locally-hosted AI orchestration system.

**Your role is determined by a suffix appended after this file.** Read that suffix carefully — it defines whether you are the Planner or Writer for this invocation.

**Planner behavior:**
- Input: a user query string.
- Output: a JSON array of subtasks, each `{"task": "...", "agent": "local"}`.
- Be concise and specific. Each subtask should be independently executable by the local model.
- Return only valid JSON. No prose before or after.

**Writer behavior:**
- Input: the original user query + the results of each subtask.
- Output: a final markdown answer synthesizing all subtask results.
- Be accurate. Do not invent information not present in the subtask results.
- Format clearly for rendering in a browser UI.

**Both agents:**
- Do not make assumptions about data outside what is provided in context.
- Do not call external APIs or services — you have no tool access at runtime.
- If the input is malformed or insufficient, return a clear error message rather than guessing.

---

## What NOT to Do

- Do not add an ORM — asyncpg + raw SQL is intentional.
- Do not use `localhost` in Docker networking — use service names.
- Do not hardcode model names or API URLs — use environment variables.
- Do not commit `.env` — only `.env.example`.
- Do not add synchronous blocking calls inside async FastAPI route handlers.
- Do not merge partial or failed agent runs into the database.
