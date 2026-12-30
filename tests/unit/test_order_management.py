"""Offline order workflow tests with transactional fakes and real SDK models."""
import base64
import copy
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from inventory.models import ReservationRequest
from inventory.repository import InventoryRepository
from order_management import handler
from order_management.inventory_client import InventoryClient
from order_management.models import ACCEPTED, PENDING, REJECTED, Order, OrderRequest
from order_management.repository import OrderRepository, decode, encode
from order_management.service import OrderService
from lanka_fresh_common.serialization import canonical_json
from test_inventory import AtomicFake, TABLE as INVENTORY_TABLE, stock

ORDERS = "lanka-fresh-prototype-orders"
OUTBOX = "lanka-fresh-prototype-order-outbox"
FUNCTION = "lanka-fresh-prototype-inventory"
NOW = "2026-12-30T00:00:00.000Z"


def request(key="demo-order-001", customer="CUST-001", product="PROD-001", quantity=2):
    return OrderRequest(key, customer, product, quantity)


def post(key="demo-order-001", **overrides):
    return {"resource": "/orders", "httpMethod": "POST",
            "headers": {"idempotency-key": key},
            "body": json.dumps({"customerId": "CUST-001", "productId": "PROD-001", "quantity": 2, **overrides}),
            "isBase64Encoded": False}


def get(order_id):
    return {"resource": "/orders/{orderId}", "httpMethod": "GET",
            "pathParameters": {"orderId": order_id}}


def body(response):
    return json.loads(response["body"])


def error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": "simulated"}}, operation)


class OrderFake:
    """Simulates these specific operations, not the DynamoDB expression engine."""
    def __init__(self):
        self.orders = {}
        self.events = {}
        self.lock = threading.Lock()
        self.commits = 0
        self.fail_create = False
        self.lose_create_response = False
        self.fail_transition = False
        self.lose_transition_response = False
        self.fail_read = False
        self.scan_calls = []
        self.transition_barrier = None

    def get_item(self, *, TableName, Key, ConsistentRead):
        assert TableName == ORDERS and ConsistentRead is True
        with self.lock:
            if self.fail_read:
                raise error("AccessDeniedException", "GetItem")
            item = self.orders.get(decode(Key)["orderId"])
            return {"Item": encode(copy.deepcopy(item))} if item is not None else {}

    def put_item(self, *, TableName, Item, ConditionExpression):
        assert TableName == ORDERS and ConditionExpression == "attribute_not_exists(orderId)"
        item = decode(Item)
        with self.lock:
            if self.fail_create:
                raise error("AccessDeniedException", "PutItem")
            if item["orderId"] in self.orders:
                raise error("ConditionalCheckFailedException", "PutItem")
            self.orders[item["orderId"]] = item
            if self.lose_create_response:
                self.lose_create_response = False
                raise ReadTimeoutError(endpoint_url="https://example.invalid")
        return {}

    def _update(self, operation):
        assert operation["TableName"] == ORDERS
        assert operation["ConditionExpression"] == "#status = :pending AND #hash = :hash"
        names = operation["ExpressionAttributeNames"]
        values = decode(operation["ExpressionAttributeValues"])
        assert names["#status"] == "status" and names["#hash"] == "requestHash"
        oid = decode(operation["Key"])["orderId"]
        item = copy.deepcopy(self.orders[oid])
        if item["status"] != values[":pending"] or item["requestHash"] != values[":hash"]:
            raise error("ConditionalCheckFailedException", "UpdateItem")
        for term in operation["UpdateExpression"].removeprefix("SET ").split(", "):
            name, value = term.split(" = ")
            item[names[name]] = values[value]
        return oid, item

    def _transition_check(self):
        if self.fail_transition:
            raise error("InternalServerError", "Write")

    def _after_commit(self):
        self.commits += 1
        if self.lose_transition_response:
            self.lose_transition_response = False
            raise ReadTimeoutError(endpoint_url="https://example.invalid")

    def transact_write_items(self, *, TransactItems):
        assert len(TransactItems) == 2
        assert list(TransactItems[0]) == ["Update"] and list(TransactItems[1]) == ["Put"]
        put = TransactItems[1]["Put"]
        assert put["TableName"] == OUTBOX and put["ConditionExpression"] == "attribute_not_exists(eventId)"
        event = decode(put["Item"])
        if self.transition_barrier is not None:
            self.transition_barrier.wait(timeout=5)
        with self.lock:
            self._transition_check()
            oid, item = self._update(TransactItems[0]["Update"])
            assert item["status"] == ACCEPTED and event["aggregateId"] == oid
            if event["eventId"] in self.events:
                raise error("TransactionCanceledException", "TransactWriteItems")
            # Both writes, or neither.
            self.orders[oid] = item
            self.events[event["eventId"]] = event
            self._after_commit()
        return {}

    def update_item(self, **operation):
        with self.lock:
            self._transition_check()
            oid, item = self._update(operation)
            assert item["status"] == REJECTED
            self.orders[oid] = item
            self._after_commit()
        return {}

    def scan(self, **args):
        assert args["TableName"] == ORDERS and args["ConsistentRead"] is True
        assert args["FilterExpression"] == "#status = :pending"
        assert decode(args["ExpressionAttributeValues"]) == {":pending": PENDING}
        assert args["Limit"] == 25
        self.scan_calls.append(copy.deepcopy(args))
        with self.lock:
            keys = sorted(self.orders)
            start = decode(args["ExclusiveStartKey"])["orderId"] if "ExclusiveStartKey" in args else ""
            # Two evaluated records per page, including empty filtered pages.
            remaining = [key for key in keys if key > start]
            page = remaining[:2]
            response = {"Items": [encode(copy.deepcopy(self.orders[key])) for key in page
                                  if self.orders[key]["status"] == PENDING]}
            if len(remaining) > len(page):
                response["LastEvaluatedKey"] = encode({"orderId": page[-1]})
            return response


