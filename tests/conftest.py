import pytest

from app.db import MemoryStore


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main
    from app import whatsapp

    from tests.test_pipeline import FakeExtractor, extraction, png

    sent = []
    store = MemoryStore()
    monkeypatch.setattr(whatsapp, "send_text", lambda to, body: sent.append((to, body)))
    monkeypatch.setattr(whatsapp, "download_media", lambda mid: (png(5), "image/png"))
    import app.api as api
    monkeypatch.setattr(main, "get_store", lambda: store)
    monkeypatch.setattr(api, "get_store", lambda: store)
    monkeypatch.setattr(main, "get_extractor", lambda: FakeExtractor(extraction()))
    main._seen.clear()
    c = TestClient(main.app)
    c.sent, c.store = sent, store
    return c
