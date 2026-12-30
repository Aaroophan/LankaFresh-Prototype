"""Stable JSON serialization for request fingerprints and API responses."""

import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    """Serialize JSON-compatible data deterministically.

    Validate and normalize domain input before using this for idempotency.
    DynamoDB Decimal values must be explicitly normalized by their caller.
    """
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_json(value: Any) -> str:
    """Return a deterministic SHA-256 fingerprint of JSON-compatible data."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