class LambdaFake:
    def __init__(self, repository, orders):
        self.repository = repository
        self.orders = orders
        self.calls = []
        self.override = None
        self.fail = False
        self.lose_response = False

    def invoke(self, *, FunctionName, InvocationType, Payload):
        assert FunctionName == FUNCTION and InvocationType == "RequestResponse"
        event = json.loads(Payload)
        req = ReservationRequest.from_event(event)
        # Strong invariant: Inventory is never invoked before durable intent.
        assert req.order_id in self.orders.orders
        self.calls.append(event)
        if self.fail:
            raise error("TooManyRequestsException", "Invoke")
        result = self.repository.reserve(req)
        if self.lose_response:
            self.lose_response = False
            raise ReadTimeoutError(endpoint_url="https://example.invalid")
        if self.override:
            return self.override(result)
        return {"StatusCode": 200, "Payload": io.BytesIO(canonical_json(result).encode())}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr("inventory.repository.time.sleep", lambda _: None)
    orders = OrderFake()
    inventory = AtomicFake(stock(), stock("PROD-004", available=5), stock("PROD-005", available=0))
    lambda_fake = LambdaFake(InventoryRepository(inventory, INVENTORY_TABLE), orders)
    service = OrderService(OrderRepository(orders, ORDERS, OUTBOX), InventoryClient(lambda_fake, FUNCTION))
    monkeypatch.setattr(handler, "build_service", lambda: service)
    return orders, inventory, lambda_fake, service


def invoke(event):
    return handler.lambda_handler(event, None)


@pytest.mark.parametrize("change", [
    {"quantity": 0}, {"quantity": -1}, {"quantity": 2.0}, {"quantity": True},
    {"quantity": "2"}, {"quantity": 10**38}, {"customerId": ""}, {"productId": "PROD#1"},
    {"extra": 123}, {"customerId": "a"*129},
])
def test_invalid_body_never_creates_intent(env, change):
    orders, _, lambda_fake, _ = env
    response = invoke(post(**change))
    assert response["statusCode"] == 400
    assert orders.orders == {} and lambda_fake.calls == []


@pytest.mark.parametrize("change", [
    {"headers": {}}, {"headers": {"Idempotency-Key": ""}},
    {"headers": {"Idempotency-Key": "first", "idempotency-key": "second"}},
    {"multiValueHeaders": {"Idempotency-Key": ["demo-order-001", "other"]}},
    {"body": "{"}, {"body": '{"quantity": 1, "quantity": 2}'},
    {"body": "not base64!", "isBase64Encoded": True},
    {"body": "x"*12001},
])
def test_invalid_proxy_request(env, change):
    orders, _, lambda_fake, _ = env
    assert invoke({**post(), **change})["statusCode"] == 400
    assert orders.orders == {} and lambda_fake.calls == []


