"""API Gateway REST API Lambda proxy response helper."""

from typing import Any

from .serialization import canonical_json


def json_response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    """Create a JSON proxy response; body values must be JSON-compatible."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "isBase64Encoded": False,
        "body": canonical_json(body),
    }
