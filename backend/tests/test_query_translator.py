"""Tests for query heuristics, refinement filtering and context building."""
from models.schemas import Availability, BookRecord, Filters, SearchQuery
from services.query_translator import (
    _heuristic_query,
    build_context_block,
    refine_results,
)


def _rec(bn, title, author=None, year=None, subjects=None, available=True):
    return BookRecord(
        biblionumber=bn,
        title=title,
        author=author,
        publication_year=str(year) if year else None,
        subjects=subjects or [],
        opac_url=f"http://koha.test/opac-detail.pl?biblionumber={bn}",
        availability=Availability(
            total_items=2, available_items=2 if available else 0, is_available=available
        ),
    )


def test_heuristic_extracts_author():
    q = _heuristic_query("I want books written by Cormen")
    assert q.author == "Cormen"


def test_heuristic_extracts_year_after():
    q = _heuristic_query("Machine learning books after 2023")
    assert q.filters.publication_year_min == 2024


def test_heuristic_flags_available():
    q = _heuristic_query("only available python books")
    assert q.filters.available_only is True
    assert q.is_refinement is True


def test_refine_filters_by_year():
    prev = [_rec(1, "Old", year=2019), _rec(2, "New", year=2023)]
    q = SearchQuery(filters=Filters(publication_year_min=2022))
    out = refine_results(prev, q)
    assert [r.biblionumber for r in out] == [2]


def test_refine_filters_available_only():
    prev = [_rec(1, "A", available=True), _rec(2, "B", available=False)]
    q = SearchQuery(filters=Filters(available_only=True))
    out = refine_results(prev, q)
    assert [r.biblionumber for r in out] == [1]


def test_context_block_no_records():
    assert build_context_block([]) == "NO_RECORDS_FOUND"


def test_context_block_includes_fields():
    block = build_context_block([_rec(7, "Deep Learning", author="Goodfellow", year=2016)])
    assert "Deep Learning" in block
    assert "Goodfellow" in block
    assert "biblionumber=7" in block
