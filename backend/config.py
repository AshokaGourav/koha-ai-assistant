"""
Centralised, environment-driven configuration for the Koha AI Assistant.

All configuration values are externalised. Nothing that could change between
environments (URLs, API keys, model names, timeouts, CORS origins) is hard-coded.
Values are read from environment variables / a `.env` file via pydantic-settings.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Annotated, List, Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # General application
    # ------------------------------------------------------------------ #
    app_name: str = "Koha AI Assistant"
    environment: Literal["development", "staging", "production"] = "development"
    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8000

    # ------------------------------------------------------------------ #
    # Koha REST API
    # ------------------------------------------------------------------ #
    # Base URL where the Koha REST API (/api/v1) is served. On many installs
    # this is the staff interface, e.g. http://localhost:8080.
    koha_base_url: str = Field(default="http://localhost:8080")
    # REST path prefix. Koha exposes its public REST API under /api/v1
    koha_api_path: str = "/api/v1"
    # Base URL of the PUBLIC OPAC (where opac-search.pl and opac-detail.pl live).
    # Often a DIFFERENT port/host from the REST API (e.g. http://localhost on
    # port 80). If unset, falls back to koha_base_url. Used for the search
    # engine query and for building human-facing record links.
    koha_opac_base_url: Optional[str] = None

    # Authentication mode: "apikey" (client_id/secret basic) or "oauth" (client credentials)
    koha_auth_method: Literal["apikey", "oauth", "none"] = "apikey"
    koha_client_id: Optional[str] = None
    koha_client_secret: Optional[str] = None
    # For a simple patron API key (Koha >= 22.11 supports this on some builds)
    koha_api_key: Optional[str] = None

    # Networking
    koha_timeout_seconds: float = 15.0
    koha_max_retries: int = 3
    koha_retry_backoff_seconds: float = 0.5
    # Verify TLS certificates (set False only for self-signed dev instances)
    koha_verify_ssl: bool = True
    # Default number of results to request from Koha per search
    koha_page_size: int = 20
    koha_max_results: int = 50

    # Use Koha's full catalog search engine (OPAC search / Zebra / Elasticsearch)
    # for subject/keyword recall. When True, the assistant queries the same
    # index as the OPAC search box, then fetches record details via REST. When
    # it returns nothing (e.g. a brand-new record not yet indexed), the client
    # falls back to the live-database /biblios title/author search.
    koha_use_search_engine: bool = True
    koha_opac_search_path: str = "/cgi-bin/koha/opac-search.pl"
    # Performance: only fetch full detail+availability for the top N hits, and
    # do so in parallel. Lower = faster. This bounds the number of Koha calls.
    koha_detail_limit: int = 8
    koha_detail_concurrency: int = 6

    # ------------------------------------------------------------------ #
    # AI provider
    # ------------------------------------------------------------------ #
    # Configurable provider: OpenAI, local Ollama/Llama 3, or Google Gemini.
    ai_provider: Literal["openai", "ollama", "gemini"] = "openai"
    ai_model: str = "gpt-5"
    ai_temperature: float = 0.2
    ai_max_tokens: int = 600
    ai_request_timeout: float = 60.0
    # Use the LLM to translate NL -> structured query. Off by default: the fast
    # local heuristic feeds the search engine directly, saving one LLM call per
    # request (a big speed win on CPU). Set true if you want richer parsing.
    ai_use_llm_translation: bool = False
    # Keep the local model resident in memory between requests (Ollama).
    ai_keep_alive: str = "24h"

    # OpenAI
    openai_api_key: Optional[str] = None
    openai_base_url: Optional[str] = None  # override for Azure/proxy; None -> default

    # Ollama (future replacement with Llama 3)
    ollama_base_url: str = "http://localhost:11434"

    # Google AI Studio (Gemini) — fast cloud provider. Get a key at
    # https://aistudio.google.com/apikey . Used when AI_PROVIDER=gemini.
    gemini_api_key: Optional[str] = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"

    # ------------------------------------------------------------------ #
    # Sessions / conversation memory
    # ------------------------------------------------------------------ #
    session_ttl_seconds: int = 60 * 60  # 1 hour idle expiry
    session_max_turns: int = 20         # trim history to last N turns
    # Optional Redis for shared multi-worker session state. If unset, uses in-memory.
    redis_url: Optional[str] = None

    # ------------------------------------------------------------------ #
    # Security / rate limiting / CORS
    # ------------------------------------------------------------------ #
    # Comma-separated list of allowed origins for CORS (the OPAC origin(s)).
    # `NoDecode` stops pydantic-settings from trying to JSON-parse the env value,
    # so a plain string like "https://a.org,https://b.org" is accepted and split
    # by the validator below (a JSON array also still works).
    cors_allow_origins: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: ["*"]
    )
    rate_limit_per_minute: int = 30
    max_query_length: int = 500

    @field_validator("cors_allow_origins", mode="before")
    @classmethod
    def _split_origins(cls, value):
        """Allow CORS origins to be supplied as a comma-separated string."""
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    # ------------------------------------------------------------------ #
    # Derived helpers
    # ------------------------------------------------------------------ #
    @property
    def koha_api_url(self) -> str:
        """Fully-qualified Koha REST API base, e.g. https://host/api/v1"""
        return f"{self.koha_base_url.rstrip('/')}{self.koha_api_path}"

    @property
    def koha_opac_url(self) -> str:
        """Public OPAC base for the search engine and human-facing links."""
        return (self.koha_opac_base_url or self.koha_base_url).rstrip("/")


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor (import-safe, single instance per process)."""
    return Settings()
