"""Task 5 acceptance against the real deployed, seeded synthetic prototype.

Default-off. No infrastructure mutation, cleanup, seed writes or queue deletion.
Only the bounded public POST workload changes domain data.
"""

import importlib.util
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from order_management.models import OrderRequest
from lanka_fresh_common.serialization import canonical_json

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("lf_acceptance_client", ROOT / "scripts/prototype_client.py")
cli = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = cli
SPEC.loader.exec_module(cli)
pytestmark = pytest.mark.integration


def stock_counts(stock):
    assert stock is not None, "Expected seeded stock record."
    return tuple(stock[name] for name in ("onHandQuantity", "availableQuantity", "reservedQuantity"))


def absent(client, request):
    assert client.inspect_order(request.order_id) is None
    assert client.inspect_outbox(request.order_id) is None
    assert client.inspect_inventory(request.product_id, request.order_id)["reservation"] is None


@pytest.fixture(scope="module")
def live(request):
    config = request.config
    # Do not even read Terraform outputs or discover credentials unless opted in.
    if not config.getoption("--lf-live"):
        pytest.skip("Live integration disabled.")
    run_id = config.getoption("--lf-run-id")
    deployment = cli.load_outputs(config.getoption("--lf-account"), config.getoption("--lf-outputs-file"))
    profile = config.getoption("--lf-profile")
    client = cli.PrototypeClient.connect(deployment, profile)
    # A unique run is necessary but not sufficient: only run on freshly seeded
    # stock with no competing writers. Do not silently reset inventory.
    cases = {
        "normal": OrderRequest(f"accept-{run_id}-normal", "CUST-001", "PROD-001", 2),
        "invalid": OrderRequest(f"accept-{run_id}-invalid", "CUST-001", "PROD-001", 1),
        "empty": OrderRequest(f"accept-{run_id}-empty", "CUST-001", "PROD-005", 1),
        "race-a": OrderRequest(f"accept-{run_id}-race-a", "CUST-001", "PROD-004", 3),
        "race-b": OrderRequest(f"accept-{run_id}-race-b", "CUST-001", "PROD-004", 3),
    }
    for product, quantity in (("PROD-001", 100), ("PROD-004", 5), ("PROD-005", 0)):
        assert stock_counts(client.inspect_inventory(product)["stock"]) == (quantity, quantity, 0), (
            "Acceptance requires pristine seeded stock. Do not rerun on a used dataset."
        )
    for case in cases.values():
        absent(client, case)
    return client, cases, profile, int(time.time() * 1000)


@pytest.fixture(scope="module")
def accepted(live):
    client, cases, _, _ = live
    order = cases["normal"]
    before = client.inspect_inventory(order.product_id, order.order_id)
    result = client.place_order(order)
    # A 202/timeout is not a passing clean-path acceptance. Reconcile same key
    # manually in Task 5; never create another order to make a test pass.
    assert result["httpStatus"] == 201
    assert cli.accepted_result(result, order)
    return order, before


