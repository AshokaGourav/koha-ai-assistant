"""
AI service: a provider-agnostic LLM wrapper.

The provider is configurable (OpenAI GPT-5 today, Ollama/Llama 3 later) via the
`AI_PROVIDER` setting. Two capabilities are exposed:

  1. `complete_json()`  - deterministic, JSON-only completion used by the query
     translator. GPT is used ONLY to translate natural language into a
     structured query; it is never the search engine.

  2. `stream_answer()` / `answer()` - generate the friendly, grounded reply
     from the Koha records we already retrieved. The system prompt forbids
     inventing bibliographic data.

Both providers implement the same small interface, so swapping OpenAI for a
local Llama 3 model is a config change, not a code change.
"""
from __future__ import annotations

import json
from typing import AsyncIterator, Dict, List, Optional

import httpx

from config import Settings
from utils.logging_config import get_logger

logger = get_logger("ai_service")


# --------------------------------------------------------------------------- #
# System prompts
# --------------------------------------------------------------------------- #
TRANSLATOR_SYSTEM_PROMPT = """You are a query-translation engine for a library catalog.
Convert the user's natural-language request into a JSON search specification.
You do NOT answer questions and you do NOT invent data. You only extract search intent.

Return ONLY a JSON object with these optional keys:
  "subject", "author", "title", "isbn", "publisher", "keywords" (strings)
  "filters": {
     "publication_year_min", "publication_year_max" (integers),
     "language", "branch", "collection", "material_type" (strings),
     "available_only", "ebooks_only", "print_only" (booleans)
  }
  "freetext" (string) - only if nothing structured can be extracted
  "is_refinement" (boolean) - true when the user is narrowing PREVIOUS results
     (e.g. "only beginner ones", "just the ones after 2022", "only available")

Rules:
- "books after 2022" -> filters.publication_year_min = 2023
- "published in 2020" -> both min and max = 2020
- "by <name>" or "written by <name>" -> author
- "on <topic>" / "about <topic>" -> subject
- Map "ebook"/"online" -> filters.ebooks_only=true; "print"/"physical" -> print_only=true
- Map "available" / "in the library now" -> filters.available_only=true
- Never include keys you cannot fill. Output must be valid JSON, no prose."""

ASSISTANT_SYSTEM_PROMPT = """You are a careful, helpful library assistant for a Koha library catalog.
You answer ONLY from the supplied Koha catalog records. Every book fact (title, author,
year, availability, call number) MUST come verbatim from a supplied record.

HOW TO RESPOND:
- The matching records are ALSO shown to the user as visual cards directly below your
  message (each card already displays the title, author, year, availability, and a link).
  So do NOT reproduce the records as a table or a long bulleted list, and NEVER output a
  Markdown table (the chat widget cannot render tables). Avoid the '|' pipe character.
- If ONE OR MORE records are supplied, reply in 1-3 short conversational sentences: confirm
  you found matches, and you may mention the single most relevant title by name (in plain
  prose, author/year exactly as in the record) to orient the user. Then invite them to
  browse the cards below or open a record for details. NEVER say nothing was found when
  records are present.
- ONLY when the supplied records list is EMPTY do you say no matching records were found,
  and then suggest how to rephrase (broader subject, different spelling, author name).

ACCURACY RULES (avoid misinformation):
- Never invent books, authors, ISBNs, availability, or details not in the records.
- Do NOT assert an author's profession, role, or biography (e.g. 'written by an RBI
  Governor', 'a former CEO') unless those words appear in the record. If the user asks
  for a book by a person in a specific role, list the closest titles but do not claim any
  one of them fills that role unless the record confirms it; invite the user to open the
  record to verify.
- Prefer neutral phrasing ('here are the closest matches') over confident but unverified
  claims about which single book the user means.

Keep replies short and conversational (plain sentences, no tables, no raw JSON).
Be warm, helpful, and precise."""


class AIProviderError(Exception):
    """Raised when the AI provider fails or is misconfigured."""