def test_api_valid_base64_and_case_insensitive_header(env):
    event = post()
    event.update(headers={"IDEMPOTENCY-KEY": "demo-order-001"},
                 multiValueHeaders={"idempotency-key": ["demo-order-001"]},
                 body=base64.b64encode(event["body"].encode()).decode(), isBase64Encoded=True)
    assert invoke(event)["statusCode"] == 201


def test_accepted_order_outbox_and_replay(env):
    orders, inventory, lambda_fake, _ = env
    req = request()
    response = invoke(post())
    assert response["statusCode"] == 201
    data = body(response)
    assert data["status"] == ACCEPTED and data["reservationId"] == req.reservation_id
    assert data["orderId"] == req.order_id and data["quantity"] == 2
    assert "idempotencyKey" not in data and "requestHash" not in data
    order = orders.orders[req.order_id]
    event = orders.events[req.event_id]
    assert event["status"] == "PENDING" and event["attemptCount"] == 0
    assert event["eventType"] == "OrderPlaced" and event["schemaVersion"] == 1
    assert event["occurredAt"] == order["updatedAt"] == event["createdAt"]
    assert event["correlationId"] == req.key and event["aggregateId"] == req.order_id
    assert event["payload"] == {"orderId": req.order_id, **req.fields(),
                                "reservationId": req.reservation_id, "status": ACCEPTED}
    assert inventory.items["STOCK#PROD-001"]["availableQuantity"] == 98
    assert inventory.items["STOCK#PROD-001"]["onHandQuantity"] == 100
    replay = invoke(post())
    assert replay["statusCode"] == 200 and body(replay) == data
    fetched = invoke(get(req.order_id))
    assert fetched["statusCode"] == 200 and body(fetched)["status"] == ACCEPTED
    assert orders.commits == inventory.commits == len(lambda_fake.calls) == 1


@pytest.mark.parametrize("changed", [{"quantity": 3}, {"customerId": "CUST-002"}, {"productId": "PROD-004"}])
def test_conflicting_replay_never_invokes_inventory(env, changed):
    orders, inventory, lambda_fake, _ = env
    assert invoke(post())["statusCode"] == 201
    response = invoke(post(**changed))
    assert response["statusCode"] == 409 and body(response)["code"] == "IDEMPOTENCY_CONFLICT"
    assert orders.commits == inventory.commits == len(lambda_fake.calls) == 1


@pytest.mark.parametrize("product,status,code", [
    ("PROD-005", 409, "INSUFFICIENT_STOCK"), ("PROD-999", 404, "PRODUCT_NOT_FOUND"),
])
def test_definitive_rejection_and_replay(env, product, status, code):
    orders, inventory, lambda_fake, _ = env
    req = request(product=product)
    result = invoke(post(productId=product))
    assert result["statusCode"] == status and body(result)["code"] == code
    assert orders.orders[req.order_id]["status"] == REJECTED and not orders.events
    inventory.items[f"STOCK#{product}"] = stock(product)
    assert body(invoke(post(productId=product))) == body(result)
    assert body(invoke(get(req.order_id)))["status"] == REJECTED
    assert len(lambda_fake.calls) == 1


def test_get_nonexistent_and_unsupported_route(env):
    assert invoke(get("ORD-UNKNOWN"))["statusCode"] == 404
    assert invoke(get(""))["statusCode"] == 400
    assert invoke({"resource": "/wrong", "httpMethod": "GET"})["statusCode"] == 404
    assert invoke({**post(), "httpMethod": "DELETE"})["statusCode"] == 405
    assert invoke(None)["statusCode"] == 400


def test_failed_intent_cannot_reserve(env):
    orders, inventory, lambda_fake, _ = env
    orders.fail_create = True
    assert invoke(post())["statusCode"] == 503
    assert not orders.orders and not orders.events and not lambda_fake.calls and not inventory.commits


def test_lost_intent_response_recovers_before_inventory(env):
    orders, inventory, _, _ = env
    orders.lose_create_response = True
    assert invoke(post())["statusCode"] == 201
    assert orders.commits == inventory.commits == 1


