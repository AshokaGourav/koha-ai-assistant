"""
The core conversational search endpoint.

Pipeline for every message:
  1. Rate-limit + sanitise input (security).
  2. Translate NL -> structured SearchQuery via the LLM (translation only).
  3. Either refine previous results (follow-up) or run a fresh Koha search.
  4. Build a grounded context block from the retrieved records.
  5. Stream a friendly answer that uses ONLY those records.
  6. Persist history + results into the session for future refinements.

Two transports are offered:
  * POST /api/chat           -> JSON (non-streaming) response.
  * POST /api/chat/stream    -> Server-Sent Events for token streaming.
"""
from __future__ import annotations

import json
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from config import Settings
from deps import get_ai, get_koha, get_rate_limiter, get_sessions, settings_dep
from models.schemas import BookRecord, ChatRequest, ChatResponse
from services.ai_service import AIProviderError, AIService
from services.koha_client import (
    KohaAuthError,
    KohaClient,
    KohaError,
    KohaUnavailableError,
)
from services.query_translator import (
    build_context_block,
    refine_results,
    translate,
)
from services.session_store import SessionStore
from utils.logging_config import get_logger
from utils.security import RateLimiter, sanitize_user_input

logger = get_logger("chat")
router = APIRouter(tags=["chat"])


def _client_key(request: Request) -> str:
    """Identify the caller for rate limiting (respects reverse-proxy header)."""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _run_pipeline(
    message: str,
    conversation_id: str | None,
    koha: KohaClient,
    ai: AIService,
    sessions: SessionStore,
) -> tuple[str, List[BookRecord], object]:
    """
    Shared retrieval pipeline for both streaming and non-streaming endpoints.
    Returns (context_block, results, translated_query). Raises on backend errors.
    """
    session = sessions.get_or_create(conversation_id)
    sessions.add_turn(session.conversation_id, "user", message)

    query = await translate(ai, message)

    # Follow-up refinement: filter the previous result set instead of restarting.
    if query.is_refinement and session.last_results:
        results = refine_results(session.last_results, query)
        logger.info(
            "refined_results",
            extra={
                "conversation_id": session.conversation_id,
                "before": len(session.last_results),
                "after": len(results),
            },
        )
    else:
        results = await koha.search_biblios(query)
        logger.info(
            "koha_search",
            extra={
                "conversation_id": session.conversation_id,
                "result_count": len(results),
            },
        )

    sessions.set_results(session.conversation_id, results, query)
    context_block = build_context_block(results)
    return context_block, results, query


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    request: Request,
    koha: KohaClient = Depends(get_koha),
    ai: AIService = Depends(get_ai),
    sessions: SessionStore = Depends(get_sessions),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(settings_dep),
) -> ChatResponse:
    """Non-streaming chat: returns the full reply plus structured results."""
    if not limiter.allow(_client_key(request)):
        raise HTTPException(status_code=429, detail="Too many requests, please slow down.")

    message = sanitize_user_input(payload.message, settings.max_query_length)
    if not message:
        raise HTTPException(status_code=400, detail="Empty query")

    session = sessions.get_or_create(payload.conversation_id)
    conversation_id = session.conversation_id

    try:
        context_block, results, query = await _run_pipeline(
            message, conversation_id, koha, ai, sessions
        )
        history = sessions.history_as_messages(conversation_id)[:-1]  # exclude current turn
        reply = await ai.answer(context_block, history, message)
        sessions.add_turn(conversation_id, "assistant", reply)
    except KohaAuthError as exc:
        raise HTTPException(status_code=502, detail="Catalog authentication failed") from exc
    except KohaUnavailableError as exc:
        raise HTTPException(status_code=503, detail="The catalog is temporarily unavailable") from exc
    except KohaError as exc:
        raise HTTPException(status_code=502, detail=f"Catalog error: {exc}") from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=503, detail="The AI assistant is temporarily unavailable") from exc

    return ChatResponse(
        conversation_id=conversation_id,
        reply=reply,
        results=results,
        result_count=len(results),
        translated_query=query,  # type: ignore[arg-type]
    )


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    koha: KohaClient = Depends(get_koha),
    ai: AIService = Depends(get_ai),
    sessions: SessionStore = Depends(get_sessions),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(settings_dep),
) -> StreamingResponse:
    """
    Streaming chat via Server-Sent Events.

    Event protocol (each line is `data: <json>\\n\\n`):
      {"type":"meta","conversation_id":...,"result_count":N,"results":[...]}
      {"type":"token","content":"..."}   (many)
      {"type":"done"}
      {"type":"error","detail":"..."}
    """
    if not limiter.allow(_client_key(request)):
        raise HTTPException(status_code=429, detail="Too many requests, please slow down.")

    message = sanitize_user_input(payload.message, settings.max_query_length)
    if not message:
        raise HTTPException(status_code=400, detail="Empty query")

    session = sessions.get_or_create(payload.conversation_id)
    conversation_id = session.conversation_id

    async def event_generator():
        try:
            context_block, results, _query = await _run_pipeline(
                message, conversation_id, koha, ai, sessions
            )
            # First event: metadata + structured results for the UI cards.
            meta = {
                "type": "meta",
                "conversation_id": conversation_id,
                "result_count": len(results),
                "results": [r.model_dump() for r in results],
            }
            yield f"data: {json.dumps(meta)}\n\n"

            history = sessions.history_as_messages(conversation_id)[:-1]
            collected: List[str] = []
            async for token in ai.stream_answer(context_block, history, message):
                collected.append(token)
                yield f"data: {json.dumps({'type': 'token', 'content': token})}\n\n"

            sessions.add_turn(conversation_id, "assistant", "".join(collected))
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        except (KohaUnavailableError,) as exc:
            logger.error("stream_koha_unavailable", extra={"error": str(exc)})
            yield f"data: {json.dumps({'type': 'error', 'detail': 'The catalog is temporarily unavailable.'})}\n\n"
        except KohaError as exc:
            logger.error("stream_koha_error", extra={"error": str(exc)})
            yield f"data: {json.dumps({'type': 'error', 'detail': 'Catalog error. Please try again.'})}\n\n"
        except AIProviderError as exc:
            logger.error("stream_ai_error", extra={"error": str(exc)})
            yield f"data: {json.dumps({'type': 'error', 'detail': 'The AI assistant is temporarily unavailable.'})}\n\n"
        except Exception as exc:  # noqa: BLE001 - last-resort guard for the stream
            logger.exception("stream_unexpected_error")
            yield f"data: {json.dumps({'type': 'error', 'detail': 'Unexpected error.'})}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx buffering for SSE
            "Connection": "keep-alive",
        },
    )


@router.delete("/chat/{conversation_id}")
async def clear_conversation(
    conversation_id: str, sessions: SessionStore = Depends(get_sessions)
) -> dict:
    """Clear a conversation's memory (the 'Clear conversation' button)."""
    sessions.clear(conversation_id)
    return {"status": "cleared", "conversation_id": conversation_id}
