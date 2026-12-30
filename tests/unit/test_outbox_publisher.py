"""Offline publisher tests: real application contracts, fakes and SDK models."""

import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.stub import Stubber

from order_management.models import Order, OrderRequest
from outbox_publisher import handler
from outbox_publisher.eventbridge_client import (
    EventBridgePublisher, PublicationRejected, PublicationUncertain,
)
from outbox_publisher.models import InvalidEvent, OutboxEvent, PENDING, PUBLISHING, PUBLISHED
from outbox_publisher.repository import OutboxRepository, LEASE_SECONDS, decode, encode
from outbox_publisher.service import OutboxService
from lanka_fresh_common.serialization import canonical_json
from test_order_management import env as order_env, invoke as order_invoke, post as order_post

TABLE = "lanka-fresh-prototype-order-outbox"
BUS = "lanka-fresh-prototype-events"
NOW = "2026-12-30T00:00:00.000Z"
EPOCH = 1798588800


def item(key="demo-order-001", quantity=2):
    request = OrderRequest(key, "CUST-001", "PROD-001", quantity)
    return Order.intent(request, NOW).accepted(NOW).outbox_item()


def err(code, operation):
    return ClientError({"Error": {"Code": code, "Message": "simulated"}}, operation)


def timeout():
    return ReadTimeoutError(endpoint_url="https://example.invalid")


def stream(record, seq="100", name="INSERT"):
    return {"eventSource": "aws:dynamodb", "eventName": name, "eventID": "not-the-sequence",
            "dynamodb": {"SequenceNumber": seq, "Keys": encode({"eventId": record["eventId"]}),
                         "NewImage": encode(record)}}


class FakeTable:
    """Models the specific conditional updates; not a DynamoDB evaluator."""
    def __init__(self, records):
        self.items = {record["eventId"]: copy.deepcopy(record) for record in records}
        self.lock = threading.Lock()
        self.claim_barrier = None
        self.fail_claim = False
        self.lose_claim = False
        self.fail_mark = False
        self.lose_mark = False
        self.fail_release = False
        self.fail_scan = False
        self.scan_calls = []
        self.pages = None

    def get_item(self, *, TableName, Key, ConsistentRead):
        assert TableName == TABLE and ConsistentRead is True
        with self.lock:
            value = self.items.get(decode(Key)["eventId"])
            return {"Item": encode(copy.deepcopy(value))} if value is not None else {}

    def update_item(self, **kwargs):
        assert kwargs["TableName"] == TABLE
        key = decode(kwargs["Key"])["eventId"]
        vals = decode(kwargs["ExpressionAttributeValues"])
        if ":until" in vals and self.claim_barrier:
            self.claim_barrier.wait(timeout=5)
        with self.lock:
            current = self.items.get(key)
            if ":until" in vals:
                assert "attribute_exists(eventId)" in kwargs["ConditionExpression"]
                assert "#lease <= :now" in kwargs["ConditionExpression"]
                assert kwargs["ReturnValues"] == "ALL_NEW"
                if self.fail_claim:
                    raise timeout()
                if current is None or not (
                    current["status"] == PENDING or
                    (current["status"] == PUBLISHING and current["leaseUntil"] <= vals[":now"])
                ):
                    raise err("ConditionalCheckFailedException", "UpdateItem")
                current.update(status=PUBLISHING, leaseUntil=vals[":until"], leaseToken=vals[":token"],
                               attemptCount=current["attemptCount"] + vals[":one"])
                if self.lose_claim:
                    raise timeout()
                return {"Attributes": encode(copy.deepcopy(current))}
            assert kwargs["ConditionExpression"] == "#status = :publishing AND #token = :token"
            if current is None or current["status"] != PUBLISHING or current["leaseToken"] != vals[":token"]:
                raise err("ConditionalCheckFailedException", "UpdateItem")
            if ":published" in vals:
                if self.fail_mark:
                    raise timeout()
                current.update(status=PUBLISHED, publishedAt=vals[":now"], eventBridgeEventId=vals[":outer"])
                current.pop("lastErrorCode", None)
            else:
                if self.fail_release:
                    raise timeout()
                current.update(status=PENDING, lastErrorCode=vals[":error"])
            current.pop("leaseToken")
            current.pop("leaseUntil")
            if ":published" in vals and self.lose_mark:
                raise timeout()
            return {}

    def scan(self, **kwargs):
        self.scan_calls.append(copy.deepcopy(kwargs))
        assert kwargs["TableName"] == TABLE and kwargs["ConsistentRead"]
        assert kwargs["ProjectionExpression"] == "eventId"
        if self.fail_scan:
            raise timeout()
        if self.pages is not None:
            return self.pages[len(self.scan_calls) - 1]
        now = decode(kwargs["ExpressionAttributeValues"])[":now"]
        return {"Items": [encode({"eventId": key}) for key, val in self.items.items()
                          if val["status"] == PENDING or
                          (val["status"] == PUBLISHING and val["leaseUntil"] <= now)]}


