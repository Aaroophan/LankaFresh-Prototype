"""Order-owned DynamoDB adapter. No Inventory table access."""
from typing import Any, Iterator

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import BotoCoreError, ClientError

from order_management.models import Order, OrderRequest, PENDING, ACCEPTED, REJECTED

_SER = TypeSerializer()
_DES = TypeDeserializer()
SDK_ERRORS = (ClientError, BotoCoreError)


def encode(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _SER.serialize(value) for key, value in item.items()}


def decode(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _DES.deserialize(value) for key, value in item.items()}


class OrderRepository:
    def __init__(self, client: Any, orders_table: str, outbox_table: str) -> None:
        if not orders_table or not outbox_table or orders_table == outbox_table:
            raise ValueError("Distinct Orders and Order Outbox tables are required.")
        self.client = client
        self.orders_table = orders_table
        self.outbox_table = outbox_table

    def get(self, order_id: str) -> Order | None:
        response = self.client.get_item(TableName=self.orders_table,
                                        Key=encode({"orderId": order_id}), ConsistentRead=True)
        item = response.get("Item")
        return Order.from_item(decode(item)) if item else None

    def ensure_intent(self, request: OrderRequest, now: str) -> Order:
        existing = self.get(request.order_id)
        if existing is not None:
            return existing
        intent = Order.intent(request, now)
        try:
            self.client.put_item(TableName=self.orders_table, Item=encode(intent.item()),
                                 ConditionExpression="attribute_not_exists(orderId)")
            return intent
        except SDK_ERRORS:
            # The conditional write may have lost a race or its response.
            # Never call Inventory until an intent is confirmed durable.
            existing = self.get(request.order_id)
            if existing is not None:
                return existing
            raise

    def transition(self, order: Order) -> None:
        """CAS terminal state; acceptance and outbox are one atomic transaction."""
        if order.status not in (ACCEPTED, REJECTED):
            raise ValueError("Expected a terminal state for this prototype slice.")
        names = {"#status": "status", "#hash": "requestHash", "#updated": "updatedAt"}
        values = {":pending": PENDING, ":hash": order.request.request_hash,
                  ":status": order.status, ":updated": order.updated_at}
        update = "SET #status = :status, #updated = :updated"
        if order.status == ACCEPTED:
            names["#reservation"] = "reservationId"
            values[":reservation"] = order.request.reservation_id
            update += ", #reservation = :reservation"
        else:
            names["#rejection"] = "rejectionCode"
            values[":rejection"] = order.rejection_code
            update += ", #rejection = :rejection"
        operation = {
            "TableName": self.orders_table, "Key": encode({"orderId": order.request.order_id}),
            "ConditionExpression": "#status = :pending AND #hash = :hash",
            "UpdateExpression": update, "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": encode(values),
        }
        if order.status == ACCEPTED:
            self.client.transact_write_items(TransactItems=[
                {"Update": operation},
                {"Put": {"TableName": self.outbox_table, "Item": encode(order.outbox_item()),
                         "ConditionExpression": "attribute_not_exists(eventId)"}},
            ])
        else:
            self.client.update_item(**operation)

    def pending_pages(self) -> Iterator[list[dict[str, Any]]]:
        """Paginated, filtered scan for the deliberately small prototype."""
        args = {
            "TableName": self.orders_table, "ConsistentRead": True, "Limit": 25,
            "FilterExpression": "#status = :pending",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": encode({":pending": PENDING}),
        }
        while True:
            response = self.client.scan(**args)
            yield [decode(item) for item in response.get("Items", [])]
            cursor = response.get("LastEvaluatedKey")
            if not cursor:
                break
            args["ExclusiveStartKey"] = cursor
