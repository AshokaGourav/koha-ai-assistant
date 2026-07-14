"""Tests for the Koha client: normalisation, search and retry, mocked with respx."""
import httpx
import pytest
import respx

from config import Settings
from models.schemas import SearchQuery
from services.koha_client import KohaClient, KohaUnavailableError

BASE = "http://koha.test/api/v1"


def _settings(**over):
    return Settings(
        koha_base_url="http://koha.test",
        koha_auth_method="none",
        ai_provider="openai",
        openai_api_key="x",
        koha_retry_backoff_seconds=0.0,
        **over,
    )


SAMPLE_BIBLIO = {
    "biblio_id": 42,
    "title": "Introduction to Algorithms",
    "author": "Cormen, Thomas H.",
    "copyright_date": 2009,
    "publisher": "MIT Press",
    "isbn": "9780262033848",
    "subjects": ["Computer algorithms", "Data structures"],
    "items": [
        {"home_library_id": "MAIN", "callnumber": "005.1 COR", "checked_out_date": None},
        {"home_library_id": "MAIN", "callnumber": "005.1 COR", "checked_out_date": "2026-01-01"},
    ],
}


@pytest.mark.asyncio
@respx.mock
async def test_search_normalises_record():
    respx.get(f"{BASE}/biblios").mock(
        return_value=httpx.Response(200, json=[SAMPLE_BIBLIO])
    )
    client = KohaClient(_settings())
    try:
        results = await client.search_biblios(SearchQuery(author="Cormen"))
    finally:
        await client.aclose()

    assert len(results) == 1
    rec = results[0]
    assert rec.biblionumber == 42
    assert rec.title == "Introduction to Algorithms"
    assert rec.publisher == "MIT Press"
    assert "Computer algorithms" in rec.subjects
    # 2 items, 1 checked out -> 1 available.
    assert rec.availability.total_items == 2
    assert rec.availability.available_items == 1
    assert rec.availability.is_available is True
    assert rec.availability.call_number == "005.1 COR"
    assert "biblionumber=42" in rec.opac_url


@pytest.mark.asyncio
@respx.mock
async def test_search_empty_on_404():
    respx.get(f"{BASE}/biblios").mock(return_value=httpx.Response(404))
    client = KohaClient(_settings())
    try:
        results = await client.search_biblios(SearchQuery(keywords="nothing"))
    finally:
        await client.aclose()
    assert results == []


@pytest.mark.asyncio
@respx.mock
async def test_retry_then_fail_on_5xx():
    route = respx.get(f"{BASE}/biblios").mock(return_value=httpx.Response(500))
    client = KohaClient(_settings(koha_max_retries=2))
    try:
        with pytest.raises(KohaUnavailableError):
            await client.search_biblios(SearchQuery(keywords="x"))
    finally:
        await client.aclose()
    assert route.call_count == 2  # retried the configured number of times


@pytest.mark.asyncio
@respx.mock
async def test_ping_true_when_reachable():
    respx.get(f"{BASE}/biblios").mock(return_value=httpx.Response(200, json=[]))
    client = KohaClient(_settings())
    try:
        assert await client.ping() is True
    finally:
        await client.aclose()