class FakeBus:
    def __init__(self):
        self.calls = []
        self.describes = 0
        self.result = None
        self.fail_describe = False
        self.fail_send = False
        self.lock = threading.Lock()

    def describe_event_bus(self, *, Name):
        assert Name == BUS
        self.describes += 1
        if self.fail_describe:
            raise err("ResourceNotFoundException", "DescribeEventBus")
        return {"Name": BUS}

    def put_events(self, *, Entries):
        assert len(Entries) == 1
        with self.lock:
            self.calls.append(copy.deepcopy(Entries[0]))
            if self.fail_send:
                raise timeout()
            if self.result is not None:
                return copy.deepcopy(self.result)
            return {"FailedEntryCount": 0, "Entries": [{"EventId": f"outer-{len(self.calls)}"}]}


class Clock:
    now = EPOCH
    def __call__(self):
        return self.now


class Context:
    def __init__(self, *values):
        self.values = iter(values)
        self.last = 90_000
    def get_remaining_time_in_millis(self):
        self.last = next(self.values, self.last)
        return self.last


def setup(*records):
    table, bus, clock = FakeTable(records), FakeBus(), Clock()
    repo = OutboxRepository(table, TABLE)
    publisher = EventBridgePublisher(bus, BUS)
    service = OutboxService(repo, publisher, clock=clock, timestamp=lambda: NOW)
    return table, bus, clock, service


def test_real_order_outbox_schema_and_wire_detail():
    record = item(quantity=10**38 - 1)
    event = OutboxEvent.from_item(decode(encode(record)))
    assert event.detail == {
        "version": 1, "eventId": record["eventId"], "eventType": "OrderPlaced",
        "aggregateId": record["aggregateId"], "correlationId": record["correlationId"],
        "occurredAt": NOW, "payload": record["payload"],
    }
    assert type(event.detail["payload"]["quantity"]) is int
    assert json.loads(canonical_json(event.detail)) == event.detail


@pytest.mark.parametrize("change", [
    {"eventType": "Other"}, {"schemaVersion": 2}, {"schemaVersion": True},
    {"aggregateVersion": 2}, {"eventId": "other"}, {"aggregateId": "other"},
    {"causationId": "other"}, {"correlationId": "bad key"}, {"occurredAt": "invalidZ"},
    {"createdAt": "2026-12-31T00:00:00Z"}, {"status": "UNKNOWN"},
    {"attemptCount": -1}, {"attemptCount": Decimal("1.5")},
    {"leaseToken": "unexpected"}, {"leaseUntil": 1}, {"publishedAt": NOW},
    {"status": PUBLISHING, "attemptCount": 1}, {"status": PUBLISHED, "attemptCount": 1},
])
def test_corrupt_event_rejected(change):
    with pytest.raises(InvalidEvent):
        OutboxEvent.from_item({**item(), **change})


@pytest.mark.parametrize("change", [
    {"quantity": True}, {"quantity": 0}, {"quantity": Decimal("2.5")}, {"quantity": 10**38},
    {"orderId": "other"}, {"productId": "bad space"}, {"customerId": ""},
    {"reservationId": "other"}, {"status": "REJECTED"}, {"extra": "not contract"},
])
def test_invalid_payload_rejected(change):
    record = item()
    record["payload"].update(change)
    with pytest.raises(InvalidEvent):
        OutboxEvent.from_item(record)


def test_stream_publish_and_duplicate_replay():
    record = item()
    table, bus, _, service = setup(record)
    key = record["eventId"]
    assert handler.process_stream([stream(record)], service, None) == {"batchItemFailures": []}
    stored = table.items[key]
    assert stored["status"] == PUBLISHED and stored["attemptCount"] == 1
    assert stored["eventBridgeEventId"] == "outer-1" and stored["publishedAt"] == NOW
    assert "leaseToken" not in stored and "leaseUntil" not in stored
    assert bus.calls == [{"EventBusName": BUS, "Source": "lankafresh.order",
                          "DetailType": "OrderPlaced",
                          "Detail": canonical_json(OutboxEvent.from_item(record).detail)}]
    assert handler.process_stream([stream(record, "101"), stream(stored, "102", "MODIFY")],
                                  service, None) == {"batchItemFailures": []}
    assert len(bus.calls) == 1 and bus.describes == 1


