"""REST API Gateway proxy and internal scheduled order-recovery entry point."""
import base64
import binascii
import json
import logging
from typing import Any

import boto3
from botocore.config import Config

from lanka_fresh_common.config import required_env
from lanka_fresh_common.http import json_response
from order_management.inventory_client import InventoryClient
from order_management.models import InvalidRequest, InvalidRecord, OrderRequest, Order, ACCEPTED, PENDING, valid_id
from order_management.repository import OrderRepository, SDK_ERRORS
from order_management.service import OrderService, IdempotencyConflict

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


def build_service() -> OrderService:
    # No AWS calls or credential discovery at import time.
    orders = required_env("ORDERS_TABLE_NAME")
    outbox = required_env("OUTBOX_TABLE_NAME")
    inventory = required_env("INVENTORY_FUNCTION_NAME")
    ddb = boto3.client("dynamodb", config=Config(connect_timeout=2, read_timeout=3,
                                                retries={"mode": "standard", "total_max_attempts": 2}))
    invoker = boto3.client("lambda", config=Config(connect_timeout=2, read_timeout=15,
                                                  retries={"mode": "standard", "total_max_attempts": 1}))
    return OrderService(OrderRepository(ddb, orders, outbox), InventoryClient(invoker, inventory))


def _idempotency_key(event: dict[str, Any]) -> str:
    # REST API Gateway may supply both headers and multiValueHeaders.
    # Multiple different values, or malformed header objects, are ambiguous.
    values = []
    for field, multi in (("headers", False), ("multiValueHeaders", True)):
        headers = event.get(field)
        if headers is None:
            continue
        if not isinstance(headers, dict):
            raise InvalidRequest("Invalid HTTP headers.")
        for name, value in headers.items():
            if not isinstance(name, str) or name.lower() != "idempotency-key":
                continue
            if multi:
                if not isinstance(value, list) or not value:
                    raise InvalidRequest("Invalid Idempotency-Key header.")
                values.extend(value)
            else:
                values.append(value)
    if not values or not all(valid_id(v) and v == values[0] for v in values):
        raise InvalidRequest("Provide one unambiguous Idempotency-Key.")
    return values[0]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidRequest("Duplicate JSON property.")
        result[key] = value
    return result


def _request(event: dict[str, Any]) -> OrderRequest:
    key = _idempotency_key(event)
    body = event.get("body")
    if not isinstance(body, str) or len(body) > 12_000:
        raise InvalidRequest("Expected a small JSON order body.")
    try:
        raw = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") is True else body.encode("utf-8")
        if len(raw) > 8192:
            raise InvalidRequest("Order body exceeds 8 KiB.")
        return OrderRequest.from_body(key, json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object))
    except (UnicodeError, binascii.Error, ValueError, RecursionError) as exc:
        if isinstance(exc, InvalidRequest):
            raise
        raise InvalidRequest("Invalid JSON order body.") from exc


def _error(http_status: int, code: str, message: str, **fields: Any) -> dict[str, Any]:
    return json_response(http_status, {"code": code, "message": message, **fields})


def _submission_response(order: Order, created: bool) -> dict[str, Any]:
    public = order.public()
    if order.status == ACCEPTED:
        return json_response(201 if created else 200, {**public, "message": "Order accepted and stock reserved."})
    if order.status == PENDING:
        return json_response(202, {**public, "message": "Order intent recorded; reservation or acceptance is being reconciled."})
    code = order.rejection_code
    message = "Requested quantity is not available." if code == "INSUFFICIENT_STOCK" else "Requested product does not exist."
    return _error(409 if code == "INSUFFICIENT_STOCK" else 404, code, message, **public)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        return _error(400, "INVALID_REQUEST", "Invalid event.")
    # Only a direct, IAM-authorised Scheduler invocation uses this envelope.
    # API Gateway always has httpMethod and resource, so an HTTP body cannot trigger recovery.
    if event == {"action": "recover_pending_orders"}:
        result = build_service().recover(context)
        LOG.info("Order recovery summary: %s", result)
        return result

    resource = event.get("resource")
    method = event.get("httpMethod")
    if resource not in ("/orders", "/orders/{orderId}"):
        return _error(404, "NOT_FOUND", "Unknown API resource.")
    try:
        if resource == "/orders" and method == "POST":
            request = _request(event)
            order, created = build_service().submit(request)
            return _submission_response(order, created)
        if resource == "/orders/{orderId}" and method == "GET":
            params = event.get("pathParameters")
            order_id = params.get("orderId") if isinstance(params, dict) else None
            if not valid_id(order_id):
                raise InvalidRequest("Invalid orderId.")
            order = build_service().repository.get(order_id)
            if order is None:
                return _error(404, "ORDER_NOT_FOUND", "Requested order does not exist.")
            return json_response(200, order.public())
        return _error(405, "METHOD_NOT_ALLOWED", "Unsupported HTTP method.")
    except InvalidRequest as exc:
        return _error(400, "INVALID_REQUEST", str(exc))
    except IdempotencyConflict as exc:
        return _error(409, "IDEMPOTENCY_CONFLICT", str(exc))
    except (*SDK_ERRORS, InvalidRecord, RuntimeError):
        LOG.exception("Order operation unavailable.")
        return _error(503, "SERVICE_UNAVAILABLE", "Unable to establish a reliable order response. Retry with the same Idempotency-Key.")
