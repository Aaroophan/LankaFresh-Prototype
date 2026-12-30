"""Conditional publication transitions in the Order-owned outbox table only."""

from typing import Any, Iterator

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from outbox_publisher.models import InvalidEvent, OutboxEvent, PENDING, PUBLISHING, PUBLISHED

_SER = TypeSerializer()
_DES = TypeDeserializer()
LEASE_SECONDS = 120


def encode(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _SER.serialize(value) for key, value in item.items()}


def decode(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _DES.deserialize(value) for key, value in item.items()}


def conditional_failure(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


class OutboxRepository:
    def __init__(self, client: Any, table: str) -> None:
        if not table:
            raise ValueError("Outbox table is required.")
        self.client = client
        self.table = table

    def get(self, event_id: str) -> OutboxEvent | None:
        response = self.client.get_item(
            TableName=self.table, Key=encode({"eventId": event_id}), ConsistentRead=True
        )
        item = response.get("Item")
        if not item:
            return None
        event = OutboxEvent.from_item(decode(item))
        if event.event_id != event_id:
            raise InvalidEvent("Outbox key mismatch.")
        return event

    def claim(self, event_id: str, token: str, now: int) -> OutboxEvent | None:
        """Only one worker can claim a pending or expired event at a time."""
        try:
            response = self.client.update_item(
                TableName=self.table, Key=encode({"eventId": event_id}),
                ConditionExpression=(
                    "attribute_exists(eventId) AND "
                    "(#status = :pending OR (#status = :publishing AND #lease <= :now))"
                ),
                UpdateExpression=(
                    "SET #status = :publishing, #lease = :until, #token = :token, "
                    "#attempts = #attempts + :one"
                ),
                ExpressionAttributeNames={
                    "#status": "status", "#lease": "leaseUntil", "#token": "leaseToken",
                    "#attempts": "attemptCount",
                },
                ExpressionAttributeValues=encode({
                    ":pending": PENDING, ":publishing": PUBLISHING, ":now": now,
                    ":until": now + LEASE_SECONDS, ":token": token, ":one": 1,
                }),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if conditional_failure(exc):
                return None
            raise
        event = OutboxEvent.from_item(decode(response["Attributes"]))
        if event.event_id != event_id or event.status != PUBLISHING or event.lease_token != token:
            raise InvalidEvent("Invalid claimed record.")
        return event

    def mark_published(self, event_id: str, token: str, outer_id: str, now: str) -> None:
        """Fence finalization by the unique claim token, not just the status."""
        self.client.update_item(
            TableName=self.table, Key=encode({"eventId": event_id}),
            ConditionExpression="#status = :publishing AND #token = :token",
            UpdateExpression=(
                "SET #status = :published, #publishedAt = :now, #outer = :outer "
                "REMOVE #lease, #token, #error"
            ),
            ExpressionAttributeNames={
                "#status": "status", "#token": "leaseToken", "#lease": "leaseUntil",
                "#publishedAt": "publishedAt", "#outer": "eventBridgeEventId", "#error": "lastErrorCode",
            },
            ExpressionAttributeValues=encode({
                ":publishing": PUBLISHING, ":token": token, ":published": PUBLISHED,
                ":now": now, ":outer": outer_id,
            }),
        )

    def release(self, event_id: str, token: str, code: str) -> None:
        """Only release a claim on a definitive per-entry rejection."""
        self.client.update_item(
            TableName=self.table, Key=encode({"eventId": event_id}),
            ConditionExpression="#status = :publishing AND #token = :token",
            UpdateExpression="SET #status = :pending, #error = :error REMOVE #lease, #token",
            ExpressionAttributeNames={
                "#status": "status", "#token": "leaseToken", "#lease": "leaseUntil",
                "#error": "lastErrorCode",
            },
            ExpressionAttributeValues=encode({
                ":publishing": PUBLISHING, ":token": token, ":pending": PENDING, ":error": code,
            }),
        )

    def recoverable_pages(self, now: int) -> Iterator[list[str]]:
        """Filtered paginated scan, appropriate only for this small prototype."""
        args = {
            "TableName": self.table, "ConsistentRead": True, "Limit": 25,
            "FilterExpression": "#status = :pending OR (#status = :publishing AND #lease <= :now)",
            "ProjectionExpression": "eventId",
            "ExpressionAttributeNames": {"#status": "status", "#lease": "leaseUntil"},
            "ExpressionAttributeValues": encode({
                ":pending": PENDING, ":publishing": PUBLISHING, ":now": now,
            }),
        }
        while True:
            response = self.client.scan(**args)
            yield [decode(item)["eventId"] for item in response.get("Items", [])]
            cursor = response.get("LastEvaluatedKey")
            if not cursor:
                break
            args["ExclusiveStartKey"] = cursor