# --------------------------------------------------------------------------- #
# Provider implementations
# --------------------------------------------------------------------------- #
class _BaseProvider:
    async def complete_json(self, system: str, user: str) -> str:  # pragma: no cover
        raise NotImplementedError

    async def stream(
        self, system: str, messages: List[Dict[str, str]]
    ) -> AsyncIterator[str]:  # pragma: no cover
        raise NotImplementedError
        yield ""  # pragma: no cover

    async def aclose(self) -> None:  # pragma: no cover
        return None


class OpenAIProvider(_BaseProvider):
    """OpenAI Chat Completions provider (GPT-5 by default)."""

    def __init__(self, settings: Settings) -> None:
        if not settings.openai_api_key:
            raise AIProviderError("OPENAI_API_KEY is not configured")
        self.settings = settings
        base = settings.openai_base_url or "https://api.openai.com/v1"
        self._client = httpx.AsyncClient(
            base_url=base,
            timeout=settings.ai_request_timeout,
            headers={
                "Authorization": f"Bearer {settings.openai_api_key}",
                "Content-Type": "application/json",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete_json(self, system: str, user: str) -> str:
        payload = {
            "model": self.settings.ai_model,
            "temperature": self.settings.ai_temperature,
            "max_tokens": self.settings.ai_max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        resp = await self._client.post("/chat/completions", json=payload)
        if resp.status_code == 429:
            raise AIProviderError("AI provider rate limit exceeded")
        if resp.status_code >= 400:
            raise AIProviderError(f"OpenAI error {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        _log_usage(data)
        return data["choices"][0]["message"]["content"]

    async def stream(
        self, system: str, messages: List[Dict[str, str]]
    ) -> AsyncIterator[str]:
        payload = {
            "model": self.settings.ai_model,
            "temperature": self.settings.ai_temperature,
            "max_tokens": self.settings.ai_max_tokens,
            "stream": True,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        async with self._client.stream(
            "POST", "/chat/completions", json=payload
        ) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise AIProviderError(f"OpenAI stream error {resp.status_code}: {body[:200]}")
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                    delta = chunk["choices"][0]["delta"].get("content")
                    if delta:
                        yield delta
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue


class OllamaProvider(_BaseProvider):
    """Local Ollama provider (e.g. Llama 3) for on-prem / offline deployments."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.ollama_base_url,
            timeout=settings.ai_request_timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete_json(self, system: str, user: str) -> str:
        payload = {
            "model": self.settings.ai_model,
            "format": "json",
            "stream": False,
            "keep_alive": self.settings.ai_keep_alive,
            "options": {
                "temperature": self.settings.ai_temperature,
                "num_predict": self.settings.ai_max_tokens,
            },
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        resp = await self._client.post("/api/chat", json=payload)
        if resp.status_code >= 400:
            raise AIProviderError(f"Ollama error {resp.status_code}: {resp.text[:200]}")
        return resp.json()["message"]["content"]

    async def stream(
        self, system: str, messages: List[Dict[str, str]]
    ) -> AsyncIterator[str]:
        payload = {
            "model": self.settings.ai_model,
            "stream": True,
            "keep_alive": self.settings.ai_keep_alive,
            "options": {
                "temperature": self.settings.ai_temperature,
                "num_predict": self.settings.ai_max_tokens,
            },
            "messages": [{"role": "system", "content": system}, *messages],
        }
        async with self._client.stream("POST", "/api/chat", json=payload) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise AIProviderError(f"Ollama stream error {resp.status_code}: {body[:200]}")
            async for line in resp.aiter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                    delta = chunk.get("message", {}).get("content")
                    if delta:
                        yield delta
                    if chunk.get("done"):
                        break
                except json.JSONDecodeError:
                    continue


class GeminiProvider(_BaseProvider):
    """Google AI Studio (Gemini) provider — fast cloud inference.

    Uses the Generative Language API (models:generateContent for JSON,
    models:streamGenerateContent with SSE for streaming answers).
    """

    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key:
            raise AIProviderError("GEMINI_API_KEY is not configured")
        self.settings = settings
        self._key = settings.gemini_api_key
        self._client = httpx.AsyncClient(
            base_url=settings.gemini_base_url.rstrip("/"),
            timeout=settings.ai_request_timeout,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": settings.gemini_api_key,
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _to_contents(messages: List[Dict[str, str]]) -> List[Dict]:
        """Map chat messages to Gemini 'contents' (roles: user | model)."""
        contents = []
        for m in messages:
            role = "model" if m.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m.get("content", "")}]})
        return contents

    async def complete_json(self, system: str, user: str) -> str:
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": self.settings.ai_temperature,
                "maxOutputTokens": self.settings.ai_max_tokens,
                "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        url = f"/models/{self.settings.ai_model}:generateContent"
        resp = await self._client.post(url, json=payload)
        if resp.status_code == 429:
            raise AIProviderError("Gemini rate limit exceeded")
        if resp.status_code >= 400:
            raise AIProviderError(f"Gemini error {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(pp.get("text", "") for pp in parts)
            if not text.strip():
                raise AIProviderError("Gemini returned an empty response")
            return text
        except (KeyError, IndexError) as exc:
            raise AIProviderError(f"Unexpected Gemini response: {exc}") from exc

    async def stream(
        self, system: str, messages: List[Dict[str, str]]
    ) -> AsyncIterator[str]:
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._to_contents(messages),
            "generationConfig": {
                "temperature": self.settings.ai_temperature,
                "maxOutputTokens": self.settings.ai_max_tokens,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        url = f"/models/{self.settings.ai_model}:streamGenerateContent?alt=sse"
        async with self._client.stream("POST", url, json=payload) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise AIProviderError(f"Gemini stream error {resp.status_code}: {body[:200]}")
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                    for part in chunk["candidates"][0]["content"]["parts"]:
                        text = part.get("text")
                        if text:
                            yield text
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue


def _log_usage(data: Dict) -> None:
    """Log token usage for observability (requirement #12)."""
    usage = data.get("usage") or {}
    if usage:
        logger.info(
            "ai_token_usage",
            extra={
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "model": data.get("model"),
            },
        )


# --------------------------------------------------------------------------- #
# Public AI service facade
# --------------------------------------------------------------------------- #
class AIService:
    """High-level, provider-agnostic operations used by the routes."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.provider = self._make_provider(settings)

    @staticmethod
    def _make_provider(settings: Settings) -> _BaseProvider:
        if settings.ai_provider == "openai":
            return OpenAIProvider(settings)
        if settings.ai_provider == "ollama":
            return OllamaProvider(settings)
        if settings.ai_provider == "gemini":
            return GeminiProvider(settings)
        raise AIProviderError(f"Unknown AI provider: {settings.ai_provider}")

    async def aclose(self) -> None:
        await self.provider.aclose()

    async def translate_json(self, user_query: str) -> str:
        """Return the raw JSON string from the translator model."""
        return await self.provider.complete_json(TRANSLATOR_SYSTEM_PROMPT, user_query)

    async def stream_answer(
        self, context_block: str, history: List[Dict[str, str]], user_query: str
    ) -> AsyncIterator[str]:
        """Stream a grounded answer built only from the supplied context."""
        messages = [
            *history,
            {
                "role": "user",
                "content": (
                    f"User question: {user_query}\n\n"
                    f"Koha catalog records (the ONLY source you may use):\n{context_block}"
                ),
            },
        ]
        try:
            async for token in self.provider.stream(ASSISTANT_SYSTEM_PROMPT, messages):
                yield token
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            # Slow/unreachable model -> graceful AIProviderError (never a 500).
            raise AIProviderError(f"AI request timed out or failed: {exc}") from exc

    async def answer(
        self, context_block: str, history: List[Dict[str, str]], user_query: str
    ) -> str:
        """Non-streaming variant that concatenates the streamed tokens."""
        parts: List[str] = []
        async for token in self.stream_answer(context_block, history, user_query):
            parts.append(token)
        return "".join(parts)
