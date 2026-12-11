"""Loads app/rules.json once. Every rate, threshold and due date comes from here."""
import json
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

RULES_PATH = Path(__file__).with_name("rules.json")


@lru_cache(maxsize=1)
def load_rules() -> dict:
    with RULES_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def valid_rates() -> set[Decimal]:
    return {Decimal(str(r)) for r in load_rules()["gst_rates"]["valid"]}


def legacy_rates() -> set[Decimal]:
    return {Decimal(str(r)) for r in load_rules()["gst_rates"]["legacy"]}


def tax_tolerance() -> Decimal:
    return Decimal(load_rules()["validation"]["tax_tolerance_rupees"])


def confidence_threshold() -> float:
    return float(load_rules()["validation"]["confidence_threshold"])


def critical_fields() -> list[str]:
    return list(load_rules()["validation"]["critical_fields"])


def image_hash_max_distance() -> int:
    return int(load_rules()["validation"]["image_hash_max_distance"])
