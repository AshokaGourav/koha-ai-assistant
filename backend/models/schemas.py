"""
Pydantic v2 models describing every request/response and the internal
normalised representation of a Koha bibliographic record.

These models are the single source of truth for shapes passed between the
Koha client, the query translator, the AI service and the HTTP routes.
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


# --------------------------------------------------------------------------- #
# Structured search intent (produced by the LLM query translator)
# --------------------------------------------------------------------------- #
class Filters(BaseModel):
    """Advanced filters extracted from the natural-language query."""

    publication_year_min: Optional[int] = None
    publication_year_max: Optional[int] = None
    language: Optional[str] = None
    branch: Optional[str] = None          # library branch code
    collection: Optional[str] = None
    material_type: Optional[str] = None   # itemtype, e.g. BK, EBOOK
    available_only: bool = False
    ebooks_only: bool = False
    print_only: bool = False


class SearchQuery(BaseModel):
    """
    Normalised, structured query. The LLM only ever fills this in; it never
    performs the search itself. Any of the fields may be empty.
    """

    subject: Optional[str] = None
    author: Optional[str] = None
    title: Optional[str] = None
    isbn: Optional[str] = None
    publisher: Optional[str] = None
    keywords: Optional[str] = None
    filters: Filters = Field(default_factory=Filters)
    # Free-text fallback if nothing structured could be extracted.
    freetext: Optional[str] = None
    # Whether the user is refining previous results ("only beginner books").
    is_refinement: bool = False

    @field_validator("isbn")
    @classmethod
    def _clean_isbn(cls, value: Optional[str]) -> Optional[str]:
        if value:
            return value.replace("-", "").replace(" ", "").strip()
        return value


# --------------------------------------------------------------------------- #
# Normalised bibliographic record returned to the frontend
# --------------------------------------------------------------------------- #
class Availability(BaseModel):
    """Item-level availability summary aggregated across a biblio's items."""

    total_items: int = 0
    available_items: int = 0
    call_number: Optional[str] = None
    branches: List[str] = Field(default_factory=list)
    is_available: bool = False


class BookRecord(BaseModel):
    """A single, fully-normalised catalog record. Only Koha-sourced data."""

    biblionumber: int
    title: str
    subtitle: Optional[str] = None
    author: Optional[str] = None
    publication_year: Optional[str] = None
    publisher: Optional[str] = None
    isbn: Optional[str] = None
    subjects: List[str] = Field(default_factory=list)
    language: Optional[str] = None
    material_type: Optional[str] = None
    edition: Optional[str] = None
    cover_image: Optional[str] = None
    opac_url: str
    availability: Availability = Field(default_factory=Availability)


# --------------------------------------------------------------------------- #
# Chat API contracts
# --------------------------------------------------------------------------- #
class ChatRequest(BaseModel):
    """Incoming chat message from the OPAC widget."""

    message: str = Field(..., min_length=1, max_length=2000)
    conversation_id: Optional[str] = None
    stream: bool = True


class ChatResponse(BaseModel):
    """Non-streaming chat response payload."""

    conversation_id: str
    reply: str
    results: List[BookRecord] = Field(default_factory=list)
    result_count: int = 0
    translated_query: Optional[SearchQuery] = None


class HealthResponse(BaseModel):
    """Health-check payload."""

    status: str
    koha_reachable: bool
    ai_provider: str
    version: str
