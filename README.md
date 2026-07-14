# Koha AI Assistant

An AI-powered conversational search assistant for the **Koha OPAC**. Library
users click an **Ask AI** button, ask questions in natural language ("beginner
Python books", "AI books published after 2022", "books by Kotler"), and get
grounded answers built **only** from records returned by the **Koha REST API**.

The AI never invents bibliographic data. GPT is used purely to translate the
user's request into structured search parameters and to phrase a friendly reply
over the records Koha actually returned. If nothing matches, it says so.

---

## Architecture

```
┌──────────────────┐   Ask AI widget (chat.js/css)   ┌──────────────────────┐
│   Koha OPAC       │  ───────────────────────────►   │  FastAPI backend      │
│  (Bootstrap 5,    │        POST /api/chat/stream    │  (Uvicorn)            │
│   OPACUserJS)     │  ◄───────────────────────────   │                       │
└──────────────────┘        SSE token stream          │  1. translate (LLM)   │
                                                       │  2. search Koha REST  │
        ┌───────────────────────────────┐             │  3. answer over recs  │
        │   AI provider (OpenAI GPT-5 /  │◄────────────┤                       │
        │   Ollama Llama 3 — swappable)  │             └──────────┬────────────┘
        └───────────────────────────────┘                        │ Koha REST API
                                                       ┌──────────▼────────────┐
                                                       │  Koha (MariaDB) +      │
                                                       │  /api/v1 REST + search │
                                                       └────────────────────────┘
```

**Request pipeline (every message):** rate-limit + sanitise → translate NL to a
structured query (LLM, JSON only) → search Koha (or refine previous results for
follow-ups) → build a grounded context block → stream a Markdown answer that may
use only those records → persist history for conversation memory.

---

## Project structure

```
koha-ai-assistant/
├── backend/
│   ├── app.py                 # FastAPI entrypoint, CORS, lifespan, static mount
│   ├── config.py              # Pydantic settings (all config externalised)
│   ├── deps.py                # Shared singletons / FastAPI dependencies
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── routes/
│   │   ├── chat.py            # /api/chat, /api/chat/stream (SSE), clear
│   │   ├── books.py           # /api/books/{id}, /api/books/{id}/similar
│   │   └── health.py          # /api/health
│   ├── services/
│   │   ├── koha_client.py     # Async Koha REST client (auth/retry/normalise)
│   │   ├── ai_service.py      # Provider-agnostic LLM (OpenAI / Ollama)
│   │   ├── query_translator.py# NL→SearchQuery + refinement + context block
│   │   └── session_store.py   # Conversation memory (TTL, trimming)
│   ├── models/
│   │   └── schemas.py         # Pydantic request/response + BookRecord
│   ├── utils/
│   │   ├── logging_config.py  # Structured JSON logging
│   │   └── security.py        # Sanitisation, escaping, rate limiter
│   └── tests/                 # pytest unit + API tests (respx-mocked)
├── frontend/
│   ├── chat.js                # Vanilla ES6 widget (streaming, markdown, cards)
│   ├── chat.css               # Light/dark themed styles
│   ├── koha-opac-widget.js    # Loader snippet to paste into OPACUserJS
│   └── index.html             # Standalone demo / test harness
├── docker/
│   ├── Dockerfile
│   ├── docker-compose.yml
│   └── nginx.conf             # Reverse proxy tuned for SSE streaming
├── docs/
│   ├── API.md                 # Full API reference
│   └── DEPLOYMENT.md          # Ubuntu + Docker + Nginx production guide
├── .env.example
└── README.md
```

---

## Quick start (local development)

**1. Backend**

```bash
cd backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp ../.env.example ../.env      # then edit ../.env with your Koha + OpenAI values
cd .. && cp .env backend/.env   # backend reads ./.env from its working dir

cd backend
uvicorn app:app --reload --port 8000
```

Open http://localhost:8000/docs for the interactive OpenAPI docs and
http://localhost:8000/api/health to check Koha reachability.

**2. Frontend demo**

Open `frontend/index.html` in a browser (it points at `http://localhost:8000`).
Click **Ask AI** and try a query. Because the widget calls a different origin,
make sure `CORS_ALLOW_ORIGINS` in `.env` includes your page origin (use `*`
for local testing only).

**3. Tests**

```bash
cd backend
pytest            # 23 tests: security, Koha client, translation, API/SSE
```

---

## Configuration (environment variables)

All values are read from environment variables / `.env`. See `.env.example` for
the complete, annotated list. Highlights:

| Variable | Purpose | Example |
| --- | --- | --- |
| `KOHA_BASE_URL` | Koha host (no trailing slash) | `https://library.example.org` |
| `KOHA_API_PATH` | REST path prefix | `/api/v1` |
| `KOHA_AUTH_METHOD` | `apikey` \| `oauth` \| `none` | `apikey` |
| `KOHA_CLIENT_ID` / `KOHA_CLIENT_SECRET` | Koha API credentials | — |
| `AI_PROVIDER` | `openai` \| `ollama` | `openai` |
| `AI_MODEL` | Model name | `gpt-5` |
| `OPENAI_API_KEY` | OpenAI key (env only, never in code) | `sk-...` |
| `OLLAMA_BASE_URL` | Local Llama 3 endpoint | `http://localhost:11434` |
| `CORS_ALLOW_ORIGINS` | Allowed OPAC origins (comma list) | `https://library.example.org` |
| `RATE_LIMIT_PER_MINUTE` | Per-client request cap | `30` |
| `SESSION_TTL_SECONDS` | Idle conversation expiry | `3600` |

### Swapping OpenAI for Ollama / Llama 3

No code change required. Set:

```
AI_PROVIDER=ollama
AI_MODEL=llama3
OLLAMA_BASE_URL=http://your-ollama-host:11434
```

Both providers implement the same interface (`complete_json`, `stream`), so the
rest of the pipeline is unchanged.

---

## Configuring the Koha REST API

1. In Koha staff: **Administration → Manage API clients** (or **Patrons →
   API keys**) create credentials for a service patron that has catalog search
   permission. Use these as `KOHA_CLIENT_ID` / `KOHA_CLIENT_SECRET`.
2. Ensure `RESTBasicAuth`/`RESTOAuth2ClientCredentials` system preferences are
   enabled as appropriate for your chosen `KOHA_AUTH_METHOD`.
3. Confirm the public REST API is reachable:
   `curl -u CLIENT_ID:CLIENT_SECRET https://your-koha/api/v1/biblios?_per_page=1`

The client only uses stable, non-deprecated `/api/v1` endpoints (`/biblios`,
`/biblios/{id}`, `/oauth/token`) plus the `x-koha-embed` header for item
availability.

---

## Embedding in the Koha OPAC

1. Deploy the backend somewhere the OPAC can reach (see `docs/DEPLOYMENT.md`).
   The backend also serves the widget assets at `/static/chat.js` and
   `/static/chat.css`.
2. Edit `frontend/koha-opac-widget.js`, set `ASSISTANT_HOST` to your backend's
   public URL.
3. Paste its contents into **Koha → Administration → System preferences →
   OPAC → OPACUserJS**. Save. The floating **Ask AI** button now appears on
   every OPAC page.

---

## Security

API keys live only in environment variables. Inputs are sanitised and length-capped,
HTML is escaped in the widget, obvious prompt-injection phrasing is neutralised,
CORS is restricted to the OPAC origin(s), and a per-client sliding-window rate
limiter throttles abuse. The answer model is constrained by a system prompt that
forbids inventing data and by only ever receiving the retrieved Koha records.

See `docs/API.md` for the full endpoint reference and `docs/DEPLOYMENT.md` for
the production deployment guide.
