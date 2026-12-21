"""Replace secrets (and their common encodings) in text with ********."""
import json
from typing import Iterable, Set
from urllib.parse import quote, quote_plus

MASK = "********"


def secret_variants(secret: str) -> Set[str]:
    """The secret as it may appear raw, URL-encoded, JSON-escaped or repr-escaped."""
    if not secret:
        return set()
    variants = {
        secret,
        quote(secret, safe=""),
        quote(secret),
        quote_plus(secret),
        json.dumps(secret)[1:-1],
        json.dumps(secret, ensure_ascii=False)[1:-1],
        repr(secret)[1:-1],
    }
    return {v for v in variants if v}


def mask_secrets(text: str, secrets: Iterable[str]) -> str:
    """Longest variants first so a variant that contains another is fully removed."""
    if not text:
        return text
    variants: Set[str] = set()
    for secret in secrets:
        variants |= secret_variants(secret)
    for variant in sorted(variants, key=len, reverse=True):
        text = text.replace(variant, MASK)
    return text
