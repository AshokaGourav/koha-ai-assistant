"""Health and readiness endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from config import Settings
from deps import get_koha, settings_dep
from models.schemas import HealthResponse
from services.koha_client import KohaClient

router = APIRouter(tags=["health"])

VERSION = "1.0.0"


@router.get("/health", response_model=HealthResponse)
async def health(
    koha: KohaClient = Depends(get_koha),
    settings: Settings = Depends(settings_dep),
) -> HealthResponse:
    """Liveness + Koha reachability, safe to expose to load balancers."""
    reachable = await koha.ping()
    return HealthResponse(
        status="ok" if reachable else "degraded",
        koha_reachable=reachable,
        ai_provider=settings.ai_provider,
        version=VERSION,
    )
