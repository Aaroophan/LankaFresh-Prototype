"""Inventory's internal request and stock/decision record contract."""
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from lanka_fresh_common.serialization import sha256_json

# DynamoDB supports at most 38 significant decimal digits.
MAX_QUANTITY = 10**38 - 1
LOCATION_ID = "STORE-001"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", re.ASCII)


class InvalidRequest(ValueError):
    """The request cannot identify a valid reservation operation."""


class InvalidRecord(RuntimeError):
    """Stored inventory is malformed; never classify this as a stock rejection."""


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def valid_quantity(value: Any) -> bool:
    return type(value) is int and 1 <= value <= MAX_QUANTITY


@dataclass(frozen=True)
class ReservationRequest:
    order_id: str
    product_id: str
    quantity: int

    def __post_init__(self) -> None:
        if not valid_id(self.order_id) or not valid_id(self.product_id):
            raise InvalidRequest("orderId and productId must be 1-128 ASCII identifier characters.")
        if not valid_quantity(self.quantity):
            raise InvalidRequest("quantity must be a positive integer of at most 38 digits.")

    @classmethod
    def from_event(cls, event: Any) -> "ReservationRequest":
        if not isinstance(event, dict) or set(event) != {"action", "orderId", "productId", "quantity"}:
            raise InvalidRequest("Expected action, orderId, productId and quantity.")
        if event["action"] != "reserve":
            raise InvalidRequest("Unsupported inventory action.")
        return cls(event["orderId"], event["productId"], event["quantity"])

    @property
    def decision_key(self) -> str:
        return f"RESERVATION#{self.order_id}"

    @property
    def stock_key(self) -> str:
        return f"STOCK#{self.product_id}"

    @property
    def reservation_id(self) -> str:
        return f"RES-{self.order_id}"

    @property
    def request_hash(self) -> str:
        return sha256_json(self.fields())

    def fields(self) -> dict[str, Any]:
        return {"orderId": self.order_id, "productId": self.product_id, "quantity": self.quantity}


def stock_count(value: Any) -> int:
    """Accept only exact non-negative integer counts read from DynamoDB."""
    if type(value) is int:
        result = value
    elif isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        result = int(value)
    else:
        raise InvalidRecord("Stock/decision quantity is not an integer.")
    if not 0 <= result <= MAX_QUANTITY:
        raise InvalidRecord("Stock/decision quantity is out of range.")
    return result


@dataclass(frozen=True)
class Stock:
    on_hand: int
    available: int
    reserved: int

    @classmethod
    def from_item(cls, product_id: str, item: dict[str, Any]) -> "Stock":
        if (item.get("pk") != f"STOCK#{product_id}"
            or item.get("productId") != product_id
            or item.get("locationId") != LOCATION_ID):
            raise InvalidRecord("Stock identity does not match the prototype location/product.")
        stock = cls(
            stock_count(item.get("onHandQuantity")),
            stock_count(item.get("availableQuantity")),
            stock_count(item.get("reservedQuantity")),
        )
        if stock.available + stock.reserved != stock.on_hand:
            raise InvalidRecord("Stock counters violate available + reserved = onHand.")
        return stock