def test_stream_uses_key_not_stale_image():
    record = item()
    _, bus, _, service = setup(record)
    notice = stream(record)
    notice["dynamodb"]["NewImage"] = {"invalid": {"S": "stale"}}
    assert handler.process_stream([notice], service, None) == {"batchItemFailures": []}
    assert len(bus.calls) == 1


def test_modify_remove_ignored():
    record = item()
    _, bus, _, service = setup(record)
    assert handler.process_stream([stream(record, "1", "MODIFY"), stream(record, "2", "REMOVE")],
                                  service, None) == {"batchItemFailures": []}
    assert not bus.calls


def test_explicit_entry_failure_then_recovery():
    record = item()
    table, bus, _, service = setup(record)
    key = record["eventId"]
    bus.result = {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "InternalFailure"}]}
    assert handler.process_stream([stream(record, "101")], service, None) == {
        "batchItemFailures": [{"itemIdentifier": "101"}]}
    assert table.items[key]["status"] == PENDING and table.items[key]["attemptCount"] == 1
    assert table.items[key]["lastErrorCode"] == "InternalFailure"
    bus.result = None
    summary = handler.recover(service, None)
    assert summary["published"] == 1 and summary["completeScan"]
    assert table.items[key]["status"] == PUBLISHED and table.items[key]["attemptCount"] == 2
    assert "lastErrorCode" not in table.items[key]
    assert bus.calls[0]["Detail"] == bus.calls[1]["Detail"]


@pytest.mark.parametrize("response", [
    {}, {"FailedEntryCount": 0, "Entries": []},
    {"FailedEntryCount": 0, "Entries": [{}]},
    {"FailedEntryCount": 0, "Entries": [{"EventId": ""}]},
    {"FailedEntryCount": 0, "Entries": [{"EventId": "x", "ErrorCode": "oops"}]},
    {"FailedEntryCount": 1, "Entries": [{"EventId": "x"}]},
    {"FailedEntryCount": 0, "Entries": [{"EventId": "x"}, {"EventId": "y"}]},
    {"FailedEntryCount": True, "Entries": [{"EventId": "x"}]},
    {"FailedEntryCount": 0, "Entries": [{"EventId": "x"}],
     "ResponseMetadata": {"HTTPStatusCode": 500}},
])
def test_ambiguous_publication_never_finalizes(response):
    record = item()
    table, bus, _, service = setup(record)
    bus.result = response
    with pytest.raises(PublicationUncertain):
        service.process(record["eventId"])
    assert table.items[record["eventId"]]["status"] == PUBLISHING


def test_missing_bus_does_not_send():
    record = item()
    table, bus, clock, service = setup(record)
    bus.fail_describe = True
    with pytest.raises(ClientError):
        service.process(record["eventId"])
    assert not bus.calls and table.items[record["eventId"]]["status"] == PUBLISHING
    bus.fail_describe = False
    clock.now += LEASE_SECONDS
    assert handler.recover(service, None)["published"] == 1


def test_transport_failure_retains_lease_and_recovery_preserves_domain_id():
    record = item()
    table, bus, clock, service = setup(record)
    key = record["eventId"]
    bus.fail_send = True
    with pytest.raises(ReadTimeoutError):
        service.process(key)
    assert table.items[key]["leaseUntil"] == EPOCH + LEASE_SECONDS
    bus.fail_send = False
    assert service.process(key) == "DEFERRED"
    assert handler.recover(service, None)["examined"] == 0
    clock.now += LEASE_SECONDS
    assert handler.recover(service, None)["published"] == 1
    assert table.items[key]["status"] == PUBLISHED
    assert bus.calls[0]["Detail"] == bus.calls[1]["Detail"]


@pytest.mark.parametrize("lost", [False, True])
def test_claim_failure_never_sends(lost):
    record = item()
    table, bus, clock, service = setup(record)
    table.fail_claim = not lost
    table.lose_claim = lost
    with pytest.raises(ReadTimeoutError):
        service.process(record["eventId"])
    assert not bus.calls
    table.fail_claim = table.lose_claim = False
    clock.now += LEASE_SECONDS
    assert handler.recover(service, None)["published"] == 1


