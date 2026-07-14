"""
Book detail & recommendation endpoints (functional requirements #8 and #9).

Recommendations are grounded: we only recommend records that actually exist in
Koha, discovered by re-querying Koha using the seed record's subjects/author.
"""
from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException

from deps import get_koha
from models.schemas import BookRecord, SearchQuery
from services.koha_client import KohaClient, KohaError, KohaUnavailableError

router = APIRouter(prefix="/books", tags=["books"])


@router.get("/{biblionumber}", response_model=BookRecord)
async def book_detail(
    biblionumber: int, koha: KohaClient = Depends(get_koha)
) -> BookRecord:
    """Full detail for a single record (cover, subjects, availability, copies)."""
    try:
        record = await koha.get_biblio(biblionumber)
    except KohaUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Catalog is temporarily unavailable") from exc
    except KohaError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not record:
        raise HTTPException(status_code=404, detail="Record not found")
    return record


@router.get("/{biblionumber}/similar", response_model=List[BookRecord])
async def similar_books(
    biblionumber: int, koha: KohaClient = Depends(get_koha)
) -> List[BookRecord]:
    """
    Recommend similar books that EXIST in Koha, based on the seed record's
    subjects and author. Never hallucinated.
    """
    try:
        seed = await koha.get_biblio(biblionumber)
        if not seed:
            raise HTTPException(status_code=404, detail="Record not found")

        recommendations: List[BookRecord] = []
        seen = {biblionumber}

        # 1) By primary subject.
        if seed.subjects:
            by_subject = await koha.search_biblios(
                SearchQuery(subject=seed.subjects[0])
            )
            for rec in by_subject:
                if rec.biblionumber not in seen:
                    recommendations.append(rec)
                    seen.add(rec.biblionumber)

        # 2) By author (fills out the list if subject search was thin).
        if len(recommendations) < 5 and seed.author:
            by_author = await koha.search_biblios(SearchQuery(author=seed.author))
            for rec in by_author:
                if rec.biblionumber not in seen:
                    recommendations.append(rec)
                    seen.add(rec.biblionumber)

        return recommendations[:8]
    except KohaUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Catalog is temporarily unavailable") from exc
    except KohaError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
