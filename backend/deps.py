"""
Shared application state and FastAPI dependencies.

Long-lived singletons (Koha client, AI service, session store, rate limiter)
are created once during the app lifespan and stored on `app.state`. These
dependency helpers expose them to the route handlers.
"""
from __future__ import annotations

from fastapi import Depends, Request

from config import Settings, get_settings
from services.ai_service import AIService
from services.koha_client import KohaClient
from services.session_store import SessionStore
from utils.security import RateLimiter


def get_koha(request: Request) -> KohaClient:
    return request.app.state.koha


def get_ai(request: Request) -> AIService:
    return request.app.state.ai


def get_sessions(request: Request) -> SessionStore:
    return request.app.state.sessions


def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter


def settings_dep() -> Settings:
    return get_settings()