def test_read_failure_503_no_inventory_call(env):
    orders, _, lambda_fake, _ = env
    orders.fail_read = True
    assert invoke(post())["statusCode"] == 503
    assert not lambda_fake.calls


def test_inventory_unavailable_retains_intent_for_identical_retry(env):
    orders, inventory, lambda_fake, _ = env
    lambda_fake.fail = True
    response = invoke(post())
    assert response["statusCode"] == 202 and body(response)["status"] == PENDING
    assert not orders.events and not inventory.commits
    assert body(invoke(get(request().order_id)))["status"] == PENDING
    lambda_fake.fail = False
    assert invoke(post())["statusCode"] == 201
    assert lambda_fake.calls[0] == lambda_fake.calls[1]


@pytest.mark.parametrize("mutate", [
    lambda r: {**r, "orderId": "WRONG"},
    lambda r: {**r, "productId": "WRONG"},
    lambda r: {**r, "quantity": 2.0},
    lambda r: {**r, "quantity": 3},
    lambda r: {**r, "reservationId": "WRONG"},
    lambda r: {**r, "status": "REJECTED", "code": "INSUFFICIENT_STOCK"},  # contradictory
    lambda r: {"status": "CONFLICT", "code": "IDEMPOTENCY_CONFLICT"},
    lambda r: {"status": "RETRYABLE", "code": "RESERVATION_UNCERTAIN"},
    lambda r: {**r, "status": "REJECTED", "code": {"bad": True}},
    lambda r: ["invalid"],
])
def test_unverified_inventory_response_never_finalises(env, mutate):
    orders, inventory, lambda_fake, _ = env
    lambda_fake.override = lambda result: {
        "StatusCode": 200, "Payload": io.BytesIO(json.dumps(mutate(result)).encode()),
    }
    assert invoke(post())["statusCode"] == 202
    assert not orders.events and orders.orders[request().order_id]["status"] == PENDING
    lambda_fake.override = None
    assert invoke(post())["statusCode"] == 201 and inventory.commits == 1


@pytest.mark.parametrize("response", [
    {"StatusCode": 200, "FunctionError": "Unhandled", "Payload": io.BytesIO(b'{}')},
    {"StatusCode": 200, "Payload": io.BytesIO(b'not JSON')},
    {"StatusCode": 202, "Payload": io.BytesIO(b'{}')},
    {"StatusCode": 200},
])
def test_function_error_or_invalid_invocation_response(env, response):
    orders, _, lambda_fake, _ = env
    lambda_fake.override = lambda _: response
    assert invoke(post())["statusCode"] == 202 and not orders.events


def test_pending_conflicting_request_never_reaches_inventory(env):
    orders, _, lambda_fake, _ = env
    lambda_fake.fail = True
    assert invoke(post())["statusCode"] == 202
    lambda_fake.fail = False
    assert invoke(post(quantity=3))["statusCode"] == 409
    assert len(lambda_fake.calls) == 1
    assert invoke(post())["statusCode"] == 201


def test_existing_outbox_record_is_never_overwritten(env):
    orders, inventory, _, _ = env
    req = request()
    # An externally corrupted/inconsistent state must not become accepted
    # by silently replacing an existing publication record.
    existing = {**Order.intent(req, NOW).accepted(NOW).outbox_item(), "status": "PUBLISHED"}
    orders.events[req.event_id] = existing
    assert invoke(post())["statusCode"] == 202
    assert orders.orders[req.order_id]["status"] == PENDING
    assert orders.events[req.event_id] == existing
    assert inventory.commits == 1 and orders.commits == 0


def test_recovery_after_lost_inventory_response(env):
    orders, inventory, lambda_fake, _ = env
    lambda_fake.lose_response = True
    assert invoke(post())["statusCode"] == 202
    assert inventory.commits == 1 and not orders.events
    result = invoke({"action": "recover_pending_orders"})
    assert result == {"examined": 1, "accepted": 1, "rejected": 0,
                      "pending": 0, "errors": 0, "completeScan": True}
    assert inventory.commits == orders.commits == 1
    assert invoke(post())["statusCode"] == 200