def test_T01_order_accepted(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    stored = client.inspect_order(order.order_id)
    assert cli.fields_match(stored, {"orderId": order.order_id, **order.fields(),
                                     "status": "PENDING_PAYMENT", "reservationId": order.reservation_id,
                                     "requestHash": order.request_hash, "idempotencyKey": order.key})


def test_T02_stock_reserved_not_physically_deducted(live, accepted):
    client, _, _, _ = live
    order, before = accepted
    after = client.inspect_inventory(order.product_id, order.order_id)
    assert stock_counts(before["stock"]) == (100, 100, 0)
    assert stock_counts(after["stock"]) == (100, 98, 2)
    assert cli.fields_match(after["reservation"], {"orderId": order.order_id,
        "productId": order.product_id, "quantity": 2, "status": "RESERVED",
        "reservationId": order.reservation_id})


def raw_status(client, method, path, *, body=None, key=None, signed=False):
    """Only the two negative-test requests; never print credential headers."""
    url = client.deployment.base_url + path
    data = canonical_json(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
        headers["Idempotency-Key"] = key
    if signed:
        aws_request = AWSRequest(method=method, url=url, data=data, headers=headers)
        credentials = client.api.session.get_credentials().get_frozen_credentials()
        SigV4Auth(credentials, "execute-api", client.deployment.region).add_auth(aws_request)
        headers = dict(aws_request.headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(cli.NoRedirect()).open(req, timeout=35) as response:
            return response.status, cli.public_response(response.status, cli.parse_http_json(response))["body"]
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                return exc.code, cli.public_response(exc.code, cli.parse_http_json(exc))["body"]
            except cli.ClientFailure:
                return exc.code, {}


def test_T03_invalid_quantity_no_write(live):
    client, cases, _, _ = live
    order = cases["invalid"]
    before = client.inspect_inventory(order.product_id)["stock"]
    status, body = raw_status(client, "POST", "/orders", body={**order.fields(), "quantity": 0},
                              key=order.key, signed=True)
    assert status == 400 and body.get("code") == "INVALID_REQUEST"
    absent(client, order)
    assert client.inspect_inventory(order.product_id)["stock"] == before


def test_T04_out_of_stock_no_event(live):
    client, cases, _, _ = live
    order = cases["empty"]
    result = client.place_order(order)
    assert result["httpStatus"] == 409 and result["body"].get("code") == "INSUFFICIENT_STOCK"
    assert client.inspect_order(order.order_id)["status"] == "REJECTED"
    decision = client.inspect_inventory(order.product_id, order.order_id)
    assert stock_counts(decision["stock"]) == (0, 0, 0)
    assert cli.fields_match(decision["reservation"], {"orderId": order.order_id, "status": "REJECTED",
                                                      "code": "INSUFFICIENT_STOCK"})
    assert client.inspect_outbox(order.order_id) is None


def test_T05_identical_replay(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    before = client.inspect_inventory(order.product_id, order.order_id)
    result = client.place_order(order)
    assert result["httpStatus"] == 200 and cli.accepted_result(result, order)
    assert client.inspect_inventory(order.product_id, order.order_id) == before
    assert client.inspect_outbox(order.order_id)["eventId"] == order.event_id


def test_T06_conflicting_replay(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    before = client.inspect_inventory(order.product_id, order.order_id)
    changed = OrderRequest(order.key, order.customer_id, order.product_id, order.quantity + 1)
    result = client.place_order(changed)
    assert result["httpStatus"] == 409 and result["body"].get("code") == "IDEMPOTENCY_CONFLICT"
    assert client.inspect_inventory(order.product_id, order.order_id) == before
    assert client.inspect_order(order.order_id)["requestHash"] == order.request_hash


def test_T07_competing_reservations(live):
    client, cases, profile, _ = live
    # Separate sessions for concurrent signing. No new keys on error.
    other = cli.PrototypeClient.connect(client.deployment, profile)
    requests = [cases["race-a"], cases["race-b"]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(c.place_order, o) for c, o in zip((client, other), requests)]
        results = [job.result(timeout=45) for job in jobs]
    assert sorted(result["httpStatus"] for result in results) == [201, 409]
    for order, result in zip(requests, results):
        decision = client.inspect_inventory(order.product_id, order.order_id)
        assert stock_counts(decision["stock"]) == (5, 2, 3)
        stored = client.inspect_order(order.order_id)
        if result["httpStatus"] == 201:
            assert cli.accepted_result(result, order)
            assert decision["reservation"]["reservationId"] == order.reservation_id
            assert stored["status"] == "PENDING_PAYMENT"
            assert client.inspect_outbox(order.order_id) is not None
        else:
            assert result["body"].get("code") == "INSUFFICIENT_STOCK"
            assert decision["reservation"]["status"] == "REJECTED"
            assert stored["status"] == "REJECTED"
            assert client.inspect_outbox(order.order_id) is None


def test_T09_acceptance_has_matching_outbox(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    stored = client.inspect_order(order.order_id)
    event = client.inspect_outbox(order.order_id)
    assert cli.fields_match(event, {"eventId": order.event_id, "aggregateId": order.order_id,
                                    "eventType": "OrderPlaced", "schemaVersion": 1,
                                    "correlationId": order.key, "occurredAt": stored["updatedAt"]})
    assert cli.fields_match(event["payload"], {"orderId": order.order_id, **order.fields(),
                                              "reservationId": order.reservation_id,
                                              "status": "PENDING_PAYMENT"})


def test_T10_event_delivered_and_outbox_published(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    observed = client.verify_event(order.order_id, polls=12)
    assert observed["verified"], "Matching SQS delivery not observed in bounded poll window."
    # SQS delivery can precede the publisher's final DynamoDB update.
    for _ in range(6):
        event = client.inspect_outbox(order.order_id)
        if event is not None and event["status"] == "PUBLISHED":
            break
        time.sleep(2)
    assert event is not None and event["status"] == "PUBLISHED"
    assert observed["event"]["detail"] == cli.OutboxEvent.from_item(event).detail


def test_T12_retrieve_order(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    result = client.get_order(order.order_id)
    assert result["httpStatus"] == 200 and cli.accepted_result(result, order)
    assert "idempotencyKey" not in result["body"] and "requestHash" not in result["body"]


def log_marker(logs, group, identity, marker, start):
    # Filter on a synthetic ID; do not store log bodies or stream names.
    for _ in range(6):
        args = {"logGroupName": group, "startTime": start,
                "filterPattern": f'"{identity}"', "limit": 100}
        for _page in range(3):
            result = logs.filter_log_events(**args)
            if any(marker in event.get("message", "") and identity in event.get("message", "")
                   for event in result.get("events", [])):
                return True
            cursor = result.get("nextToken")
            if not cursor or cursor == args.get("nextToken"):
                break
            args["nextToken"] = cursor
        time.sleep(5)
    return False


def test_T13_correlated_cloudwatch_log_markers(live, accepted):
    client, _, _, start = live
    order, _ = accepted
    prefix = client.deployment.orders.removesuffix("-orders")
    logs = client.api.session.client("logs", config=cli.SDK_CONFIG)
    assert log_marker(logs, f"/aws/lambda/{prefix}-order-management", order.order_id,
                      "Order transition:", start)
    assert log_marker(logs, f"/aws/lambda/{prefix}-outbox-publisher", order.event_id,
                      "outbox_published", start)


def test_T14_unsigned_get_denied(live, accepted):
    client, _, _, _ = live
    order, _ = accepted
    # Positive signed control on the same route prevents a missing route
    # returning a misleading 403 from counting as IAM protection.
    assert client.get_order(order.order_id)["httpStatus"] == 200
    status, _ = raw_status(client, "GET", "/orders/" + order.order_id)
    assert status == 403