def test_successful_send_failed_finalization_retries_same_event_after_expiry():
    record = item()
    table, bus, clock, service = setup(record)
    table.fail_mark = True
    with pytest.raises(ReadTimeoutError):
        service.process(record["eventId"])
    assert table.items[record["eventId"]]["status"] == PUBLISHING
    table.fail_mark = False
    clock.now += LEASE_SECONDS
    assert service.process(record["eventId"]) == "PUBLISHED"
    assert bus.calls[0]["Detail"] == bus.calls[1]["Detail"]
    assert table.items[record["eventId"]]["attemptCount"] == 2


def test_lost_finalization_response_no_extra_publication():
    record = item()
    table, bus, _, service = setup(record)
    table.lose_mark = True
    with pytest.raises(ReadTimeoutError):
        service.process(record["eventId"])
    assert service.process(record["eventId"]) == "ALREADY_PUBLISHED"
    assert len(bus.calls) == 1


def test_failed_release_recoverable_by_expiry():
    record = item()
    table, bus, clock, service = setup(record)
    table.fail_release = True
    bus.result = {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "ThrottlingException"}]}
    with pytest.raises(ReadTimeoutError):
        service.process(record["eventId"])
    assert table.items[record["eventId"]]["status"] == PUBLISHING
    clock.now += LEASE_SECONDS
    bus.result = None
    assert handler.recover(service, None)["published"] == 1


def test_claim_race_one_publication():
    record = item()
    table, bus, _, service = setup(record)
    table.claim_barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(service.process, record["eventId"]) for _ in range(2)]
        outcomes = [future.result(timeout=10) for future in futures]
    assert outcomes.count("PUBLISHED") == 1
    assert set(outcomes) <= {"PUBLISHED", "DEFERRED", "ALREADY_PUBLISHED"}
    assert len(bus.calls) == 1 and table.items[record["eventId"]]["attemptCount"] == 1


def test_stale_worker_cannot_finalize_or_release_new_claim():
    record = item()
    table, _, _, service = setup(record)
    key = record["eventId"]
    repo = service.repository
    repo.claim(key, "old", EPOCH)
    assert repo.claim(key, "new", EPOCH + LEASE_SECONDS - 1) is None
    assert repo.claim(key, "new", EPOCH + LEASE_SECONDS) is not None
    with pytest.raises(ClientError):
        repo.mark_published(key, "old", "outer-old", NOW)
    with pytest.raises(ClientError):
        repo.release(key, "old", "InternalFailure")
    assert table.items[key]["leaseToken"] == "new"
    repo.mark_published(key, "new", "outer-new", NOW)
    assert table.items[key]["eventBridgeEventId"] == "outer-new"


def test_partial_batch_uses_sequence_not_event_id_and_continues():
    a, b = item("a"), item("b")
    table, bus, _, service = setup(a, b)
    table.items[a["eventId"]]["schemaVersion"] = 999
    result = handler.process_stream([stream(a, "100"), stream(b, "101")], service, None)
    assert result == {"batchItemFailures": [{"itemIdentifier": "100"}]}
    assert table.items[b["eventId"]]["status"] == PUBLISHED and len(bus.calls) == 1


def test_missing_record_reports_failure():
    record = item()
    _, bus, _, service = setup()
    assert handler.process_stream([stream(record, "123")], service, None) == {
        "batchItemFailures": [{"itemIdentifier": "123"}]}
    assert not bus.calls


def test_missing_sequence_fails_invocation():
    record = item()
    _, _, _, service = setup(record)
    notice = stream(record)
    del notice["dynamodb"]["SequenceNumber"]
    with pytest.raises(InvalidEvent):
        handler.process_stream([notice], service, None)


@pytest.mark.parametrize("mutation", [
    lambda n: n.update(eventSource="aws:sqs"),
    lambda n: n.update(eventName="OTHER"),
    lambda n: n["dynamodb"].update(Keys={}),
])
def test_invalid_notification_returns_failure(mutation):
    record = item()
    _, bus, _, service = setup(record)
    notice = stream(record)
    mutation(notice)
    assert handler.process_stream([notice], service, None) == {
        "batchItemFailures": [{"itemIdentifier": "100"}]}
    assert not bus.calls