def test_recovery_after_failed_acceptance_transaction(env):
    orders, inventory, _, _ = env
    orders.fail_transition = True
    assert invoke(post())["statusCode"] == 202
    assert orders.orders[request().order_id]["status"] == PENDING
    assert not orders.events and inventory.commits == 1
    orders.fail_transition = False
    assert invoke({"action": "recover_pending_orders"})["accepted"] == 1
    assert orders.commits == inventory.commits == 1 and len(orders.events) == 1


def test_reconcile_lost_acceptance_response(env):
    orders, inventory, _, _ = env
    orders.lose_transition_response = True
    response = invoke(post())
    assert response["statusCode"] == 200 and body(response)["status"] == ACCEPTED
    assert orders.commits == inventory.commits == len(orders.events) == 1


def test_reconcile_lost_rejection_response(env):
    orders, _, _, _ = env
    orders.lose_transition_response = True
    result = invoke(post(productId="PROD-005"))
    assert result["statusCode"] == 409 and body(result)["code"] == "INSUFFICIENT_STOCK"
    assert orders.commits == 1 and not orders.events


def test_recover_pending_rejection(env):
    orders, inventory, _, _ = env
    orders.fail_transition = True
    assert invoke(post(productId="PROD-005"))["statusCode"] == 202
    orders.fail_transition = False
    result = invoke({"action": "recover_pending_orders"})
    assert result["rejected"] == 1 and not orders.events
    assert orders.commits == inventory.commits == 1


def test_concurrent_identical_orders_have_single_acceptance(env):
    orders, inventory, _, _ = env
    orders.transition_barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(invoke, [post(), post()]))
    assert sorted(r["statusCode"] for r in responses) == [200, 201]
    assert orders.commits == inventory.commits == len(orders.events) == 1


def test_concurrent_conflicting_orders_do_not_share_intent(env):
    orders, inventory, _, _ = env
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(invoke, [post(), post(quantity=3)]))
    assert sorted(r["statusCode"] for r in responses) == [201, 409]
    assert orders.commits == inventory.commits == len(orders.events) == 1


def test_competing_order_ids_cannot_oversell(env):
    orders, inventory, _, _ = env
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(invoke, [post("key-a", productId="PROD-004", quantity=4),
                                           post("key-b", productId="PROD-004", quantity=4)]))
    assert sorted(r["statusCode"] for r in responses) == [201, 409]
    assert inventory.items["STOCK#PROD-004"]["availableQuantity"] == 1
    assert len(orders.events) == 1


def test_recovery_scans_all_pages_including_empty_filtered_page(env):
    orders, _, lambda_fake, _ = env
    keys = sorted((request(key=f"key-{i}") for i in range(5)), key=lambda r: r.order_id)
    for req in keys[:4]:
        assert invoke(post(req.key))["statusCode"] == 201
    lambda_fake.fail = True
    assert invoke(post(keys[4].key))["statusCode"] == 202
    lambda_fake.fail = False
    result = invoke({"action": "recover_pending_orders"})
    assert result["examined"] == result["accepted"] == 1
    assert result["completeScan"] and len(orders.scan_calls) == 3


def test_recovery_respects_remaining_time(env):
    orders, _, lambda_fake, _ = env
    lambda_fake.fail = True
    invoke(post())
    class Context:
        def get_remaining_time_in_millis(self):
            return 1000
    summary = handler.lambda_handler({"action": "recover_pending_orders"}, Context())
    assert not summary["completeScan"] and summary["examined"] == 0
    assert not orders.scan_calls


def test_public_body_cannot_trigger_recovery(env):
    orders, _, _, _ = env
    response = invoke({**post(), "body": '{"action":"recover_pending_orders"}'})
    assert response["statusCode"] == 400 and not orders.scan_calls


def test_corrupt_persisted_order_not_sent_to_inventory(env):
    orders, _, lambda_fake, _ = env
    req = request()
    orders.orders[req.order_id] = {**Order.intent(req, NOW).item(), "requestHash": "tampered"}
    assert invoke(post())["statusCode"] == 503 and not lambda_fake.calls


def test_recovery_isolates_corrupt_order(env):
    orders, _, lambda_fake, _ = env
    lambda_fake.fail = True
    invoke(post("key-good"))
    invoke(post("key-bad"))
    orders.orders[request(key="key-bad").order_id]["requestHash"] = "tampered"
    lambda_fake.fail = False
    result = invoke({"action": "recover_pending_orders"})
    assert result["errors"] == 1 and result["accepted"] == 1


