"""Local tests for the dependency-free common helpers."""

import json
from datetime import datetime, timedelta

import pytest

from lanka_fresh_common.config import required_env
from lanka_fresh_common.http import json_response
from lanka_fresh_common.serialization import canonical_json, sha256_json
from lanka_fresh_common.time_utils import utc_timestamp


def test_required_env_present(monkeypatch):
    monkeypatch.setenv("LF_TEST_CONFIG", "configured")
    assert required_env("LF_TEST_CONFIG") == "configured"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_required_env_missing_or_blank(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("LF_TEST_CONFIG", raising=False)
    else:
        monkeypatch.setenv("LF_TEST_CONFIG", value)
    with pytest.raises(RuntimeError, match="LF_TEST_CONFIG"):
        required_env("LF_TEST_CONFIG")


def test_canonical_json_is_deterministic():
    first = {"quantity": 2, "productId": "PROD-001"}
    second = {"productId": "PROD-001", "quantity": 2}
    assert canonical_json(first) == canonical_json(second)
    assert sha256_json(first) == sha256_json(second)
    assert len(sha256_json(first)) == 64
    assert sha256_json(first) != sha256_json({**first, "quantity": 3})


def test_canonical_json_rejects_nonfinite_values():
    with pytest.raises(ValueError):
        canonical_json({"quantity": float("nan")})


def test_json_response_matches_lambda_proxy_contract():
    response = json_response(201, {"status": "PENDING_PAYMENT"})
    assert response["statusCode"] == 201
    assert response["headers"]["Content-Type"].startswith("application/json")
    assert response["isBase64Encoded"] is False
    assert json.loads(response["body"]) == {"status": "PENDING_PAYMENT"}


def test_utc_timestamp_is_timezone_aware():
    timestamp = utc_timestamp()
    assert timestamp.endswith("Z")
    parsed = datetime.fromisoformat(timestamp)
    assert parsed.utcoffset() == timedelta(0)
