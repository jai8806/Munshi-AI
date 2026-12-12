"""Bill image -> structured fields, using Gemini vision with a JSON schema.

The model transcribes. It does not add, multiply or fill gaps: validators do the maths.
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Protocol

from app.config import get_settings
from app.models import BillExtraction

log = logging.getLogger(__name__)

# Temporary failures worth another try: rate limit, server error, "model is experiencing high demand".
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
RETRY_DELAYS = (2.0, 5.0)   # seconds before the 2nd and 3rd attempt on the same model
CALL_TIMEOUT_MS = 45_000    # one Gemini call; a bill normally takes 5-15 s

PROMPT = """You are reading a photo of an Indian purchase bill / GST tax invoice for a small shop's bookkeeping.

Transcribe what is printed or handwritten. Rules:
- Copy numbers exactly as written. Do NOT calculate, add up or infer any amount that is not on the bill; use null instead.
- supplier = the seller who issued the bill (usually at the top). buyer = "Bill to" / "Billed to" party.
- GSTINs are 15 characters. Copy them character by character; do not correct them.
- invoice_date as YYYY-MM-DD. Indian bills write day first (05/11/26 = 2026-11-05).
- tax_lines: one entry per GST rate. rate_percent is the total rate (CGST 9% + SGST 9% = 18).
- is_tax_invoice = false for estimates, quotations, delivery challans and non-GST cash memos.
- confidence: for each field, 0.0-1.0, how sure you are you read it correctly. Use below 0.8 when the
  text is faded, handwritten and ambiguous, cut off, or you had to guess between characters.
- notes: mention anything unreadable or odd.
"""


class Extractor(Protocol):
    def __call__(self, image: bytes, mime_type: str) -> BillExtraction: ...


class ExtractionError(Exception):
    pass


def is_retryable(e: Exception) -> bool:
    import httpx
    if isinstance(e, httpx.TransportError):     # timeouts, dropped connections
        return True
    return getattr(e, "code", None) in RETRYABLE_STATUS   # google.genai.errors.APIError carries .code


class GeminiExtractor:
    """Calls GEMINI_MODEL, retrying temporary errors; then GEMINI_FALLBACK_MODEL the same way.

    Bills are processed in a background task, so waiting a few seconds here never blocks the webhook.
    A permanent error (bad key, bad request) fails at once: retrying would only delay the reply.
    """

    def __init__(self, api_key: str | None = None, model: str | None = None,
                 fallback_model: str | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        from google import genai
        from google.genai import types
        s = get_settings()
        # The SDK's own retries are switched off: they back off up to a minute per call and would
        # multiply with ours. Ours are bounded and move on to the fallback model.
        self.client = genai.Client(api_key=api_key or s.gemini_api_key, http_options=types.HttpOptions(
            timeout=CALL_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1)))
        self.model = model or s.gemini_model
        fallback = s.gemini_fallback_model if fallback_model is None else fallback_model
        self.models = [self.model] + ([fallback] if fallback and fallback != self.model else [])
        self.sleep = sleep

    def _generate(self, model: str, image: bytes, mime_type: str):
        from google.genai import types
        return self.client.models.generate_content(
            model=model,
            contents=[types.Part.from_bytes(data=image, mime_type=mime_type), PROMPT],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=BillExtraction,
                temperature=0,
            ),
        )

    def _call(self, image: bytes, mime_type: str):
        last: Exception | None = None
        for model in self.models:
            for attempt, delay in enumerate((0.0, *RETRY_DELAYS), start=1):
                if delay:
                    self.sleep(delay)
                try:
                    return self._generate(model, image, mime_type)
                except Exception as e:  # network, quota, overload, safety block
                    last = e
                    if not is_retryable(e):
                        raise ExtractionError(f"Gemini call failed: {e}") from e
                    log.warning("Gemini %s attempt %d/%d failed: %s", model, attempt, 1 + len(RETRY_DELAYS), str(e)[:120])
        raise ExtractionError(f"Gemini call failed after retries on {', '.join(self.models)}: {last}") from last

    def __call__(self, image: bytes, mime_type: str) -> BillExtraction:
        resp = self._call(image, mime_type)
        if isinstance(resp.parsed, BillExtraction):
            return resp.parsed
        if resp.text:
            try:
                return BillExtraction.model_validate_json(resp.text)
            except ValueError as e:
                raise ExtractionError(f"Gemini returned unparseable JSON: {resp.text[:200]}") from e
        raise ExtractionError("Gemini returned no content")


_extractor: GeminiExtractor | None = None


def get_extractor() -> Extractor:
    global _extractor
    if _extractor is None:
        _extractor = GeminiExtractor()
    return _extractor
