"""DynamoDB Streams and direct scheduled recovery entry points."""

import logging
from typing import Any

import boto3
from botocore.config import Config

from lanka_fresh_common.config import required_env
from outbox_publisher.eventbridge_client import EventBridgePublisher
from outbox_publisher.models import InvalidEvent
from outbox_publisher.repository import OutboxRepository
from outbox_publisher.service import OutboxService

LOGGER = logging.getLogger(__name__)
LOGGER.setLevel(logging.INFO)
# Leave headroom for the claim/read, bus check, send and finalization SDK calls.
MIN_REMAINING_MS = 30_000


def build_service() -> OutboxService:
    table = required_env("OUTBOX_TABLE_NAME")
    bus = required_env("EVENT_BUS_NAME")
    db_config = Config(connect_timeout=1, read_timeout=2,
                       retries={"mode": "standard", "total_max_attempts": 2})
    # Do not hide ambiguous PutEvents retries in the SDK. Recovery handles them.
    event_config = Config(connect_timeout=1, read_timeout=3,
                          retries={"mode": "standard", "total_max_attempts": 1})
    repository = OutboxRepository(boto3.client("dynamodb", config=db_config), table)
    publisher = EventBridgePublisher(boto3.client("events", config=event_config), bus)
    return OutboxService(repository, publisher)


def time_available(context: Any) -> bool:
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    return remaining is None or remaining() >= MIN_REMAINING_MS


def sequence_number(record: Any) -> str:
    try:
        seq = record["dynamodb"]["SequenceNumber"]
    except (KeyError, TypeError) as exc:
        raise InvalidEvent("Missing stream sequence number.") from exc
    if not isinstance(seq, str) or not seq.isascii() or not seq.isdigit():
        raise InvalidEvent("Invalid stream sequence number.")
    return seq


def process_stream(records: list[dict[str, Any]], service: OutboxService, context: Any) -> dict[str, Any]:
    failures = []
    for record in records:
        # A missing sequence number must fail the invocation, not acknowledge it.
        seq = sequence_number(record)
        if not time_available(context):
            failures.append({"itemIdentifier": seq})
            break  # Lambda retries from the lowest failed sequence number.
        try:
            if record.get("eventSource") != "aws:dynamodb":
                raise InvalidEvent("Unexpected stream source.")
            name = record.get("eventName")
            if name in ("MODIFY", "REMOVE"):
                continue  # Publication updates must never trigger new sends.
            if name != "INSERT":
                raise InvalidEvent("Unexpected stream operation.")
            event_id = record["dynamodb"]["Keys"]["eventId"]["S"]
            if not isinstance(event_id, str) or not event_id:
                raise InvalidEvent("Missing outbox event key.")
            service.process(event_id)
        except Exception:
            LOGGER.exception("outbox_stream_failure sequence=%s", seq)
            failures.append({"itemIdentifier": seq})
    return {"batchItemFailures": failures}


def recover(service: OutboxService, context: Any) -> dict[str, Any]:
    summary = {"examined": 0, "published": 0, "alreadyPublished": 0,
               "deferred": 0, "errors": 0, "completeScan": False}
    counts = {"PUBLISHED": "published", "ALREADY_PUBLISHED": "alreadyPublished", "DEFERRED": "deferred"}
    pages = iter(service.repository.recoverable_pages(int(service.clock())))
    while time_available(context):
        try:
            page = next(pages)
        except StopIteration:
            summary["completeScan"] = True
            break
        for event_id in page:
            if not time_available(context):
                LOGGER.info("outbox_recovery summary=%s", summary)
                return summary
            summary["examined"] += 1
            try:
                summary[counts[service.process(event_id)]] += 1
            except Exception:
                summary["errors"] += 1
                LOGGER.exception("outbox_recovery_failure eventId=%s", event_id)
    LOGGER.info("outbox_recovery summary=%s", summary)
    return summary


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise InvalidEvent("Invalid invocation envelope.")
    if event == {"action": "recover_unpublished_events"}:
        return recover(build_service(), context)
    if isinstance(event.get("Records"), list) and "action" not in event:
        if not event["Records"]:
            return {"batchItemFailures": []}
        return process_stream(event["Records"], build_service(), context)
    raise InvalidEvent("Unsupported publisher invocation.")