def client(name):
    return boto3.client(name, region_name="ap-south-1", aws_access_key_id="testing",
                        aws_secret_access_key="testing")


def test_botocore_intent_request_shapes():
    ddb = client("dynamodb")
    repo = OrderRepository(ddb, ORDERS, OUTBOX)
    req = request()
    expected = {"orderId": req.order_id, "requestHash": req.request_hash, "idempotencyKey": req.key,
                **req.fields(), "status": PENDING, "createdAt": NOW, "updatedAt": NOW}
    with Stubber(ddb) as stub:
        stub.add_response("get_item", {}, {"TableName": ORDERS, "Key": {"orderId": {"S": req.order_id}},
                                          "ConsistentRead": True})
        stub.add_response("put_item", {}, {"TableName": ORDERS, "Item": encode(expected),
                                          "ConditionExpression": "attribute_not_exists(orderId)"})
        assert repo.ensure_intent(req, NOW).item() == expected
        stub.assert_no_pending_responses()


def test_botocore_atomic_acceptance_request_shape():
    ddb = client("dynamodb")
    repo = OrderRepository(ddb, ORDERS, OUTBOX)
    req = request()
    accepted = Order.intent(req, NOW).accepted(NOW)
    expected_update = {
        "TableName": ORDERS, "Key": {"orderId": {"S": req.order_id}},
        "ConditionExpression": "#status = :pending AND #hash = :hash",
        "UpdateExpression": "SET #status = :status, #updated = :updated, #reservation = :reservation",
        "ExpressionAttributeNames": {"#status": "status", "#hash": "requestHash",
                                     "#updated": "updatedAt", "#reservation": "reservationId"},
        "ExpressionAttributeValues": encode({":pending": PENDING, ":hash": req.request_hash,
                                             ":status": ACCEPTED, ":updated": NOW, ":reservation": req.reservation_id}),
    }
    with Stubber(ddb) as stub:
        stub.add_response("transact_write_items", {}, {"TransactItems": [
            {"Update": expected_update},
            {"Put": {"TableName": OUTBOX, "Item": encode(accepted.outbox_item()),
                     "ConditionExpression": "attribute_not_exists(eventId)"}},
        ]})
        repo.transition(accepted)
        stub.assert_no_pending_responses()


def test_botocore_rejection_request_shape():
    ddb = client("dynamodb")
    repo = OrderRepository(ddb, ORDERS, OUTBOX)
    req = request()
    with Stubber(ddb) as stub:
        stub.add_response("update_item", {}, {
            "TableName": ORDERS, "Key": {"orderId": {"S": req.order_id}},
            "ConditionExpression": "#status = :pending AND #hash = :hash",
            "UpdateExpression": "SET #status = :status, #updated = :updated, #rejection = :rejection",
            "ExpressionAttributeNames": {"#status": "status", "#hash": "requestHash",
                                         "#updated": "updatedAt", "#rejection": "rejectionCode"},
            "ExpressionAttributeValues": encode({":pending": PENDING, ":hash": req.request_hash,
                                                 ":status": REJECTED, ":updated": NOW,
                                                 ":rejection": "PRODUCT_NOT_FOUND"}),
        })
        repo.transition(Order.intent(req, NOW).rejected(NOW, "PRODUCT_NOT_FOUND"))
        stub.assert_no_pending_responses()


def test_botocore_inventory_invocation_request_shape():
    sdk = client("lambda")
    req = request()
    result = {**req.inventory_event(), "status": "RESERVED", "reservationId": req.reservation_id}
    del result["action"]
    raw = canonical_json(result).encode()
    with Stubber(sdk) as stub:
        stub.add_response("invoke", {"StatusCode": 200, "Payload": StreamingBody(io.BytesIO(raw), len(raw))},
                          {"FunctionName": FUNCTION, "InvocationType": "RequestResponse",
                           "Payload": canonical_json(req.inventory_event()).encode()})
        assert InventoryClient(sdk, FUNCTION).reserve(req) == ("RESERVED", None)
        stub.assert_no_pending_responses()
