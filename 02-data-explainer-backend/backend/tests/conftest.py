import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch):
    db_dir = tempfile.mkdtemp()
    db_path = os.path.join(db_dir, "test.db")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", os.path.join(db_dir, "uploads"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("AI_FALLBACK_TO_TEMPLATES", "true")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    # Settings are cached with lru_cache; clear it so the new env vars apply.
    from app.config import get_settings

    get_settings.cache_clear()

    from app.main import app

    with TestClient(app) as c:
        yield c

    get_settings.cache_clear()
