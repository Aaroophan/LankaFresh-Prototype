"""Order-owned validation, persisted state and stable event identity."""
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from lanka_fresh_common.serialization import sha256_json

PENDING = "PENDING_STOCK"
ACCEPTED = "PENDING_PAYMENT"
REJECTED = "REJECTED"
REJECTION_CODES = ("INSUFFICIENT_STOCK", "PRODUCT_NOT_FOUND")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", re.ASCII)
MAX_QUANTITY = 10**38 - 1


class InvalidRequest(ValueError):
    """Public request cannot identify a valid order."""


class InvalidRecord(RuntimeError):
    """Persisted order violates the Order Management contract."""


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


@dataclass(frozen=True)
class OrderRequest:
    key: str
    customer_id: str
    product_id: str
    quantity: int

    def __post_init__(self) -> None:
        if not all(valid_id(v) for v in (self.key, self.customer_id, self.product_id)):
            raise InvalidRequest("Idempotency-Key, customerId and productId must be 1-128 ASCII identifier characters.")
        if type(self.quantity) is not int or not 1 <= self.quantity <= MAX_QUANTITY:
            raise InvalidRequest("quantity must be a positive integer of at most 38 digits.")

    @classmethod
    def from_body(cls, key: Any, body: Any) -> "OrderRequest":
        if not isinstance(body, dict) or set(body) != {"customerId", "productId", "quantity"}:
            raise InvalidRequest("Expected customerId, productId and quantity.")
        return cls(key, body["customerId"], body["productId"], body["quantity"])

    @property
    def order_id(self) -> str:
        # Single trusted academic API namespace; the key is not scoped by customer.
        return "ORD-" + sha256_json(self.key)

    @property
    def reservation_id(self) -> str:
        return "RES-" + self.order_id

    @property
    def event_id(self) -> str:
        return "evt-" + self.order_id + "-placed"

    @property
    def request_hash(self) -> str:
        return sha256_json(self.fields())

    def fields(self) -> dict[str, Any]:
        return {"customerId": self.customer_id, "productId": self.product_id, "quantity": self.quantity}

    def inventory_event(self) -> dict[str, Any]:
        return {"action": "reserve", "orderId": self.order_id,
                "productId": self.product_id, "quantity": self.quantity}


@dataclass(frozen=True)
class Order:
    request: OrderRequest
    status: str
    created_at: str
    updated_at: str
    rejection_code: str | None = None

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> "Order":
        try:
            quantity = item["quantity"]
            if isinstance(quantity, Decimal) and quantity.is_finite() and quantity == quantity.to_integral_value():
                quantity = int(quantity)
            request = OrderRequest(item["idempotencyKey"], item["customerId"], item["productId"], quantity)
            status = item["status"]
            created_at, updated_at = item["createdAt"], item["updatedAt"]
            if (item["orderId"] != request.order_id or item["requestHash"] != request.request_hash
                or status not in (PENDING, ACCEPTED, REJECTED)
                or not isinstance(created_at, str) or not created_at
                or not isinstance(updated_at, str) or not updated_at):
                raise ValueError("Invalid order identity, state or timestamp.")
            if status == ACCEPTED:
                if item.get("reservationId") != request.reservation_id or "rejectionCode" in item:
                    raise ValueError("Invalid accepted order.")
            elif "reservationId" in item:
                raise ValueError("Unexpected reservation.")
            if status == REJECTED:
                if item.get("rejectionCode") not in REJECTION_CODES:
                    raise ValueError("Invalid rejection code.")
            elif "rejectionCode" in item:
                raise ValueError("Unexpected rejection code.")
            return cls(request, status, created_at, updated_at, item.get("rejectionCode"))
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidRecord("Invalid stored order.") from exc

    @classmethod
    def intent(cls, request: OrderRequest, now: str) -> "Order":
        return cls(request, PENDING, now, now)

    def item(self) -> dict[str, Any]:
        value = {"orderId": self.request.order_id, "idempotencyKey": self.request.key,
                 "requestHash": self.request.request_hash, **self.request.fields(),
                 "status": self.status, "createdAt": self.created_at, "updatedAt": self.updated_at}
        if self.status == ACCEPTED:
            value["reservationId"] = self.request.reservation_id
        if self.status == REJECTED:
            value["rejectionCode"] = self.rejection_code
        return value

    def public(self) -> dict[str, Any]:
        return {key: value for key, value in self.item().items()
                if key not in ("idempotencyKey", "requestHash")}

    def accepted(self, now: str) -> "Order":
        return Order(self.request, ACCEPTED, self.created_at, now)

    def rejected(self, now: str, code: str) -> "Order":
        if code not in REJECTION_CODES:
            raise ValueError("Not a definitive inventory rejection.")
        return Order(self.request, REJECTED, self.created_at, now, code)

    def outbox_item(self) -> dict[str, Any]:
        if self.status != ACCEPTED:
            raise ValueError("Only accepted orders produce OrderPlaced.")
        request = self.request
        return {
            "eventId": request.event_id,
            "eventType": "OrderPlaced",
            "schemaVersion": 1,
            "aggregateId": request.order_id,
            "aggregateVersion": 1,
            "correlationId": request.key,
            "causationId": request.key,
            "occurredAt": self.updated_at,
            "createdAt": self.updated_at,
            "payload": {"orderId": request.order_id, **request.fields(),
                        "reservationId": request.reservation_id, "status": ACCEPTED},
            "status": "PENDING",
            "attemptCount": 0,
        }
