"""DynamoDB adapter: each decision and its stock effect commit atomically."""
import logging
import random
import time
from typing import Any

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError, ConnectionError as AWSConnectionError, HTTPClientError

from inventory.models import InvalidRecord, InvalidRequest, LOCATION_ID, ReservationRequest, Stock, stock_count
from lanka_fresh_common.time_utils import utc_timestamp

LOG = logging.getLogger(__name__)
_SER = TypeSerializer()
_DES = TypeDeserializer()
_RETRYABLE = {
    "TransactionConflictException", "TransactionInProgressException",
    "ProvisionedThroughputExceededException", "ThrottlingException",
    "Throttling", "RequestLimitExceeded", "InternalServerError",
    "InternalServerErrorException", "ServiceUnavailable", "ServiceUnavailableException",
}
_RETRYABLE_REASONS = {
    "None", "ConditionalCheckFailed", "TransactionConflict",
    "ProvisionedThroughputExceeded", "ThrottlingError",
}


def encode(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _SER.serialize(value) for key, value in item.items()}


def decode(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _DES.deserialize(value) for key, value in item.items()}


def retryable(exc: ClientError) -> bool:
    code = exc.response.get("Error", {}).get("Code")
    if code == "TransactionCanceledException":
        # A cancellation may be a race or transient failure, not a stock verdict.
        reasons = exc.response.get("CancellationReasons") or []
        return all(reason.get("Code") in _RETRYABLE_REASONS for reason in reasons)
    return code in _RETRYABLE or exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") in (500, 502, 503, 504)


class InventoryRepository:
    """All reads/writes target one Inventory-owned table.

    An immutable decision item is the idempotency guard, including for
    definitive rejections. A conditional transaction prevents both a
    second decision for an order and a decision based on stale stock.
    """

    def __init__(self, client: Any, table_name: str, *, max_attempts: int = 4) -> None:
        if not table_name or max_attempts < 1:
            raise ValueError("A table name and at least one attempt are required.")
        self.client = client
        self.table_name = table_name
        self.max_attempts = max_attempts

    def get_item(self, pk: str) -> dict[str, Any] | None:
        response = self.client.get_item(
            TableName=self.table_name, Key=encode({"pk": pk}), ConsistentRead=True,
        )
        item = response.get("Item")
        return decode(item) if item else None

    @staticmethod
    def _result(request: ReservationRequest, item: dict[str, Any]) -> dict[str, Any]:
        if item.get("pk") != request.decision_key or item.get("orderId") != request.order_id:
            raise InvalidRecord("Reservation decision identity is invalid.")
        quantity = stock_count(item.get("quantity"))
        try:
            stored = ReservationRequest(request.order_id, item.get("productId"), quantity)
        except InvalidRequest as exc:
            raise InvalidRecord("Reservation decision has invalid request data.") from exc
        if item.get("requestHash") != stored.request_hash:
            raise InvalidRecord("Reservation decision fingerprint is invalid.")
        if stored != request:
            return {"status": "CONFLICT", "code": "IDEMPOTENCY_CONFLICT", "orderId": request.order_id}
        result = request.fields()
        if item.get("status") == "RESERVED" and item.get("reservationId") == request.reservation_id:
            return {**result, "status": "RESERVED", "reservationId": request.reservation_id}
        if item.get("status") == "REJECTED" and item.get("code") in ("INSUFFICIENT_STOCK", "PRODUCT_NOT_FOUND"):
            return {**result, "status": "REJECTED", "code": item["code"]}
        raise InvalidRecord("Reservation decision has an unsupported outcome.")

    def _transaction(self, request: ReservationRequest, item: dict[str, Any] | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        now = utc_timestamp()
        decision = {
            "pk": request.decision_key, **request.fields(),
            "requestHash": request.request_hash, "createdAt": now,
        }
        key = encode({"pk": request.stock_key})
        if item is None:
            decision.update(status="REJECTED", code="PRODUCT_NOT_FOUND")
            stock_action = {"ConditionCheck": {
                "TableName": self.table_name, "Key": key,
                "ConditionExpression": "attribute_not_exists(pk)",
            }}
        else:
            stock = Stock.from_item(request.product_id, item)
            names = {
                "#available": "availableQuantity", "#reserved": "reservedQuantity",
                "#onHand": "onHandQuantity", "#product": "productId", "#location": "locationId",
            }
            values = {
                ":available": stock.available, ":reserved": stock.reserved,
                ":onHand": stock.on_hand, ":product": request.product_id, ":location": LOCATION_ID,
                ":quantity": request.quantity,
            }
            condition = (
                "#available = :available AND #reserved = :reserved AND #onHand = :onHand "
                "AND #product = :product AND #location = :location"
            )
            if stock.available >= request.quantity:
                decision.update(status="RESERVED", reservationId=request.reservation_id)
                names["#updated"] = "updatedAt"
                values[":updated"] = now
                stock_action = {"Update": {
                    "TableName": self.table_name, "Key": key,
                    "ConditionExpression": condition + " AND #available >= :quantity",
                    "UpdateExpression": "SET #available = #available - :quantity, #reserved = #reserved + :quantity, #updated = :updated",
                    "ExpressionAttributeNames": names, "ExpressionAttributeValues": encode(values),
                }}
            else:
                decision.update(status="REJECTED", code="INSUFFICIENT_STOCK")
                stock_action = {"ConditionCheck": {
                    "TableName": self.table_name, "Key": key,
                    "ConditionExpression": condition + " AND #available < :quantity",
                    "ExpressionAttributeNames": names, "ExpressionAttributeValues": encode(values),
                }}
        put_decision = {"Put": {
            "TableName": self.table_name, "Item": encode(decision),
            "ConditionExpression": "attribute_not_exists(pk)",
        }}
        return [stock_action, put_decision], decision

    def reserve(self, request: ReservationRequest) -> dict[str, Any]:
        for attempt in range(self.max_attempts):
            try:
                existing = self.get_item(request.decision_key)
                if existing is not None:
                    return self._result(request, existing)
                stock = self.get_item(request.stock_key)
                actions, decision = self._transaction(request, stock)
                self.client.transact_write_items(TransactItems=actions)
                return self._result(request, decision)
            except ClientError as exc:
                if not retryable(exc):
                    raise
                LOG.warning("Inventory attempt needs reconciliation: orderId=%s code=%s",
                            request.order_id, exc.response.get("Error", {}).get("Code"))
            except (AWSConnectionError, HTTPClientError):
                LOG.warning("Inventory transport outcome uncertain: orderId=%s", request.order_id)
            if attempt + 1 < self.max_attempts:
                time.sleep(random.uniform(0, 0.025 * (2**attempt)))

        # Last chance to reconcile a successful transaction whose response
        # was lost. An absent record does NOT establish a failed operation.
        try:
            existing = self.get_item(request.decision_key)
            if existing is not None:
                return self._result(request, existing)
        except ClientError as exc:
            if not retryable(exc):
                raise
        except (AWSConnectionError, HTTPClientError):
            pass
        return {"status": "RETRYABLE", "code": "RESERVATION_UNCERTAIN", "orderId": request.order_id}
