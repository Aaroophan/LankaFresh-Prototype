"""Offline contract and behaviour tests; no AWS credentials or network used."""
import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.stub import Stubber

from inventory import handler
from inventory.models import InvalidRecord, InvalidRequest, ReservationRequest
from inventory.repository import InventoryRepository, decode, encode

TABLE = "lanka-fresh-prototype-inventory"


def stock(product="PROD-001", available=100, reserved=0):
    return {
        "pk": f"STOCK#{product}", "productId": product, "locationId": "STORE-001",
        "onHandQuantity": available + reserved, "availableQuantity": available,
        "reservedQuantity": reserved,
    }


def request(order="ORD-001", product="PROD-001", quantity=2):
    return ReservationRequest(order, product, quantity)


def event(**overrides):
    return {"action": "reserve", **request().fields(), **overrides}


def aws_error(code, operation="TransactWriteItems"):
    return ClientError({"Error": {"Code": code, "Message": "simulated"}}, operation)


class AtomicFake:
    """Lock-protected fake of the specific transaction shapes used here.

    Not a DynamoDB emulator. Tests validate our requests and simulate
    atomic decisions, conditional failures and response loss.
    """
    def __init__(self, *items, barrier=None):
        self.items = {item["pk"]: copy.deepcopy(item) for item in items}
        self.lock = threading.Lock()
        self.barrier = barrier
        self.attempts = 0
        self.commits = 0
        self.lose_response = False
        self.failure = None

    def get_item(self, *, TableName, Key, ConsistentRead):
        assert TableName == TABLE and ConsistentRead is True
        with self.lock:
            item = self.items.get(decode(Key)["pk"])
            return {"Item": encode(copy.deepcopy(item))} if item is not None else {}

    def transact_write_items(self, *, TransactItems):
        assert len(TransactItems) == 2
        first, second = TransactItems
        assert set(second) == {"Put"}
        put = second["Put"]
        assert put["TableName"] == TABLE
        assert put["ConditionExpression"] == "attribute_not_exists(pk)"
        decision = decode(put["Item"])
        with self.lock:
            self.attempts += 1
            count = self.attempts
        if self.barrier and count <= 2:
            self.barrier.wait(timeout=5)
        with self.lock:
            if self.failure:
                raise aws_error(self.failure)
            kind, action = next(iter(first.items()))
            assert action["TableName"] == TABLE
            key = decode(action["Key"])["pk"]
            current = self.items.get(key)
            condition = action["ConditionExpression"]
            if condition == "attribute_not_exists(pk)":
                assert kind == "ConditionCheck"
                matched = current is None
            else:
                vals = decode(action["ExpressionAttributeValues"])
                names = action["ExpressionAttributeNames"]
                assert condition.startswith(
                    "#available = :available AND #reserved = :reserved AND #onHand = :onHand "
                    "AND #product = :product AND #location = :location"
                )
                matched = current is not None and all(
                    current.get(names[name]) == vals[value]
                    for name, value in [
                        ("#available", ":available"), ("#reserved", ":reserved"),
                        ("#onHand", ":onHand"), ("#product", ":product"), ("#location", ":location"),
                    ]
                )
                if matched:
                    if kind == "Update":
                        assert condition.endswith(" AND #available >= :quantity")
                        matched = current["availableQuantity"] >= vals[":quantity"]
                    else:
                        assert kind == "ConditionCheck"
                        assert condition.endswith(" AND #available < :quantity")
                        matched = current["availableQuantity"] < vals[":quantity"]
            if not matched or decision["pk"] in self.items:
                raise aws_error("TransactionCanceledException")
            if kind == "Update":
                assert action["UpdateExpression"] == (
                    "SET #available = #available - :quantity, #reserved = #reserved + :quantity, #updated = :updated"
                )
                current["availableQuantity"] -= vals[":quantity"]
                current["reservedQuantity"] += vals[":quantity"]
                current["updatedAt"] = vals[":updated"]
            self.items[decision["pk"]] = decision
            self.commits += 1
            if self.lose_response:
                self.lose_response = False
                raise ReadTimeoutError(endpoint_url="https://example.invalid")
        return {}


@pytest.fixture(autouse=True)
def disable_sleep(monkeypatch):
    monkeypatch.setattr("inventory.repository.time.sleep", lambda _: None)


@pytest.mark.parametrize("bad", [
    {"quantity": 0}, {"quantity": -1}, {"quantity": True}, {"quantity": 2.0},
    {"quantity": "2"}, {"quantity": 10**38}, {"orderId": ""}, {"productId": "PROD#1"},
    {"action": "release"}, {"unexpected": "x"},
])
def test_invalid_event_never_builds_repository(monkeypatch, bad):
    def fail():
        pytest.fail("Validation must not initialise AWS.")
    monkeypatch.setattr(handler, "build_repository", fail)
    assert handler.lambda_handler(event(**bad), None)["status"] == "INVALID_REQUEST"


