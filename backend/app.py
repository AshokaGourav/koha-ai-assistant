"""
FastAPI application entrypoint for the Koha AI Assistant.

Wires up configuration, logging, CORS, the shared service singletons (Koha
client, AI service, session store, rate limiter) via the lifespan handler, and
mounts the chat / books / health routers.

Run locally:
    uvicorn app:app --reload --port 8000
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from config import get_settings
from routes import books, chat, health
from services.ai_service import AIService
from services.koha_client import KohaClient
from services.session_store import SessionStore
from utils.logging_config import configure_logging, get_logger
from utils.security import RateLimiter

settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create and dispose of long-lived clients around the app lifecycle."""
    logger.info("startup", extra={"environment": settings.environment,
                                   "ai_provider": settings.ai_provider})
    app.state.koha = KohaClient(settings)
    app.state.sessions = SessionStore(
        ttl_seconds=settings.session_ttl_seconds,
        max_turns=settings.session_max_turns,
    )
    app.state.rate_limiter = RateLimiter(
        max_requests=settings.rate_limit_per_minute, window_seconds=60
    )
    # AIService construction can fail if the provider is misconfigured; surface
    # that at startup rather than on the first request.
    try:
        app.state.ai = AIService(settings)
    except Exception:  # noqa: BLE001
        logger.exception("ai_init_failed")
        raise
    try:
        yield
    finally:
        logger.info("shutdown")
        await app.state.koha.aclose()
        await app.state.ai.aclose()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="AI-powered conversational search assistant for the Koha OPAC. "
    "GPT translates queries only; all bibliographic data comes from Koha.",
    lifespan=lifespan,
)

# CORS: restrict to the configured OPAC origin(s) in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allow_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Never leak stack traces to clients; log them instead."""
    logger.exception("unhandled_exception", extra={"path": request.url.path})
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# Routers are mounted under /api so a single reverse proxy can route /api -> backend.
app.include_router(health.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(books.router, prefix="/api")


# Optionally serve the widget assets (chat.js / chat.css) so the OPAC loader can
# fetch them from this same origin at /static/. Set STATIC_DIR to the frontend
# folder; in Docker we copy it to /app/static.
_static_dir = os.getenv("STATIC_DIR", os.path.join(os.path.dirname(__file__), "static"))
if os.path.isdir(_static_dir):
    app.mount("/static", StaticFiles(directory=_static_dir), name="static")
    logger.info("static_mounted", extra={"dir": _static_dir})


@app.get("/")
async def root() -> dict:
    return {"service": settings.app_name, "docs": "/docs", "health": "/api/health"}