def test_stream_time_guard_does_not_ack_unprocessed_records():
    a, b = item("a"), item("b")
    table, bus, _, service = setup(a, b)
    result = handler.process_stream([stream(a, "1"), stream(b, "2")], service, Context(90_000, 1))
    assert result == {"batchItemFailures": [{"itemIdentifier": "2"}]}
    assert table.items[a["eventId"]]["status"] == PUBLISHED
    assert table.items[b["eventId"]]["status"] == PENDING and len(bus.calls) == 1


def test_recovery_pages_empty_filtered_page_and_individual_failure():
    a, b = item("a"), item("b")
    table, bus, _, service = setup(a, b)
    table.items[a["eventId"]]["eventType"] = "bad"
    cursor1, cursor2 = encode({"eventId": "first"}), encode({"eventId": "second"})
    table.pages = [
        {"Items": [], "LastEvaluatedKey": cursor1},
        {"Items": [encode({"eventId": a["eventId"]})], "LastEvaluatedKey": cursor2},
        {"Items": [encode({"eventId": b["eventId"]})]},
    ]
    summary = handler.recover(service, None)
    assert summary == {"examined": 2, "published": 1, "alreadyPublished": 0,
                       "deferred": 0, "errors": 1, "completeScan": True}
    assert table.scan_calls[1]["ExclusiveStartKey"] == cursor1
    assert table.scan_calls[2]["ExclusiveStartKey"] == cursor2
    assert len(bus.calls) == 1


def test_recovery_time_guard_and_scan_failure():
    record = item()
    table, bus, _, service = setup(record)
    summary = handler.recover(service, Context(90_000, 1))
    assert not summary["completeScan"] and summary["examined"] == 0 and not bus.calls
    table.fail_scan = True
    with pytest.raises(ReadTimeoutError):
        handler.recover(service, None)


def test_handler_dispatch_and_empty_batch(monkeypatch):
    record = item()
    _, bus, _, service = setup(record)
    monkeypatch.setattr(handler, "build_service", lambda: service)
    assert handler.lambda_handler({"Records": []}, None) == {"batchItemFailures": []}
    assert handler.lambda_handler({"Records": [stream(record)]}, None) == {"batchItemFailures": []}
    assert handler.lambda_handler({"action": "recover_unpublished_events"}, None)["completeScan"]
    assert len(bus.calls) == 1
    with pytest.raises(InvalidEvent):
        handler.lambda_handler({"action": "publish", "eventId": record["eventId"]}, None)
    with pytest.raises(InvalidEvent):
        handler.lambda_handler({"action": "recover_unpublished_events", "httpMethod": "POST"}, None)


def test_missing_configuration_fails_before_aws(monkeypatch):
    monkeypatch.delenv("OUTBOX_TABLE_NAME", raising=False)
    monkeypatch.setattr(handler.boto3, "client", lambda *a, **k: pytest.fail("AWS client created"))
    with pytest.raises(RuntimeError, match="OUTBOX_TABLE_NAME"):
        handler.build_service()


def sdk_client(name):
    return boto3.client(name, region_name="ap-south-1",
                        aws_access_key_id="testing", aws_secret_access_key="testing")


def test_botocore_get_claim_and_finalize_shapes():
    record = item()
    key = record["eventId"]
    client = sdk_client("dynamodb")
    repo = OutboxRepository(client, TABLE)
    claim = {**record, "status": PUBLISHING, "attemptCount": 1,
             "leaseToken": "token1", "leaseUntil": EPOCH + LEASE_SECONDS}
    with Stubber(client) as stub:
        stub.add_response("get_item", {"Item": encode(record)},
                          {"TableName": TABLE, "Key": encode({"eventId": key}), "ConsistentRead": True})
        stub.add_response("update_item", {"Attributes": encode(claim)}, {
            "TableName": TABLE, "Key": encode({"eventId": key}),
            "ConditionExpression": "attribute_exists(eventId) AND (#status = :pending OR (#status = :publishing AND #lease <= :now))",
            "UpdateExpression": "SET #status = :publishing, #lease = :until, #token = :token, #attempts = #attempts + :one",
            "ExpressionAttributeNames": {"#status": "status", "#lease": "leaseUntil",
                                         "#token": "leaseToken", "#attempts": "attemptCount"},
            "ExpressionAttributeValues": encode({":pending": PENDING, ":publishing": PUBLISHING,
                                                  ":now": EPOCH, ":until": EPOCH + LEASE_SECONDS,
                                                  ":token": "token1", ":one": 1}),
            "ReturnValues": "ALL_NEW",
        })
        stub.add_response("update_item", {}, {
            "TableName": TABLE, "Key": encode({"eventId": key}),
            "ConditionExpression": "#status = :publishing AND #token = :token",
            "UpdateExpression": "SET #status = :published, #publishedAt = :now, #outer = :outer REMOVE #lease, #token, #error",
            "ExpressionAttributeNames": {"#status": "status", "#token": "leaseToken", "#lease": "leaseUntil",
                                         "#publishedAt": "publishedAt", "#outer": "eventBridgeEventId",
                                         "#error": "lastErrorCode"},
            "ExpressionAttributeValues": encode({":publishing": PUBLISHING, ":token": "token1",
                                                  ":published": PUBLISHED, ":now": NOW, ":outer": "outer-id"}),
        })
        assert repo.get(key).status == PENDING
        assert repo.claim(key, "token1", EPOCH).lease_token == "token1"
        repo.mark_published(key, "token1", "outer-id", NOW)
        stub.assert_no_pending_responses()


