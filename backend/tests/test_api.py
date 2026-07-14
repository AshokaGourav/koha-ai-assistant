"""
End-to-end API tests using FastAPI's TestClient with fake Koha + AI services
injected via dependency overrides (no real network calls).
"""
import json

import pytest
from fastapi.testclient import TestClient

from app import app
from deps import get_ai, get_koha
from models.schemas import Availability, BookRecord, SearchQuery


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
def _sample_record():
    return BookRecord(
        biblionumber=1,
        title="Deep Learning",
        author="Ian Goodfellow",
        publication_year="2016",
        subjects=["Machine learning"],
        opac_url="http://koha.test/cgi-bin/koha/opac-detail.pl?biblionumber=1",
        availability=Availability(total_items=1, available_items=1, is_available=True,
                                  call_number="006.31 GOO"),
    )


class FakeKoha:
    async def ping(self):
        return True

    async def search_biblios(self, query: SearchQuery, page: int = 1):
        return [_sample_record()]

    async def get_biblio(self, biblionumber: int):
        return _sample_record() if biblionumber == 1 else None


class FakeAI:
    async def translate_json(self, user_query: str):
        return json.dumps({"subject": "Machine learning"})

    async def stream_answer(self, context_block, history, user_query):
        assert "Deep Learning" in context_block  # grounded on Koha data
        for tok in ["I found ", "1 book: ", "**Deep Learning**."]:
            yield tok

    async def answer(self, context_block, history, user_query):
        parts = []
        async for t in self.stream_answer(context_block, history, user_query):
            parts.append(t)
        return "".join(parts)


@pytest.fixture
def client():
    app.dependency_overrides[get_koha] = lambda: FakeKoha()
    app.dependency_overrides[get_ai] = lambda: FakeAI()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #
def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["koha_reachable"] is True
    assert body["ai_provider"] == "openai"


def test_chat_non_streaming(client):
    r = client.post("/api/chat", json={"message": "machine learning books", "stream": False})
    assert r.status_code == 200
    body = r.json()
    assert body["result_count"] == 1
    assert body["results"][0]["title"] == "Deep Learning"
    assert "Deep Learning" in body["reply"]
    assert body["conversation_id"]


def test_chat_rejects_empty(client):
    r = client.post("/api/chat", json={"message": "   "})
    assert r.status_code == 400


def test_chat_stream_events(client):
    r = client.post("/api/chat/stream", json={"message": "AI books"})
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    types = []
    for line in r.text.splitlines():
        if line.startswith("data:"):
            evt = json.loads(line[len("data:"):].strip())
            types.append(evt["type"])
    assert "meta" in types
    assert "token" in types
    assert types[-1] == "done"


def test_book_detail(client):
    r = client.get("/api/books/1")
    assert r.status_code == 200
    assert r.json()["biblionumber"] == 1


def test_book_detail_404(client):
    r = client.get("/api/books/999")
    assert r.status_code == 404


def test_clear_conversation(client):
    first = client.post("/api/chat", json={"message": "AI books"})
    cid = first.json()["conversation_id"]
    r = client.delete(f"/api/chat/{cid}")
    assert r.status_code == 200
    assert r.json()["status"] == "cleared"
