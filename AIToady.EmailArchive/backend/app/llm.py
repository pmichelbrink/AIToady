"""Talk to every local LLM host: Ollama (native API) and OpenAI-compatible servers
(LM Studio, llama.cpp, Jan, ...).

Model IDs are "<provider name>::<model name>", e.g. "Ollama::gemma4:12b".
Ollama uses its native API because the OpenAI-compatible endpoint cannot set the context
size, and the default context silently truncates retrieved emails.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass

import httpx

from .config import Provider

log = logging.getLogger(__name__)

_EMBED_HINTS = ("embed", "bge-", "bge_", "e5-", "minilm", "gte-", "nomic-bert", "arctic-embed")


class LLMError(RuntimeError):
    pass


# Real email text (links, numbers, encoded names) averages about 2.3 characters per token, much
# less than ordinary prose. Prompts get under half the context window: the rest is for the
# model's reasoning and reply, and Ollama silently drops the start of prompts that are too long
# for some models (gpt-oss) or rejects them (gemma).
CHARS_PER_TOKEN = 2.5
PROMPT_SHARE = 0.45


def prompt_char_budget(num_ctx: int) -> int:
    """How many characters of prompt (instructions + emails) fit safely in a context window."""
    return int(num_ctx * PROMPT_SHARE * CHARS_PER_TOKEN)


def is_context_overflow(error: Exception) -> bool:
    text = str(error).lower()
    return any(s in text for s in ("context", "exceed", "too long", "too many tokens"))


@dataclass
class ModelInfo:
    id: str
    provider: str
    name: str
    kind: str  # "chat" or "embedding"
    size: int | None = None
    details: str = ""


def _looks_like_embedding(name: str) -> bool:
    lowered = name.lower()
    return any(hint in lowered for hint in _EMBED_HINTS)


def document_prefix(model_id: str) -> str:
    return "search_document: " if "nomic" in model_id.lower() else ""


def query_text(model_id: str, question: str) -> str:
    """Some embedding models are trained with task prefixes for queries."""
    lowered = model_id.lower()
    if "nomic" in lowered:
        return f"search_query: {question}"
    if "qwen3-embedding" in lowered or "qwen3_embedding" in lowered:
        return ("Instruct: Given a question about an email archive, retrieve emails that answer it\n"
                f"Query: {question}")
    return question


class LlmHub:
    def __init__(self, providers: tuple[Provider, ...], timeout: float):
        self.providers = {p.name: p for p in providers}
        self.timeout = timeout
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0))
        self._capabilities: dict[tuple[str, str], list[str]] = {}

    async def close(self) -> None:
        await self._client.aclose()

    def _split(self, model_id: str) -> tuple[Provider, str]:
        provider_name, sep, name = model_id.partition("::")
        provider = self.providers.get(provider_name)
        if not sep or provider is None or not name:
            raise LLMError(f"Unknown model '{model_id}'.")
        return provider, name

    # Discovery ---------------------------------------------------------------------------------
    async def list_models(self) -> dict:
        results = await asyncio.gather(*(self._list_provider(p) for p in self.providers.values()))
        models: list[ModelInfo] = []
        status = []
        for provider, (found, error) in zip(self.providers.values(), results):
            models.extend(found)
            status.append({"name": provider.name, "type": provider.type, "url": provider.url,
                           "available": error is None, "error": error, "models": len(found)})
        return {"models": [asdict(m) for m in models], "providers": status}

    async def _list_provider(self, provider: Provider) -> tuple[list[ModelInfo], str | None]:
        try:
            if provider.type == "ollama":
                return await self._list_ollama(provider), None
            return await self._list_openai(provider), None
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return [], f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__

    async def _list_ollama(self, provider: Provider) -> list[ModelInfo]:
        response = await self._client.get(f"{provider.url}/api/tags", timeout=3.0)
        response.raise_for_status()
        models = []
        for m in response.json().get("models", []):
            name = m.get("name") or m.get("model")
            caps = await self._ollama_capabilities(provider, name, m.get("digest", ""))
            is_embed = "embedding" in caps if caps else _looks_like_embedding(name)
            details = m.get("details") or {}
            models.append(ModelInfo(f"{provider.name}::{name}", provider.name, name,
                                    "embedding" if is_embed else "chat", m.get("size"),
                                    " ".join(filter(None, [details.get("parameter_size"),
                                                           details.get("quantization_level")]))))
        return models

    async def _ollama_capabilities(self, provider: Provider, name: str, digest: str) -> list[str]:
        cache_key = (provider.name, f"{name}@{digest}" if digest else name)
        if cache_key not in self._capabilities:
            try:
                response = await self._client.post(f"{provider.url}/api/show", json={"model": name},
                                                   timeout=5.0)
                response.raise_for_status()
                self._capabilities[cache_key] = response.json().get("capabilities") or []
            except httpx.HTTPError:
                return []
        return self._capabilities[cache_key]

    async def _list_openai(self, provider: Provider) -> list[ModelInfo]:
        response = await self._client.get(f"{provider.url}/models", timeout=3.0)
        response.raise_for_status()
        return [ModelInfo(f"{provider.name}::{m['id']}", provider.name, m["id"],
                          "embedding" if _looks_like_embedding(m["id"]) else "chat")
                for m in response.json().get("data", [])]

    # Chat --------------------------------------------------------------------------------------
    async def chat_stream(self, model_id: str, messages: list[dict], num_ctx: int, quick: bool = False,
                          max_tokens: int | None = None) -> AsyncIterator[dict]:
        """Yield {"type": "token", "text": ...} and {"type": "thinking"} events.

        quick: keep reasoning short ("low" for gpt-oss, off for other thinking models), for
        mechanical steps such as note-taking. max_tokens caps the reply, including reasoning.
        """
        provider, name = self._split(model_id)
        try:
            if provider.type == "ollama":
                stream = self._chat_ollama(provider, name, messages, num_ctx, quick, max_tokens)
            else:
                stream = self._chat_openai(provider, name, messages, max_tokens)
            async for event in stream:
                yield event
        except httpx.ConnectError as exc:
            raise LLMError(f"Cannot reach {provider.name} at {provider.url}. Is it running?") from exc
        except httpx.TimeoutException as exc:
            raise LLMError(f"{provider.name} timed out. Try a smaller model.") from exc

    async def _ollama_can_think(self, provider: Provider, name: str) -> bool:
        caps = await self._ollama_capabilities(provider, name, "")
        return "thinking" in caps

    async def _chat_ollama(self, provider: Provider, name: str, messages: list[dict], num_ctx: int,
                           quick: bool = False, max_tokens: int | None = None) -> AsyncIterator[dict]:
        options: dict = {"num_ctx": num_ctx}
        if max_tokens:
            options["num_predict"] = max_tokens
        payload = {"model": name, "messages": messages, "stream": True, "keep_alive": "30m", "options": options}
        if quick and await self._ollama_can_think(provider, name):
            # gpt-oss cannot switch reasoning off, only down to "low".
            payload["think"] = "low" if name.startswith("gpt-oss") else False
        async with self._client.stream("POST", f"{provider.url}/api/chat", json=payload) as response:
            if response.status_code != 200:
                body = (await response.aread()).decode("utf-8", "replace")
                raise LLMError(f"{provider.name} returned {response.status_code}: {body[:400]}")
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise LLMError(f"{provider.name}: {data['error']}")
                message = data.get("message") or {}
                if message.get("thinking"):
                    yield {"type": "thinking"}
                if message.get("content"):
                    yield {"type": "token", "text": message["content"]}
                if data.get("done"):
                    return

    async def _chat_openai(self, provider: Provider, name: str, messages: list[dict],
                           max_tokens: int | None = None) -> AsyncIterator[dict]:
        payload: dict = {"model": name, "messages": messages, "stream": True}
        if max_tokens:
            payload["max_tokens"] = max_tokens
        async with self._client.stream("POST", f"{provider.url}/chat/completions", json=payload) as response:
            if response.status_code != 200:
                body = (await response.aread()).decode("utf-8", "replace")
                raise LLMError(f"{provider.name} returned {response.status_code}: {body[:400]}")
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    return
                data = json.loads(chunk)
                for choice in data.get("choices", []):
                    delta = choice.get("delta") or {}
                    if delta.get("reasoning_content") or delta.get("reasoning"):
                        yield {"type": "thinking"}
                    if delta.get("content"):
                        yield {"type": "token", "text": delta["content"]}

    # Embeddings --------------------------------------------------------------------------------
    def _embed_request(self, model_id: str, texts: list[str]) -> tuple[str, dict, Provider]:
        provider, name = self._split(model_id)
        if provider.type == "ollama":
            return (f"{provider.url}/api/embed",
                    {"model": name, "input": texts, "truncate": True, "keep_alive": "30m"}, provider)
        return f"{provider.url}/embeddings", {"model": name, "input": texts}, provider

    @staticmethod
    def _embed_result(provider: Provider, response: httpx.Response) -> list[list[float]]:
        if response.status_code != 200:
            raise LLMError(f"{provider.name} embedding request failed ({response.status_code}): "
                           f"{response.text[:400]}")
        data = response.json()
        if provider.type == "ollama":
            return data["embeddings"]
        return [item["embedding"] for item in sorted(data["data"], key=lambda d: d.get("index", 0))]

    async def embed(self, model_id: str, texts: list[str]) -> list[list[float]]:
        url, payload, provider = self._embed_request(model_id, texts)
        try:
            response = await self._client.post(url, json=payload)
        except httpx.ConnectError as exc:
            raise LLMError(f"Cannot reach {provider.name} at {provider.url}. Is it running?") from exc
        return self._embed_result(provider, response)

    def embed_sync(self, client: httpx.Client, model_id: str, texts: list[str]) -> list[list[float]]:
        """Blocking variant for the indexing worker thread."""
        url, payload, provider = self._embed_request(model_id, texts)
        try:
            response = client.post(url, json=payload)
        except httpx.ConnectError as exc:
            raise LLMError(f"Cannot reach {provider.name} at {provider.url}. Is it running?") from exc
        return self._embed_result(provider, response)