def test_botocore_release_and_scan_shapes():
    key = item()["eventId"]
    client = sdk_client("dynamodb")
    repo = OutboxRepository(client, TABLE)
    with Stubber(client) as stub:
        stub.add_response("update_item", {}, {
            "TableName": TABLE, "Key": encode({"eventId": key}),
            "ConditionExpression": "#status = :publishing AND #token = :token",
            "UpdateExpression": "SET #status = :pending, #error = :error REMOVE #lease, #token",
            "ExpressionAttributeNames": {"#status": "status", "#token": "leaseToken", "#lease": "leaseUntil",
                                         "#error": "lastErrorCode"},
            "ExpressionAttributeValues": encode({":publishing": PUBLISHING, ":token": "token1",
                                                  ":pending": PENDING, ":error": "InternalFailure"}),
        })
        stub.add_response("scan", {"Items": [encode({"eventId": key})]}, {
            "TableName": TABLE, "ConsistentRead": True, "Limit": 25,
            "FilterExpression": "#status = :pending OR (#status = :publishing AND #lease <= :now)",
            "ProjectionExpression": "eventId", "ExpressionAttributeNames": {"#status": "status", "#lease": "leaseUntil"},
            "ExpressionAttributeValues": encode({":pending": PENDING, ":publishing": PUBLISHING, ":now": EPOCH}),
        })
        repo.release(key, "token1", "InternalFailure")
        assert list(repo.recoverable_pages(EPOCH)) == [[key]]
        stub.assert_no_pending_responses()


def test_botocore_eventbridge_requests_and_failure():
    client = sdk_client("events")
    publisher = EventBridgePublisher(client, BUS)
    event = OutboxEvent.from_item(item())
    expected = {"Entries": [{"EventBusName": BUS, "Source": "lankafresh.order",
                              "DetailType": "OrderPlaced", "Detail": canonical_json(event.detail)}]}
    with Stubber(client) as stub:
        stub.add_response("describe_event_bus", {"Name": BUS}, {"Name": BUS})
        stub.add_response("put_events", {"FailedEntryCount": 0, "Entries": [{"EventId": "outer"}]}, expected)
        stub.add_response("put_events", {"FailedEntryCount": 1,
                                        "Entries": [{"ErrorCode": "InternalFailure"}]}, expected)
        assert publisher.publish(event) == "outer"
        with pytest.raises(PublicationRejected, match="rejected") as rejected:
            publisher.publish(event)
        assert rejected.value.code == "InternalFailure"
        stub.assert_no_pending_responses()

def test_order_acceptance_to_eventbridge(order_env):
    orders, _, _, _ = order_env
    assert order_invoke(order_post())["statusCode"] == 201
    assert order_invoke(order_post("no-stock", productId="PROD-005"))["statusCode"] == 409
    assert len(orders.events) == 1
    record = next(iter(orders.events.values()))
    table, bus, _, service = setup(record)
    assert handler.process_stream([stream(record)], service, None) == {"batchItemFailures": []}
    detail = json.loads(bus.calls[0]["Detail"])
    assert detail["eventId"] == record["eventId"]
    assert detail["payload"]["reservationId"] == record["payload"]["reservationId"]
    assert table.items[record["eventId"]]["status"] == PUBLISHED