def test_non_mapping_event():
    with pytest.raises(InvalidRequest):
        ReservationRequest.from_event(None)


def test_reservation_preserves_physical_stock_and_replays():
    fake = AtomicFake(stock())
    repo = InventoryRepository(fake, TABLE)
    first = repo.reserve(request())
    assert first == {"status": "RESERVED", "orderId": "ORD-001", "productId": "PROD-001",
                     "quantity": 2, "reservationId": "RES-ORD-001"}
    assert repo.reserve(request()) == first
    assert fake.commits == 1
    record = fake.items["STOCK#PROD-001"]
    assert (record["onHandQuantity"], record["availableQuantity"], record["reservedQuantity"]) == (100, 98, 2)
    assert fake.items["RESERVATION#ORD-001"]["requestHash"] == request().request_hash


@pytest.mark.parametrize("second", [request(quantity=3), request(product="PROD-002")])
def test_conflicting_replay(second):
    fake = AtomicFake(stock(), stock("PROD-002"))
    repo = InventoryRepository(fake, TABLE)
    repo.reserve(request())
    assert repo.reserve(second)["code"] == "IDEMPOTENCY_CONFLICT"
    assert fake.commits == 1
    assert fake.items["STOCK#PROD-002"]["availableQuantity"] == 100


def test_insufficient_stock_is_durable_and_stable_after_restock():
    fake = AtomicFake(stock(available=1))
    repo = InventoryRepository(fake, TABLE)
    result = repo.reserve(request())
    assert result["status"] == "REJECTED" and result["code"] == "INSUFFICIENT_STOCK"
    assert fake.items["STOCK#PROD-001"]["availableQuantity"] == 1
    assert "reservationId" not in fake.items["RESERVATION#ORD-001"]
    fake.items["STOCK#PROD-001"] = stock(available=100)
    assert repo.reserve(request()) == result
    assert repo.reserve(request(quantity=3))["status"] == "CONFLICT"
    assert repo.reserve(request(order="ORD-002"))["status"] == "RESERVED"


def test_unknown_product_rejection_stable_after_seed():
    fake = AtomicFake()
    repo = InventoryRepository(fake, TABLE)
    result = repo.reserve(request())
    assert result["code"] == "PRODUCT_NOT_FOUND"
    fake.items["STOCK#PROD-001"] = stock()
    assert repo.reserve(request()) == result


def test_competing_orders_cannot_oversell():
    fake = AtomicFake(stock(available=5), barrier=threading.Barrier(2))
    repo = InventoryRepository(fake, TABLE)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(repo.reserve, [request(quantity=4), request(order="ORD-002", quantity=4)]))
    assert sorted(r["status"] for r in results) == ["REJECTED", "RESERVED"]
    assert fake.items["STOCK#PROD-001"]["availableQuantity"] == 1
    assert fake.items["STOCK#PROD-001"]["reservedQuantity"] == 4
    assert fake.commits == 2


def test_concurrent_identical_requests_only_commit_once():
    fake = AtomicFake(stock(), barrier=threading.Barrier(2))
    repo = InventoryRepository(fake, TABLE)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(repo.reserve, [request(), request()]))
    assert first == second
    assert fake.commits == 1
    assert fake.items["STOCK#PROD-001"]["availableQuantity"] == 98


def test_concurrent_conflicting_requests_only_one_wins():
    fake = AtomicFake(stock(), stock("PROD-002"), barrier=threading.Barrier(2))
    repo = InventoryRepository(fake, TABLE)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(repo.reserve, [request(), request(product="PROD-002")]))
    assert sorted(r["status"] for r in results) == ["CONFLICT", "RESERVED"]
    assert fake.commits == 1
    assert sum(fake.items[f"STOCK#PROD-00{i}"]["reservedQuantity"] for i in (1, 2)) == 2


def test_response_lost_after_commit_reconciles_without_second_write():
    fake = AtomicFake(stock())
    fake.lose_response = True
    result = InventoryRepository(fake, TABLE, max_attempts=1).reserve(request())
    assert result["status"] == "RESERVED"
    assert fake.commits == 1
    assert fake.items["STOCK#PROD-001"]["availableQuantity"] == 98


def test_ambiguous_rejection_response_also_reconciles():
    fake = AtomicFake(stock(available=0))
    fake.lose_response = True
    assert InventoryRepository(fake, TABLE, max_attempts=1).reserve(request())["code"] == "INSUFFICIENT_STOCK"
    assert fake.commits == 1


