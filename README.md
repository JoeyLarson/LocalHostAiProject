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

**All build-order layers (1–9) are in place** and the app round-trips a query
end-to-end (browser → backend → local model → Postgres): the database layer
(`db` + `pgadmin`), the local-LLM client, the Planner/Writer agents, the
orchestrator, the **FastAPI backend**, and the **browser frontend** (chat UI with
a past-chat switcher and auto-generated titles). The local llama.cpp server runs
on the host — see the build order in
[ARCHITECTURE.md](ARCHITECTURE.md#8-build-order-agentic-coding).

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
| llama.cpp (host) | <http://localhost:8081> |
| pgAdmin | <http://localhost:5050> |

> **Ports.** The committed defaults above work out of the box on a clean machine
> and don't collide. Note that **llama.cpp runs on 8081, not its native 8080**, on
> purpose — the frontend already uses 8080, and the two would otherwise clash on
> the host. Every port is overridable in `.env` (`FRONTEND_PORT`, `BACKEND_PORT`,
> `POSTGRES_PORT`, `PGADMIN_PORT`, `LLM_BASE_URL`).
>
> _This developer's machine_ overrides two of them in its own `.env` —
> `FRONTEND_PORT=8090` and `POSTGRES_PORT=5433` — because a native Apache and a
> native Postgres already hold 8080 and 5432 here. A clean machine needs no
> overrides; if you hit a "port is already allocated" error, set that variable in
> your `.env`.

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

## Running the local AI (start / stop)

The model lives in GPU VRAM only while `llama-server` is running. "Start" loads it;
"stop" frees the VRAM. Two helper scripts and a VS Code task wrap this.

**One-time setup:**
1. Download the llama.cpp **Vulkan** Windows build and unzip it
   (e.g. to `G:\llamacpp`) — <https://github.com/ggml-org/llama.cpp/releases>
   (asset `llama-*-bin-win-vulkan-x64.zip`).
2. Download a GGUF instruct model (the default is `Qwen2.5-14B-Instruct-Q4_K_M`)
   into that folder's `models/` subdirectory.
3. Tell the scripts where those are — either **edit the paths** at the top of
   [`scripts/start-ai.ps1`](scripts/start-ai.ps1), or set environment variables:
   ```powershell
   setx LLAMA_SERVER "C:\path\to\llama-server.exe"
   setx LLAMA_MODEL  "C:\path\to\model.gguf"
   # optional: setx LLM_PORT 8081   (must match LLM_BASE_URL in .env)
   ```
   (`setx` affects new terminals — reopen VS Code afterward.)

**Start / stop — two ways:**

- **VS Code task (recommended):** `Ctrl+Shift+P` → **"Run Task"** → **Start AI**
  or **Stop AI**. The shared config lives in `.vscode/tasks.json` (committed), so
  anyone who clones the repo gets the same tasks.
- **Terminal:** `.\scripts\start-ai.ps1` / `.\scripts\stop-ai.ps1`

Once started, the model's built-in chat UI is at <http://localhost:8081> and its
OpenAI-compatible API at <http://localhost:8081/v1>.

> *Want a clickable button instead of the Run Task menu?* Install the
> **`actboy168.tasks`** VS Code extension — it surfaces tasks as status-bar
> buttons.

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
