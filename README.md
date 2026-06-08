# LocalHostAiProject

A **fully local**, full-stack AI application. A browser UI talks to a **FastAPI**
backend that orchestrates a single **local llama.cpp model server** acting as
Planner, Generator, and Writer, persisting state in **PostgreSQL** (managed via
**pgAdmin**). Most services run in Docker Compose; the llama.cpp server runs
natively on the host so it can use the GPU.

**One local model, multiple roles:** the same model (GPU via Vulkan;
`Qwen2.5-14B-Instruct`) plans a query, generates the subtask results, and writes
the final answer. **No cloud, no API keys, no per-query cost — nothing leaves the
machine.**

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

> Frontend and backend come online in later build layers.

## Why the LLM server isn't in Docker

This project is **containerized by design** — every component is a Docker Compose
service so the stack is reproducible and easy to scale — with **one deliberate
exception: the llama.cpp server runs natively on the host.**

The reason is hardware: this machine has an **AMD Radeon RX 9070 XT**, and
**Docker on Windows can't pass an AMD GPU into a container.** GPU access inside
WSL2 containers works for NVIDIA (CUDA) but not for this AMD card (no ROCm WSL2
support for RDNA4; no Vulkan compute for containers). A containerized llama.cpp
would run **CPU-only and slow**. Running `llama-server` natively lets its Vulkan
backend use the GPU.

The backend (in Docker) reaches it via `host.docker.internal`. Because the URL is
just the `LLM_BASE_URL` env var, the design stays portable: on an NVIDIA host the
LLM can become a normal GPU container with a one-line change. See
[ARCHITECTURE.md §2.5](ARCHITECTURE.md).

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