@pytest.mark.parametrize("failure", ["TransactionCanceledException", "ThrottlingException", "InternalServerError"])
def test_transient_failures_are_not_stock_rejection(failure):
    fake = AtomicFake(stock())
    fake.failure = failure
    repo = InventoryRepository(fake, TABLE, max_attempts=2)
    assert repo.reserve(request()) == {
        "status": "RETRYABLE", "code": "RESERVATION_UNCERTAIN", "orderId": "ORD-001",
    }
    assert fake.attempts == 2 and fake.commits == 0
    assert "RESERVATION#ORD-001" not in fake.items
    fake.failure = None
    assert repo.reserve(request())["status"] == "RESERVED"


def test_access_denied_is_not_a_business_rejection():
    fake = AtomicFake(stock())
    fake.failure = "AccessDeniedException"
    with pytest.raises(ClientError, match="AccessDeniedException"):
        InventoryRepository(fake, TABLE).reserve(request())
    assert fake.commits == 0


@pytest.mark.parametrize("changed", [{"reservedQuantity": -1}, {"availableQuantity": Decimal("1.5")},
                                     {"onHandQuantity": 500}, {"locationId": "STORE-999"}])
def test_corrupt_stock_is_not_a_business_rejection(changed):
    fake = AtomicFake({**stock(), **changed})
    with pytest.raises(InvalidRecord):
        InventoryRepository(fake, TABLE).reserve(request())
    assert fake.attempts == 0


def test_handler_uses_plain_internal_result(monkeypatch):
    repo = InventoryRepository(AtomicFake(stock()), TABLE)
    monkeypatch.setattr(handler, "build_repository", lambda: repo)
    assert handler.lambda_handler(event(), None)["reservationId"] == "RES-ORD-001"


def test_handler_missing_table_fails_before_aws(monkeypatch):
    monkeypatch.delenv("INVENTORY_TABLE_NAME", raising=False)
    with pytest.raises(RuntimeError, match="INVENTORY_TABLE_NAME"):
        handler.lambda_handler(event(), None)


@pytest.mark.parametrize("item,kind,status", [
    (stock(), "Update", "RESERVED"),
    (stock(available=0), "ConditionCheck", "REJECTED"),
    (None, "ConditionCheck", "REJECTED"),
])
def test_real_botocore_sdk_request_shapes(monkeypatch, item, kind, status):
    # Stubber validates the actual low-level AWS operation model, with no network.
    monkeypatch.setattr("inventory.repository.utc_timestamp", lambda: "2026-12-30T00:00:00.000Z")
    client = boto3.client("dynamodb", region_name="ap-south-1",
                          aws_access_key_id="testing", aws_secret_access_key="testing")
    repo = InventoryRepository(client, TABLE)
    req = request()
    actions, record = repo._transaction(req, item)
    assert kind in actions[0] and record["status"] == status
    with Stubber(client) as stub:
        for key, response in [
            (req.decision_key, {}),
            (req.stock_key, {"Item": encode(item)} if item is not None else {}),
        ]:
            stub.add_response("get_item", response, {
                "TableName": TABLE, "Key": {"pk": {"S": key}}, "ConsistentRead": True,
            })
        stub.add_response("transact_write_items", {}, {"TransactItems": actions})
        assert repo.reserve(req)["status"] == status
        stub.assert_no_pending_responses()


def test_corrupt_decision_fingerprint_not_classified_as_conflict():
    fake = AtomicFake(stock())
    repo = InventoryRepository(fake, TABLE)
    repo.reserve(request())
    fake.items["RESERVATION#ORD-001"]["requestHash"] = "corrupt"
    with pytest.raises(InvalidRecord, match="fingerprint"):
        repo.reserve(request())


def test_unavailable_read_remains_retryable():
    class Unavailable(AtomicFake):
        def get_item(self, **kwargs):
            raise ReadTimeoutError(endpoint_url="https://example.invalid")
    fake = Unavailable(stock())
    assert InventoryRepository(fake, TABLE).reserve(request())["status"] == "RETRYABLE"
    assert fake.attempts == 0


def test_validation_transaction_cancellation_propagates():
    class InvalidTransaction(AtomicFake):
        def transact_write_items(self, **kwargs):
            raise ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "invalid"},
                               "CancellationReasons": [{"Code": "ValidationError"}, {"Code": "None"}]},
                              "TransactWriteItems")
    with pytest.raises(ClientError, match="TransactionCanceledException"):
        InventoryRepository(InvalidTransaction(stock()), TABLE).reserve(request())
