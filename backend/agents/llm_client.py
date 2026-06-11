"""
agents/llm_client.py — thin async client for the local llama.cpp server.

llama.cpp's `llama-server` exposes an OpenAI-compatible API, so we use the
`openai` library purely as a local HTTP client. **This does NOT call OpenAI** —
`base_url` points at the local server (`LLM_BASE_URL`) and `api_key` is a
throwaway. Per project conventions: async throughout; config via env
(`LLM_BASE_URL`, `LLM_MODEL`); never hardcode the host/port.

The server runs natively on the host (for GPU access). From the backend
container it is reached via `http://host.docker.internal:<port>/v1`.
"""

from __future__ import annotations

import os
from typing import Optional

from openai import AsyncOpenAI

_client: Optional[AsyncOpenAI] = None


def _base_url() -> str:
    url = os.environ.get("LLM_BASE_URL")
    if not url:
        raise RuntimeError(
            "LLM_BASE_URL is not set "
            "(e.g. http://host.docker.internal:8081/v1 from a container, "
            "or http://localhost:8081/v1 from the host)."
        )
    return url


def _model() -> str:
    # llama.cpp serves whatever model it was launched with and ignores this
    # field, but the OpenAI client requires a model name.
    return os.environ.get("LLM_MODEL", "local")


def get_client() -> AsyncOpenAI:
    """Return the shared AsyncOpenAI client pointed at the local server."""
    global _client
    if _client is None:
        _client = AsyncOpenAI(base_url=_base_url(), api_key="not-needed")
    return _client


async def close() -> None:
    """Close the shared client, if open."""
    global _client
    if _client is not None:
        await _client.close()
        _client = None


async def health() -> bool:
    """True if the local server answers a models-list request."""
    try:
        await get_client().models.list()
        return True
    except Exception:
        return False


def _messages(prompt: str, system: Optional[str]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return messages


async def generate(
    prompt: str,
    *,
    system: Optional[str] = None,
    max_tokens: int = 512,
    temperature: float = 0.2,
) -> str:
    """Run one subtask through the local model and return its text output."""
    resp = await get_client().chat.completions.create(
        model=_model(),
        messages=_messages(prompt, system),
        max_tokens=max_tokens,
        temperature=temperature,
    )
    return resp.choices[0].message.content or ""


async def generate_stream(
    prompt: str,
    *,
    system: Optional[str] = None,
    max_tokens: int = 512,
    temperature: float = 0.2,
):
    """Stream a completion token-by-token, yielding text deltas as they arrive."""
    stream = await get_client().chat.completions.create(
        model=_model(),
        messages=_messages(prompt, system),
        max_tokens=max_tokens,
        temperature=temperature,
        stream=True,
    )
    async for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta
