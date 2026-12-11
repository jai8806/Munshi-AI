"""Bill image -> structured fields, using Gemini vision with a JSON schema.

The model transcribes. It does not add, multiply or fill gaps: validators do the maths.
"""
from __future__ import annotations

from typing import Protocol

from app.config import get_settings
from app.models import BillExtraction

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


class GeminiExtractor:
    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        from google import genai
        s = get_settings()
        self.client = genai.Client(api_key=api_key or s.gemini_api_key)
        self.model = model or s.gemini_model

    def __call__(self, image: bytes, mime_type: str) -> BillExtraction:
        from google.genai import types
        try:
            resp = self.client.models.generate_content(
                model=self.model,
                contents=[types.Part.from_bytes(data=image, mime_type=mime_type), PROMPT],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=BillExtraction,
                    temperature=0,
                ),
            )
        except Exception as e:  # network, quota, safety block
            raise ExtractionError(f"Gemini call failed: {e}") from e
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
