# LocalHostAiProject

A **fully local**, full-stack AI application. A browser UI talks to a **FastAPI**
backend that orchestrates a single **local llama.cpp model server** acting as
Planner, Generator, and Writer, persisting state in **PostgreSQL** (managed via
**pgAdmin**). Most services run in Docker Compose; the llama.cpp server runs
natively on the host so it can use the GPU.

**One local model, multiple roles:** the same model (GPU via Vulkan; default
`Qwen2.5-14B-Instruct`) plans a query, generates the subtask results, and writes
the final answer. The model is **swappable** — any instruct/chat GGUF works, since
the backend talks to it over an OpenAI-compatible API and never hardcodes the
model (see [Swapping the model](#swapping-the-model)). **No cloud, no API keys, no
per-query cost — nothing leaves the machine.**

## Features

- **One local model, three roles** — a single GGUF model plans the query, runs
  each subtask, and writes the final answer (plan → generate → write).
- **Live pipeline view** — the plan, each subtask's running/done state, and the
  answer all stream into the UI token-by-token over NDJSON.
- **Simple-query fast path** — single-intent questions skip planning/fan-out and
  are answered in **one** model call, cutting the warm latency.
- **Conversational memory** — prior turns are fed back to the agents, so
  follow-ups like *"how many moons does it have?"* resolve against earlier turns.
- **Auto-generated chat titles** — an instant placeholder appears immediately and
  is upgraded to a concise, model-written title in the background.
- **Run inspector** — open any answer to see its plan, per-subtask input/output,
  and timing.
- **Six themes + three color-blind-safe palettes** (deuteranopia, protanopia,
  tritanopia — dark *and* light), with the choice persisted across sessions.
- **Markdown answers** with syntax-friendly code blocks and per-block copy.
- **Polished, accessible UX** — keyboard focus rings, ARIA live regions,
  `prefers-reduced-motion` support, a responsive/mobile layout, loading
  skeletons, and retry-on-failure.

## Requirements

> **Windows only.** This project supports **Windows 10/11** and is not supported on
> Linux or macOS. The model-server tooling — the [`scripts/start-ai.ps1`](scripts/start-ai.ps1)
> / [`stop-ai.ps1`](scripts/stop-ai.ps1) helpers, the VS Code tasks, and the setup
> instructions below — is PowerShell/Windows-specific, and the LAN and firewall
> steps assume Windows. Run it on Windows.

- **Windows 10 or 11**
- **Docker Desktop** (with the WSL2 backend) — runs Postgres, pgAdmin, the backend, and the frontend
- **llama.cpp `llama-server`** (Vulkan Windows build) running natively on the host for GPU access
- A **GGUF instruct model** (default `Qwen2.5-14B-Instruct-Q4_K_M`)
- A **GPU with enough VRAM** for the chosen model (~9 GB for the 14B default)

## Status

**All build-order layers (1–9) are in place** and the app round-trips a query
end-to-end (browser → backend → local model → Postgres): the database layer
(`db` + `pgadmin`), the local-LLM client, the Planner/Writer agents, the
orchestrator (with a single-call fast path for simple queries), the **FastAPI
backend**, and the **browser frontend** (streaming chat UI, run inspector,
theming, a past-chat switcher, and model-written titles). The local llama.cpp
server runs on the host — see the build order in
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

## Reaching it from your phone (or another device on your Wi-Fi)

The URLs above use `localhost`, which always means *the device the browser is
running on* — so typing `localhost:8080` on your phone asks the **phone** for a
server it isn't running, and the connection is refused. To reach the app from
another device on the same network, use your host machine's **LAN IP** instead.

1. **Find the host's LAN IP.** On Windows run `ipconfig` and look for the
   `IPv4 Address` on your active Wi-Fi/Ethernet adapter — it looks like
   `192.168.x.x` or `10.0.x.x`. Ignore `127.0.0.1` and any Docker/WSL virtual
   adapter (those are usually `172.x.x.x`).
2. **Browse to it from the phone:** `http://<LAN-IP>:<FRONTEND_PORT>` — e.g.
   `http://192.168.1.42:8080` (or `:8090` on a machine that overrides
   `FRONTEND_PORT`). Use **`http`**, not `https`, and the **IP**, not `localhost`.
3. **Open the Windows Firewall** for the frontend **and** backend ports. The page
   loads from the frontend port, but the browser then calls the backend directly
   (the frontend derives the API URL from the hostname you loaded it with), so
   **both** ports must be reachable. In an **Administrator** PowerShell:

   ```powershell
   New-NetFirewallRule -DisplayName "LocalHostAi frontend" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Private
   New-NetFirewallRule -DisplayName "LocalHostAi backend"  -Direction Inbound -Protocol TCP -LocalPort 3000 -Action Allow -Profile Private
   ```

   Match `LocalPort` to your actual `FRONTEND_PORT` / `BACKEND_PORT`. The rules are
   scoped to the **Private** profile (trusted home networks) on purpose — make sure
   Windows has the network set to *Private*, not *Public*, or the rule won't apply.

**Checklist if it still refuses to connect:** phone is on the **same Wi-Fi**;
the network is marked **Private**; the router doesn't have "AP/client isolation"
(common on guest networks); and you're using the IP, not `localhost`. Note the
LAN IP is often DHCP-assigned and can change on reboot — re-check with `ipconfig`,
or set a DHCP reservation for a stable address.

> **LAN-only by design.** This works for devices on your local network, not over
> cellular or from outside the house — which is the point of an all-local build:
> the model and your data never leave the machine. Exposing it to the public
> internet would need a tunnel (Tailscale, ngrok) or port-forwarding, which is
> **not recommended** for a local LLM.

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
2. Download a GGUF **instruct/chat** model (the default is
   `Qwen2.5-14B-Instruct-Q4_K_M`) into that folder's `models/` subdirectory. Any
   instruct GGUF works — see [Swapping the model](#swapping-the-model) for how to
   pick one and what changes.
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

## Swapping the model

`Qwen2.5-14B-Instruct` is the **default, not a hard dependency.** The backend
reaches the model over llama.cpp's OpenAI-compatible API and never names a
specific model — `LLM_MODEL` is a throwaway string that `llama-server` ignores
(it serves whatever GGUF it was launched with). So switching models means changing
**one thing**: the GGUF that `llama-server` loads.

**How:** point `LLAMA_MODEL` (or the path in [`scripts/start-ai.ps1`](scripts/start-ai.ps1))
at a different `.gguf` and restart the AI. No backend, `.env`, or Docker change is
needed; the model's chat template is read from the GGUF and applied automatically.

**Requirement:** it must be an **instruct/chat** model. A base/completion GGUF has
no chat template and won't follow the Planner/Writer instructions.

**What changes when you swap:**

| Factor | Effect |
|--------|--------|
| Size / quantization | Drives VRAM. ~7B Q4 ≈ 5 GB; 14B Q4 ≈ 9 GB; 32B Q4 ≈ 20 GB+. Too big spills to CPU and slows down. |
| Model capability | A smaller model gives weaker plans and answers — but the pipeline degrades gracefully (the Planner falls back to a single subtask if a model can't produce clean JSON). |
| Context window | Prior conversation turns are fed to the Planner; a small-context model truncates long chats. Match `llama-server -c` to the model's trained context. |

**Suggested picks:** lighter/faster — `Qwen2.5-7B-Instruct` or `Llama-3.1-8B-Instruct`
(Q4_K_M, ~5 GB); higher quality — `Qwen2.5-32B-Instruct` (Q4, ~20 GB). After
swapping, confirm it loaded with `curl http://localhost:8081/v1/models`.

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
