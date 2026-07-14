# Production Deployment Guide

Target platform: **Ubuntu 22.04/24.04 LTS**, **Docker** + **Docker Compose**,
**Nginx** reverse proxy with TLS. The stack contains the FastAPI backend (which
also serves the widget assets) behind Nginx. Koha itself runs separately; the
backend only needs network access to the Koha REST API.

---

## 1. Prerequisites

- A host (VM or bare metal) with a public DNS name, e.g. `ai.mylibrary.org`.
- Docker Engine + Compose plugin:

  ```bash
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"   # log out/in to take effect
  ```

- Outbound access from this host to (a) your Koha REST API and (b) the AI
  provider (OpenAI, or a reachable Ollama host for on-prem).
- An OpenAI API key (or a running Ollama server for Llama 3).
- Koha REST API credentials (see the README "Configuring the Koha REST API").

---

## 2. Get the code and configure

```bash
git clone <your-repo> koha-ai-assistant
cd koha-ai-assistant
cp .env.example .env
$EDITOR .env
```

Set at minimum in `.env`:

```
ENVIRONMENT=production
KOHA_BASE_URL=https://library.mylibrary.org
KOHA_AUTH_METHOD=apikey
KOHA_CLIENT_ID=...
KOHA_CLIENT_SECRET=...
AI_PROVIDER=openai
AI_MODEL=gpt-5
OPENAI_API_KEY=sk-...
CORS_ALLOW_ORIGINS=https://library.mylibrary.org
```

> Keep `.env` out of version control. Restrict its permissions:
> `chmod 600 .env`.

---

## 3. TLS certificates

Put your certificate and key where Nginx expects them (see `docker/nginx.conf`):

```bash
mkdir -p docker/certs
# Option A: Let's Encrypt (recommended)
sudo apt-get install -y certbot
sudo certbot certonly --standalone -d ai.mylibrary.org
sudo cp /etc/letsencrypt/live/ai.mylibrary.org/fullchain.pem docker/certs/
sudo cp /etc/letsencrypt/live/ai.mylibrary.org/privkey.pem   docker/certs/
sudo chown "$USER" docker/certs/*.pem
```

Edit `docker/nginx.conf` and replace `ai.mylibrary.org` with your domain.

For a quick HTTP-only trial, comment out the `listen 443` server block and the
redirect, and expose the backend on port 80.

---

## 4. Build and run

```bash
cd docker
docker compose --env-file ../.env up -d --build
docker compose ps
docker compose logs -f backend
```

Verify:

```bash
curl -k https://ai.mylibrary.org/api/health
# {"status":"ok","koha_reachable":true,"ai_provider":"openai","version":"1.0.0"}
```

The widget assets are now available at
`https://ai.mylibrary.org/static/chat.js` and `/static/chat.css`.

---

## 5. Wire the widget into Koha

1. Edit `frontend/koha-opac-widget.js`, set
   `ASSISTANT_HOST = "https://ai.mylibrary.org"`.
2. Copy its contents into **Koha → Administration → System preferences →
   OPAC → OPACUserJS** and save.
3. Reload any OPAC page — the **Ask AI** button appears bottom-right.

Because the OPAC and the assistant are on different origins, confirm
`CORS_ALLOW_ORIGINS` in `.env` lists the exact OPAC origin (scheme + host).

---

## 6. Server-Sent Events note

Streaming depends on buffering being disabled end-to-end. `docker/nginx.conf`
already sets `proxy_buffering off;` and a long `proxy_read_timeout` for `/api/`.
If you place another proxy/CDN in front, disable response buffering there too
(the backend also sends `X-Accel-Buffering: no`).

---

## 7. Running without Docker (systemd)

```bash
cd backend
python3.12 -m venv /opt/koha-ai/venv
/opt/koha-ai/venv/bin/pip install -r requirements.txt
```

`/etc/systemd/system/koha-ai.service`:

```ini
[Unit]
Description=Koha AI Assistant
After=network-online.target

[Service]
WorkingDirectory=/opt/koha-ai/backend
EnvironmentFile=/opt/koha-ai/.env
Environment=STATIC_DIR=/opt/koha-ai/frontend
ExecStart=/opt/koha-ai/venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000 --workers 2
Restart=always
User=www-data

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now koha-ai
```

Then front it with the same `nginx.conf` (change `upstream` to
`server 127.0.0.1:8000;`).

---

## 8. Operations

- **Health probe:** `GET /api/health` (also the container `HEALTHCHECK`).
- **Logs:** structured JSON on stdout — `docker compose logs backend` or
  `journalctl -u koha-ai`. Queries, Koha response times, token usage, errors and
  conversation IDs are logged; secrets are not.
- **Scaling:** increase `--workers` / `WEB_CONCURRENCY`. For shared conversation
  memory across workers/instances, set `REDIS_URL` (swap the in-memory
  `SessionStore` for a Redis-backed implementation).
- **Updates:** `git pull && docker compose up -d --build`.
- **Rate limiting:** tune `RATE_LIMIT_PER_MINUTE`. For multi-instance setups,
  move the limiter to Redis.
- **Cert renewal:** automate `certbot renew` and re-copy certs (or mount the
  Let's Encrypt live directory directly), then `docker compose restart nginx`.

---

## 9. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `koha_reachable: false` | Wrong `KOHA_BASE_URL`, creds, or firewall | `curl` the Koha REST API from the host; check `KOHA_AUTH_METHOD` |
| 503 from `/api/chat` | AI provider key/model wrong or unreachable | Check `OPENAI_API_KEY` / `OLLAMA_BASE_URL`; read backend logs |
| Answer not streaming | Buffering enabled in a proxy/CDN | Disable response buffering; keep `proxy_buffering off` |
| Widget button missing | OPACUserJS not saved or wrong `ASSISTANT_HOST` | Re-check the pasted snippet and browser console |
| CORS errors in console | OPAC origin not allowed | Add it to `CORS_ALLOW_ORIGINS` and restart backend |
| Self-signed Koha cert errors | TLS verification | Set `KOHA_VERIFY_SSL=false` (dev only) or install the CA |
