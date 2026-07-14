"""Shared test fixtures. Ensures the backend package root is importable."""
import os
import sys

import pytest

# Make `config`, `services`, etc. importable when running pytest from anywhere.
BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

# Minimal env so Settings() validates without a real .env.
os.environ.setdefault("KOHA_BASE_URL", "http://koha.test")
os.environ.setdefault("KOHA_AUTH_METHOD", "none")
os.environ.setdefault("AI_PROVIDER", "openai")
os.environ.setdefault("OPENAI_API_KEY", "test-key")


@pytest.fixture
def settings():
    from config import Settings

    return Settings(
        koha_base_url="http://koha.test",
        koha_auth_method="none",
        ai_provider="openai",
        openai_api_key="test-key",
        koha_page_size=5,
        koha_max_results=5,
    )
