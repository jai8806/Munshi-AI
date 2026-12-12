"""Gemini retry and fallback, offline: the client is replaced by a fake that fails as scripted."""
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors

from app.extract import ExtractionError, GeminiExtractor
from app.models import BillExtraction


def overloaded():
    return errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE",
                                              "message": "This model is currently experiencing high demand."}})


def bad_key():
    return errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                              "message": "API key not valid."}})


def ok():
    return SimpleNamespace(parsed=BillExtraction(supplier_name="Mysore Provision Stores", total_amount=13356),
                           text=None)


class FakeModels:
    def __init__(self, script):
        self.script = list(script)   # each item: an exception to raise or a response to return
        self.calls = []              # model names, in call order

    def generate_content(self, *, model, contents, config):
        self.calls.append(model)
        r = self.script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def extractor(script, fallback="gemini-2.5-flash"):
    ext = GeminiExtractor(api_key="test", model="gemini-3.8-flash", fallback_model=fallback,
                          sleep=lambda s: slept.append(s))
    ext.client = SimpleNamespace(models=FakeModels(script))
    return ext


slept: list[float] = []


@pytest.fixture(autouse=True)
def _clear():
    slept.clear()


def test_overload_retried_then_succeeds():
    ext = extractor([overloaded(), ok()])
    assert ext(b"img", "image/png").total_amount == 13356
    assert ext.client.models.calls == ["gemini-3.8-flash", "gemini-3.8-flash"]
    assert slept == [2.0]


def test_falls_back_to_second_model_after_retries():
    ext = extractor([overloaded(), overloaded(), overloaded(), ok()])
    assert ext(b"img", "image/png").supplier_name == "Mysore Provision Stores"
    assert ext.client.models.calls == ["gemini-3.8-flash"] * 3 + ["gemini-2.5-flash"]


def test_network_error_retried():
    ext = extractor([httpx.ReadTimeout("timed out"), ok()])
    assert ext(b"img", "image/png").total_amount == 13356


def test_bad_key_fails_at_once():
    ext = extractor([bad_key()])
    with pytest.raises(ExtractionError, match="API key not valid"):
        ext(b"img", "image/png")
    assert ext.client.models.calls == ["gemini-3.8-flash"]
    assert slept == []


def test_gives_up_after_both_models_overloaded():
    ext = extractor([overloaded()] * 6)
    with pytest.raises(ExtractionError, match="after retries on gemini-3.8-flash, gemini-2.5-flash"):
        ext(b"img", "image/png")
    assert len(ext.client.models.calls) == 6
    assert slept == [2.0, 5.0, 2.0, 5.0]


def test_no_fallback_when_disabled_or_same_model():
    assert extractor([], fallback="").models == ["gemini-3.8-flash"]
    assert extractor([], fallback="gemini-3.8-flash").models == ["gemini-3.8-flash"]
