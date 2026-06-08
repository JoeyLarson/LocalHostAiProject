# LocalHostAiProject

A locally-hosted, full-stack AI application. A browser UI talks to a **FastAPI**
backend that orchestrates two **Claude agents** (Planner, Writer) for reasoning
and a **local llama.cpp model server** for bulk generation, persisting state in
**PostgreSQL** (managed via **pgAdmin**). Most services run in Docker Compose;
the llama.cpp server runs natively on the host so it can use the GPU.

**Two-tier inference is the core idea:** Claude (cloud) decides *what* to do;
llama.cpp (local GPU via Vulkan) does the *volume* work cheaply and privately.
The only paid/cloud dependency is the Anthropic API.

## Status

Greenfield. **Stage 1** is in place: the database layer (`db` + `pgadmin`).
The backend, agents, and frontend are built in later layers (the local llama.cpp
server runs on the host) — see
the build order in [ARCHITECTURE.md](ARCHITECTURE.md#8-build-order-agentic-coding).

## Quickstart

```bash
cp .env.example .env     # fill in real secrets (.env is gitignored)
docker compose up -d     # starts postgres + pgadmin
```

Then open pgAdmin at <http://localhost:5050> and confirm the `sessions`,
`conversations`, and `agent_runs` tables exist (created by
[`backend/db/init.sql`](backend/db/init.sql)).

Useful Compose commands:

```bash
docker compose logs -f db   # watch postgres
docker compose down         # stop (keeps data)
docker compose down -v      # stop + WIPE data (re-runs init.sql next time)
```

## Service URLs (local)

| Service | URL |
|---------|-----|
| Frontend | <http://localhost:8080> |
| Backend API | <http://localhost:3000> |
| llama.cpp (host) | <http://localhost:8080> |
| pgAdmin | <http://localhost:5050> |

> Frontend and backend come online in later build layers. The llama.cpp server
> runs natively on the host (not in Compose) so it can use the GPU.

## Documentation

- **[ARCHITECTURE.md](ARCHITECTURE.md)** — system design, components, request
  lifecycle, data model, configuration, failure modes, and build order.
- **[CLAUDE.md](CLAUDE.md)** — instructions for the coding agent *and* the
  runtime system prompt for the Planner/Writer agents. The single source of
  truth for conventions and agent behavior.

## Configuration

All config flows through environment variables (12-factor). Copy
[`.env.example`](.env.example) to `.env` and fill in real values. `.env` is
gitignored — never commit real secrets; the committed `.env.example` documents
the keys with safe placeholders.
