"""Validate the persisted OrderPlaced contract and construct its wire envelope."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from lanka_fresh_common.serialization import sha256_json

PENDING = "PENDING"
PUBLISHING = "PUBLISHING"
PUBLISHED = "PUBLISHED"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", re.ASCII)


class InvalidEvent(RuntimeError):
    """A durable record or stream notification violates the contract."""


def identifier(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def integer(value: Any, *, minimum: int = 0) -> int:
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        # Reject out-of-range values before converting arbitrary exponents.
        if not minimum <= value <= 10**38 - 1:
            raise InvalidEvent("Invalid event number.")
        value = int(value)
    if type(value) is not int or not minimum <= value <= 10**38 - 1:
        raise InvalidEvent("Invalid event number.")
    return value


def utc_string(value: Any) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise InvalidEvent("Expected UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise InvalidEvent("Invalid UTC timestamp.") from exc
    if parsed.utcoffset() != timedelta(0):
        raise InvalidEvent("Expected UTC timestamp.")
    return value


@dataclass(frozen=True)
class OutboxEvent:
    event_id: str
    detail: dict[str, Any]
    status: str
    attempt_count: int
    lease_token: str | None = None
    lease_until: int | None = None

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> "OutboxEvent":
        try:
            event_id = item["eventId"]
            aggregate_id = item["aggregateId"]
            correlation = item["correlationId"]
            payload = item["payload"]
            status = item["status"]
            if not identifier(correlation):
                raise InvalidEvent("Invalid correlation identifier.")
            expected_order = "ORD-" + sha256_json(correlation)
            if (aggregate_id != expected_order or event_id != "evt-" + expected_order + "-placed"
                or item["eventType"] != "OrderPlaced" or integer(item["schemaVersion"]) != 1
                or integer(item["aggregateVersion"]) != 1 or item["causationId"] != correlation):
                raise InvalidEvent("Invalid event identity or version.")
            occurred_at = utc_string(item["occurredAt"])
            if utc_string(item["createdAt"]) != occurred_at:
                raise InvalidEvent("Invalid event creation time.")
            if (not isinstance(payload, dict)
                or set(payload) != {"orderId", "customerId", "productId", "quantity", "reservationId", "status"}
                or payload["orderId"] != expected_order
                or not identifier(payload["customerId"]) or not identifier(payload["productId"])
                or payload["reservationId"] != "RES-" + expected_order
                or payload["status"] != "PENDING_PAYMENT"):
                raise InvalidEvent("Invalid OrderPlaced payload.")
            quantity = integer(payload["quantity"], minimum=1)
            attempts = integer(item["attemptCount"])
            token = item.get("leaseToken")
            lease_until = None
            if status == PUBLISHING:
                if not identifier(token) or attempts < 1:
                    raise InvalidEvent("Invalid publication claim.")
                lease_until = integer(item["leaseUntil"], minimum=1)
            elif status in (PENDING, PUBLISHED):
                if "leaseToken" in item or "leaseUntil" in item:
                    raise InvalidEvent("Unexpected publication claim.")
            else:
                raise InvalidEvent("Invalid publication state.")
            if status == PUBLISHED:
                outer_id = item.get("eventBridgeEventId")
                if attempts < 1 or not isinstance(outer_id, str) or not outer_id.strip():
                    raise InvalidEvent("Invalid publication confirmation.")
                utc_string(item["publishedAt"])
            elif "publishedAt" in item or "eventBridgeEventId" in item:
                raise InvalidEvent("Unexpected publication confirmation.")
            detail = {
                "version": 1,
                "eventId": event_id,
                "eventType": "OrderPlaced",
                "aggregateId": aggregate_id,
                "correlationId": correlation,
                "occurredAt": occurred_at,
                "payload": {**payload, "quantity": quantity},
            }
            return cls(event_id, detail, status, attempts, token, lease_until)
        except (KeyError, TypeError) as exc:
            raise InvalidEvent("Malformed outbox record.") from exc

    def eligible(self, now: int) -> bool:
        return self.status == PENDING or (
            self.status == PUBLISHING and self.lease_until is not None and self.lease_until <= now
        )
