# API Reference — Koha AI Assistant

Base path: `/api`. Interactive OpenAPI docs are served at `/docs` and the raw
schema at `/openapi.json`.

All responses are JSON except the streaming endpoint, which is
`text/event-stream` (Server-Sent Events).

---

## `GET /api/health`

Liveness plus Koha reachability. Safe to expose to load balancers.

**Response 200**

```json
{
  "status": "ok",
  "koha_reachable": true,
  "ai_provider": "openai",
  "version": "1.0.0"
}
```

`status` is `"degraded"` when Koha cannot be reached.

---

## `POST /api/chat`

Non-streaming conversational search. Returns the full reply plus structured
results in one payload.

**Request body**

```json
{
  "message": "machine learning books after 2022",
  "conversation_id": "optional-existing-id",
  "stream": false
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `message` | string (1–2000) | Natural-language query. Required. |
| `conversation_id` | string \| null | Omit to start a new conversation. |
| `stream` | bool | Ignored by this endpoint; use `/chat/stream` to stream. |

**Response 200**

```json
{
  "conversation_id": "a1b2c3...",
  "reply": "I found 3 machine-learning books published after 2022 ...",
  "result_count": 3,
  "results": [
    {
      "biblionumber": 42,
      "title": "Introduction to Machine Learning",
      "subtitle": null,
      "author": "Alpaydin, Ethem",
      "publication_year": "2023",
      "publisher": "MIT Press",
      "isbn": "9780262...",
      "subjects": ["Machine learning"],
      "language": "eng",
      "material_type": "BK",
      "edition": "4th ed.",
      "cover_image": "https://.../opac-image.pl?biblionumber=42",
      "opac_url": "https://.../opac-detail.pl?biblionumber=42",
      "availability": {
        "total_items": 2,
        "available_items": 1,
        "call_number": "006.31 ALP",
        "branches": ["MAIN"],
        "is_available": true
      }
    }
  ],
  "translated_query": { "subject": "machine learning", "filters": { "publication_year_min": 2023 } }
}
```

**Error responses**

| Status | Meaning |
| --- | --- |
| 400 | Empty/invalid query |
| 429 | Rate limit exceeded |
| 502 | Koha or AI upstream error |
| 503 | Koha or AI temporarily unavailable |

---

## `POST /api/chat/stream`

Streaming conversational search via Server-Sent Events. Same request body as
`/api/chat`. The response is a stream of `data: <json>\n\n` events.

**Event types**

```
data: {"type":"meta","conversation_id":"a1b2c3","result_count":3,"results":[ ...BookRecord... ]}

data: {"type":"token","content":"I found "}
data: {"type":"token","content":"3 books ..."}
...
data: {"type":"done"}
```

On failure a single error event is emitted instead of `done`:

```
data: {"type":"error","detail":"The catalog is temporarily unavailable."}
```

Client guidance: render the book cards from the first `meta` event, append
`token` contents to the answer bubble as they arrive, and stop on `done`/`error`.
See `frontend/chat.js` for a reference implementation.

---

## `DELETE /api/chat/{conversation_id}`

Clears a conversation's server-side memory (the "Clear conversation" button).

**Response 200**

```json
{ "status": "cleared", "conversation_id": "a1b2c3" }
```

---

## `GET /api/books/{biblionumber}`

Full detail for a single record (cover, subjects, publisher, edition, ISBN,
call number, availability, copies, OPAC link). Returns a `BookRecord`.

| Status | Meaning |
| --- | --- |
| 200 | Record found |
| 404 | No such record |
| 502 / 503 | Koha error / unavailable |

---

## `GET /api/books/{biblionumber}/similar`

Grounded recommendations: books that **exist in Koha**, discovered by
re-querying Koha with the seed record's primary subject and author. Never
hallucinated. Returns a list of `BookRecord` (up to 8).

---

## Conversation memory & follow-ups

The server keeps per-conversation history and the last result set. Follow-up
turns that narrow prior results ("only beginner ones", "only after 2022", "only
available") are detected and applied by filtering the previous results in place,
without re-querying Koha. Pass the `conversation_id` returned by the first
response on every subsequent request to preserve context.

---

## Data-source guarantee

Every field in `BookRecord` originates from the Koha REST API. The language
model receives only the serialised records and is instructed never to invent
titles, authors, ISBNs or availability. When no records match, the assistant
says so rather than fabricating results.
