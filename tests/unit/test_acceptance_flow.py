"""Exercise the real application services across simulated service boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from order_management.models import OrderRequest
from order_management.handler import lambda_handler as order_handler
from outbox_publisher.handler import process_stream, recover
from outbox_publisher.repository import LEASE_SECONDS
from test_order_management import env as order_env, post, get, body
from test_outbox_publisher import setup, stream


def test_T08_then_T11_recover_same_order_and_event(order_env):
    orders, inventory, _, _ = order_env
    request = OrderRequest("recovery-chain", "CUST-001", "PROD-001", 2)
    orders.fail_transition = True
    response = order_handler(post(request.key), None)
    assert response["statusCode"] == 202
    assert orders.orders[request.order_id]["status"] == "PENDING_STOCK"
    assert orders.events == {}
    assert inventory.items["STOCK#PROD-001"]["availableQuantity"] == 98

    orders.fail_transition = False
    assert order_handler({"action": "recover_pending_orders"}, None)["accepted"] == 1
    event = orders.events[request.event_id]
    table, bus, clock, service = setup(event)
    table.fail_mark = True
    assert process_stream([stream(event)], service, None)["batchItemFailures"]
    assert table.items[request.event_id]["status"] == "PUBLISHING"
    first = json.loads(bus.calls[0]["Detail"])

    clock.now += LEASE_SECONDS
    table.fail_mark = False
    assert recover(service, None)["published"] == 1
    assert json.loads(bus.calls[1]["Detail"]) == first
    assert table.items[request.event_id]["status"] == "PUBLISHED"
    assert process_stream([stream(event)], service, None) == {"batchItemFailures": []}
    assert len(bus.calls) == 2
    assert order_handler(post(request.key), None)["statusCode"] == 200
    assert body(order_handler(get(request.order_id), None))["reservationId"] == request.reservation_id
    assert inventory.items["STOCK#PROD-001"]["availableQuantity"] == 98
    assert inventory.items["STOCK#PROD-001"]["reservedQuantity"] == 2
    assert len(orders.orders) == len(orders.events) == 1


def test_T07_competing_orders_only_accepted_order_can_publish(order_env):
    orders, inventory, _, _ = order_env
    requests = [OrderRequest(f"compete-{i}", "CUST-001", "PROD-004", 3) for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda req: order_handler(post(req.key, productId=req.product_id,
                                                                 quantity=req.quantity), None), requests))
    assert sorted(response["statusCode"] for response in responses) == [201, 409]
    winner = requests[next(i for i, response in enumerate(responses) if response["statusCode"] == 201)]
    assert set(orders.events) == {winner.event_id}
    stock = inventory.items["STOCK#PROD-004"]
    assert (stock["onHandQuantity"], stock["availableQuantity"], stock["reservedQuantity"]) == (5, 2, 3)
    event = orders.events[winner.event_id]
    table, bus, _, service = setup(event)
    assert process_stream([stream(event)], service, None) == {"batchItemFailures": []}
    assert table.items[winner.event_id]["status"] == "PUBLISHED"
    assert len(bus.calls) == 1
    assert json.loads(bus.calls[0]["Detail"])["aggregateId"] == winner.order_id


@pytest.mark.parametrize("product,quantity,status", [("PROD-005", 1, 409), ("PROD-001", 0, 400)])
def test_T03_T04_rejected_or_invalid_order_never_publishes(order_env, product, quantity, status):
    orders, inventory, _, _ = order_env
    before = dict(inventory.items[f"STOCK#{product}"])
    assert order_handler(post("invalid-or-rejected", productId=product, quantity=quantity), None)["statusCode"] == status
    assert not orders.events
    assert inventory.items[f"STOCK#{product}"] == before
    _, bus, _, service = setup()
    assert recover(service, None)["published"] == 0
    assert not bus.calls
