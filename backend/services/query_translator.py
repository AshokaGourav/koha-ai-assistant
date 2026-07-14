"""
Natural-language -> structured SearchQuery translation.

The LLM produces JSON; this module validates it into a `SearchQuery`, applies
safe local heuristics as a fallback (so the system still works if the model
returns something unexpected), and builds the "context block" of retrieved
records that is later handed to the answer model.

Key principle: GPT only translates. The actual searching is done by Koha.
"""
from __future__ import annotations

import json
import re
from typing import List, Optional

from models.schemas import BookRecord, Filters, SearchQuery
from services.ai_service import AIService
from utils.logging_config import get_logger

logger = get_logger("query_translator")

_YEAR_AFTER = re.compile(r"(?:after|since|from|newer than)\s+(\d{4})", re.IGNORECASE)
_YEAR_BEFORE = re.compile(r"(?:before|older than|prior to)\s+(\d{4})", re.IGNORECASE)
_YEAR_IN = re.compile(r"(?:in|published|from)\s+(\d{4})\b", re.IGNORECASE)
_REFINEMENT_HINTS = re.compile(
    r"\b(only|just|filter|narrow|among (?:those|these)|of those|from those)\b",
    re.IGNORECASE,
)


def _heuristic_query(text: str) -> SearchQuery:
    """Local fallback translator used if the LLM output cannot be parsed."""
    filters = Filters()
    m = _YEAR_AFTER.search(text)
    if m:
        filters.publication_year_min = int(m.group(1)) + 1
    m = _YEAR_BEFORE.search(text)
    if m:
        filters.publication_year_max = int(m.group(1)) - 1
    if not filters.publication_year_min and not filters.publication_year_max:
        m = _YEAR_IN.search(text)
        if m:
            year = int(m.group(1))
            filters.publication_year_min = filters.publication_year_max = year
    if re.search(r"\bavailable\b", text, re.IGNORECASE):
        filters.available_only = True
    if re.search(r"\bebook|e-book|online\b", text, re.IGNORECASE):
        filters.ebooks_only = True

    author_match = re.search(r"(?:by|written by|author)\s+([A-Z][\w.\-']+(?:\s+[A-Z][\w.\-']+)?)", text)
    subject_match = re.search(r"(?:on|about|regarding)\s+([\w\s]+?)(?:$|,|\.|after|before|published)", text, re.IGNORECASE)

    return SearchQuery(
        author=author_match.group(1).strip() if author_match else None,
        subject=subject_match.group(1).strip() if subject_match else None,
        keywords=None if (author_match or subject_match) else text,
        freetext=None if (author_match or subject_match) else text,
        filters=filters,
        is_refinement=bool(_REFINEMENT_HINTS.search(text)),
    )


async def translate(ai: AIService, user_query: str) -> SearchQuery:
    """
    Translate a natural-language request into a validated SearchQuery.
    Falls back to local heuristics if the model output is unusable.
    """
    try:
        raw = await ai.translate_json(user_query)
        data = json.loads(raw)
        # Normalise "filters" if provided as a nested object.
        filters_data = data.pop("filters", {}) or {}
        query = SearchQuery(**{**data, "filters": Filters(**filters_data)})
        # If the model detected a refinement but a heuristic also does, trust either.
        if not query.is_refinement and _REFINEMENT_HINTS.search(user_query):
            query.is_refinement = True
        logger.info("query_translated", extra={"query": query.model_dump(exclude_none=True)})
        return query
    except Exception as exc:  # noqa: BLE001 - deliberately broad, we degrade gracefully
        logger.warning("translate_fallback", extra={"error": str(exc)})
        return _heuristic_query(user_query)


# --------------------------------------------------------------------------- #
# Local refinement of previously-retrieved results (conversation memory)
# --------------------------------------------------------------------------- #
def refine_results(
    previous: List[BookRecord], query: SearchQuery
) -> List[BookRecord]:
    """
    Filter an existing result set for a follow-up question, without re-querying
    Koha. Used for turns like "only after 2022" or "only available".
    """
    results = previous
    f = query.filters

    def _year(rec: BookRecord) -> Optional[int]:
        if rec.publication_year:
            m = re.search(r"\d{4}", rec.publication_year)
            if m:
                return int(m.group())
        return None

    if f.publication_year_min is not None:
        results = [r for r in results if (_year(r) or 0) >= f.publication_year_min]
    if f.publication_year_max is not None:
        results = [r for r in results if (_year(r) or 9999) <= f.publication_year_max]
    if f.available_only:
        results = [r for r in results if r.availability.is_available]
    if query.author:
        needle = query.author.lower()
        results = [r for r in results if r.author and needle in r.author.lower()]
    if query.subject:
        needle = query.subject.lower()
        results = [
            r for r in results
            if any(needle in s.lower() for s in r.subjects)
            or needle in r.title.lower()
        ]
    if query.keywords:
        needle = query.keywords.lower()
        results = [
            r for r in results
            if needle in r.title.lower()
            or (r.author and needle in r.author.lower())
            or any(needle in s.lower() for s in r.subjects)
        ]
    return results


# --------------------------------------------------------------------------- #
# Context block builder (what the answer model is allowed to use)
# --------------------------------------------------------------------------- #
def build_context_block(records: List[BookRecord], limit: int = 10) -> str:
    """
    Serialise the retrieved records into a compact, unambiguous block the
    answer model can ground on. Only Koha-sourced fields are included.
    """
    if not records:
        return "NO_RECORDS_FOUND"
    lines: List[str] = []
    for idx, rec in enumerate(records[:limit], start=1):
        avail = rec.availability
        lines.append(
            "\n".join(
                filter(
                    None,
                    [
                        f"[{idx}] Title: {rec.title}"
                        + (f" — {rec.subtitle}" if rec.subtitle else ""),
                        f"    Author: {rec.author}" if rec.author else None,
                        f"    Year: {rec.publication_year}" if rec.publication_year else None,
                        f"    Publisher: {rec.publisher}" if rec.publisher else None,
                        f"    ISBN: {rec.isbn}" if rec.isbn else None,
                        f"    Subjects: {', '.join(rec.subjects)}" if rec.subjects else None,
                        f"    Call number: {avail.call_number}" if avail.call_number else None,
                        f"    Availability: {avail.available_items}/{avail.total_items} available"
                        + (f" at {', '.join(avail.branches)}" if avail.branches else ""),
                        f"    OPAC link: {rec.opac_url}",
                    ],
                )
            )
        )
    return "\n".join(lines)
