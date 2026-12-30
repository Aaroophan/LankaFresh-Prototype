"""Operator CLI for the Lanka Fresh academic prototype (no deployment actions)."""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from inventory.models import Stock
from lanka_fresh_common.serialization import canonical_json, sha256_json
from lanka_fresh_common.time_utils import utc_timestamp
from order_management.models import InvalidRequest, Order, OrderRequest, valid_id
from outbox_publisher.models import OutboxEvent

ROOT = Path(__file__).resolve().parents[1]
REGION = "ap-south-1"
PROFILE = "lanka-fresh-terraform"
ACCOUNT = re.compile(r"[0-9]{12}")
PREFIX = r"[a-z][a-z0-9-]{2,30}[a-z0-9]"
API_URL = re.compile(r"https://[a-z0-9]+\.execute-api\.ap-south-1\.amazonaws\.com/demo")
ORDER_ID = re.compile(r"ORD-[a-f0-9]{64}")
EVIDENCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.json")
MAX_RESPONSE_BYTES = 65536
SDK_CONFIG = Config(connect_timeout=3, read_timeout=15,
                    retries={"mode": "standard", "total_max_attempts": 1},
                    ignore_configured_endpoint_urls=True)


class ClientFailure(RuntimeError):
    """A safe, operator-facing error (no raw SDK or HTTP error text)."""


@dataclass(frozen=True)
class Deployment:
    region: str
    base_url: str
    orders: str
    inventory: str
    outbox: str
    queue_url: str
    account_id: str

    @classmethod
    def from_outputs(cls, outputs: Any, expected_account: str) -> "Deployment":
        if not isinstance(expected_account, str) or not ACCOUNT.fullmatch(expected_account):
            raise ClientFailure("Provide your verified 12-digit AWS account ID.")
        try:
            if not isinstance(outputs, dict):
                raise ValueError
            def output(name):
                return outputs[name]["value"]

            region = output("aws_region")
            base_url = output("api_base_url")
            tables = output("dynamodb_table_names")
            if (region != REGION or not isinstance(base_url, str)
                or not API_URL.fullmatch(base_url)
                or not isinstance(tables, dict)
                or set(tables) != {"orders", "inventory", "outbox"}):
                raise ValueError
            orders = tables["orders"]
            if not isinstance(orders, str) or not re.fullmatch(PREFIX + r"-orders", orders):
                raise ValueError
            prefix = orders.removesuffix("-orders")
            inventory = prefix + "-inventory"
            outbox = prefix + "-order-outbox"
            queue = f"https://sqs.{REGION}.amazonaws.com/{expected_account}/{prefix}-event-verification"
            if (tables["inventory"] != inventory or tables["outbox"] != outbox
                or output("verification_queue_url") != queue):
                raise ValueError
            return cls(region, base_url, orders, inventory, outbox, queue, expected_account)
        except (KeyError, ValueError, TypeError):
            raise ClientFailure("Terraform outputs do not match the Mumbai prototype contract and account.") from None


def load_outputs(expected_account: str, path: Path | None = None,
                 root: Path = ROOT) -> Deployment:
    """Read local Terraform state outputs, never run plan/apply."""
    try:
        if path is None:
            result = subprocess.run(
                ["terraform", f"-chdir={root / 'infrastructure'}", "output", "-json"],
                capture_output=True, text=True, encoding="utf-8", timeout=30, check=True,
            )
            raw = result.stdout
        else:
            raw = path.read_text(encoding="utf-8-sig")
        outputs = json.loads(raw)
    except (OSError, UnicodeError, subprocess.SubprocessError, ValueError):
        raise ClientFailure("Cannot read Terraform outputs. Deploy in Task 5 first, or supply a trusted local output JSON file.") from None
    return Deployment.from_outputs(outputs, expected_account)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward signed headers or session tokens to a redirected location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_http_json(response: Any) -> dict[str, Any]:
    raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ClientFailure("API response exceeded the client size limit.")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ClientFailure("API response is not a JSON object. Outcome may be uncertain.") from None
    if not isinstance(value, dict):
        raise ClientFailure("API response is not a JSON object.")
    return value


PUBLIC_FIELDS = {
    "orderId", "customerId", "productId", "quantity", "status",
    "reservationId", "createdAt", "updatedAt", "rejectionCode", "code",
}
CODES = {
    "INVALID_REQUEST", "ORDER_NOT_FOUND", "PRODUCT_NOT_FOUND",
    "INSUFFICIENT_STOCK", "IDEMPOTENCY_CONFLICT", "METHOD_NOT_ALLOWED",
    "SERVICE_UNAVAILABLE", "NOT_FOUND",
}
STATES = {"PENDING_STOCK", "PENDING_PAYMENT", "REJECTED"}


def public_response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    # Keep domain fields only. Gateway/IAM errors can contain principal ARNs or
    # portions of a signed request. Never print raw messages, headers or bodies.
    public = {}
    for name in PUBLIC_FIELDS:
        value = body.get(name)
        if name in {"code", "rejectionCode"}:
            if isinstance(value, str) and value in CODES:
                public[name] = value
        elif name == "status":
            if isinstance(value, str) and value in STATES:
                public[name] = value
        elif name == "quantity":
            if type(value) is int and 1 <= value <= 10**38 - 1:
                public[name] = value
        elif name in {"createdAt", "updatedAt"}:
            if isinstance(value, str) and re.fullmatch(r"[0-9T:.+-]{10,35}Z", value):
                public[name] = value
        elif valid_id(value):
            public[name] = value
    return {"httpStatus": status, "body": public}


class SignedApi:
    def __init__(self, deployment: Deployment, session: Any, opener: Any = None):
        self.deployment = deployment
        self.session = session
        self.opener = opener if opener is not None else urllib.request.build_opener(NoRedirect())

    def request(self, method: str, path: str, *, order: OrderRequest | None = None) -> dict[str, Any]:
        if method == "POST" and path == "/orders" and isinstance(order, OrderRequest):
            data = canonical_json(order.fields()).encode("utf-8")
            headers = {"Content-Type": "application/json", "Idempotency-Key": order.key}
        elif method == "GET" and order is None and re.fullmatch(r"/orders/ORD-[a-f0-9]{64}", path):
            data = None
            headers = {}
        else:
            raise ClientFailure("Unsupported API operation.")
        headers["Accept"] = "application/json"
        url = self.deployment.base_url + path
        credentials = self.session.get_credentials()
        if credentials is None:
            raise ClientFailure("AWS credentials unavailable. Restore the configured login profile.")
        signed = AWSRequest(method=method, url=url, data=data, headers=headers)
        SigV4Auth(credentials.get_frozen_credentials(), "execute-api", self.deployment.region).add_auth(signed)
        request = urllib.request.Request(url, data=data, headers=dict(signed.headers), method=method)
        # No automatic POST retries, no redirects. Preserve the key if the result
        # is lost. 35s exceeds the configured 29s API integration timeout.
        try:
            with self.opener.open(request, timeout=35) as response:
                return public_response(response.status, parse_http_json(response))
        except urllib.error.HTTPError as error:
            with error:
                if 300 <= error.code < 400:
                    raise ClientFailure("Unexpected API redirect blocked.") from None
                try:
                    return public_response(error.code, parse_http_json(error))
                except ClientFailure:
                    return {"httpStatus": error.code, "body": {}}
        except (OSError, urllib.error.URLError):
            raise ClientFailure("API transport failed; outcome may be uncertain. Replay only the same order key and payload.") from None


def json_value(value: Any) -> Any:
    """Convert exact DynamoDB numbers without floating-point loss."""
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value() or abs(value) >= 10**38:
            raise ClientFailure("Unexpected non-integer DynamoDB number.")
        return int(value)
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_value(item) for item in value]
    if value is None or type(value) in (bool, str, int):
        return value
    raise ClientFailure("Unexpected DynamoDB attribute type.")


def require_order_id(value: str) -> str:
    if not isinstance(value, str) or not ORDER_ID.fullmatch(value):
        raise ClientFailure("Use the actual deterministic ORD- identifier or the original idempotency key.")
    return value


def order_id_from_key(key: str) -> str:
    if not valid_id(key):
        raise ClientFailure("Invalid idempotency key.")
    return "ORD-" + sha256_json(key)


class PrototypeClient:
    def __init__(self, deployment: Deployment, api: Any, ddb: Any, sqs: Any):
        self.deployment = deployment
        self.api = api
        self.ddb = ddb
        self.sqs = sqs

    @classmethod
    def connect(cls, deployment: Deployment, profile: str) -> "PrototypeClient":
        session = boto3.Session(profile_name=profile, region_name=deployment.region)
        identity = session.client("sts", config=SDK_CONFIG).get_caller_identity()
        if identity.get("Account") != deployment.account_id:
            raise ClientFailure("AWS account mismatch. No prototype operations attempted.")
        return cls(deployment, SignedApi(deployment, session),
                   session.client("dynamodb", config=SDK_CONFIG),
                   session.client("sqs", config=SDK_CONFIG))

    def place_order(self, order: OrderRequest) -> dict[str, Any]:
        result = self.api.request("POST", "/orders", order=order)
        return {**result, "expectedOrderId": order.order_id, "idempotencyKey": order.key}

    def get_order(self, order_id: str) -> dict[str, Any]:
        return self.api.request("GET", "/orders/" + require_order_id(order_id))

    def _get(self, table: str, key_name: str, key: str) -> dict[str, Any] | None:
        response = self.ddb.get_item(TableName=table, Key={key_name: {"S": key}}, ConsistentRead=True)
        item = response.get("Item")
        if not item:
            return None
        decoder = TypeDeserializer()
        return json_value({name: decoder.deserialize(value) for name, value in item.items()})

    def inspect_inventory(self, product_id: str, order_id: str | None = None) -> dict[str, Any]:
        if not valid_id(product_id):
            raise ClientFailure("Invalid product identifier.")
        if order_id is not None:
            require_order_id(order_id)
        stock = self._get(self.deployment.inventory, "pk", f"STOCK#{product_id}")
        if stock is not None:
            Stock.from_item(product_id, stock)
        result = {"stock": stock}
        if order_id is not None:
            result["reservation"] = self._get(self.deployment.inventory, "pk", f"RESERVATION#{order_id}")
        return result

    def inspect_order(self, order_id: str) -> dict[str, Any] | None:
        item = self._get(self.deployment.orders, "orderId", require_order_id(order_id))
        if item is not None:
            order = Order.from_item(item)
            if order.request.order_id != order_id:
                raise ClientFailure("Stored order identity mismatch.")
        return item

    def inspect_outbox(self, order_id: str) -> dict[str, Any] | None:
        item = self._get(self.deployment.outbox, "eventId", f"evt-{require_order_id(order_id)}-placed")
        if item is not None:
            event = OutboxEvent.from_item(item)
            if event.event_id != f"evt-{order_id}-placed":
                raise ClientFailure("Stored event identity mismatch.")
        return item

    def _matching_event(self, message: Any, expected: OutboxEvent) -> dict[str, Any] | None:
        """Return selected wire fields only; never expose receipt handles."""
        try:
            wire = json.loads(message["Body"])
            if (not isinstance(wire, dict)
                or wire.get("version") != "0"
                or wire.get("source") != "lankafresh.order"
                or wire.get("detail-type") != "OrderPlaced"
                or wire.get("account") != self.deployment.account_id
                or wire.get("region") != self.deployment.region
                or not isinstance(wire.get("id"), str) or not wire["id"].strip()
                or canonical_json(wire.get("detail")) != canonical_json(expected.detail)):
                return None
            message_id = message.get("MessageId")
            if not isinstance(message_id, str) or not message_id.strip():
                return None
            return {"messageId": message_id, "eventBridgeEventId": wire["id"],
                    "source": wire["source"], "detail-type": wire["detail-type"],
                    "region": wire["region"], "accountVerified": True,
                    "detail": wire["detail"]}
        except (KeyError, TypeError, ValueError, RecursionError):
            return None

    def verify_event(self, order_id: str, polls: int = 6) -> dict[str, Any]:
        if type(polls) is not int or not 1 <= polls <= 12:
            raise ClientFailure("Poll count must be between 1 and 12.")
        identity = {"orderId": require_order_id(order_id), "eventId": f"evt-{order_id}-placed"}
        item = self.inspect_outbox(order_id)
        if item is None:
            return {**identity, "verified": False, "reason": "OUTBOX_NOT_FOUND", "polls": 0}
        expected = OutboxEvent.from_item(item)
        received = 0
        for index in range(1, polls + 1):
            response = self.sqs.receive_message(
                QueueUrl=self.deployment.queue_url, MaxNumberOfMessages=10,
                WaitTimeSeconds=10, VisibilityTimeout=30,
            )
            messages = response.get("Messages", [])
            received += len(messages)
            for message in messages:
                match = self._matching_event(message, expected)
                if match is not None:
                    return {**identity, "verified": True, "polls": index, "messagesObserved": received,
                            "event": match, "outboxStatusAtStart": expected.status}
        return {**identity, "verified": False, "reason": "NOT_OBSERVED_WITHIN_POLL_LIMIT",
                "polls": polls, "messagesObserved": received,
                "outboxStatusAtStart": expected.status}

    def demo(self, order: OrderRequest, polls: int) -> dict[str, Any]:
        """One new order in a quiet, seeded prototype; never retry with a new key."""
        order_id = order.order_id
        result = {"passed": False, "orderId": order_id, "idempotencyKey": order.key,
                  "checks": {}}
        existing = self.get_order(order_id)
        if existing != {"httpStatus": 404, "body": {"code": "ORDER_NOT_FOUND"}}:
            result.update(reason="NEW_ORDER_NOT_CONFIRMED_ABSENT", initialOrder=existing)
            return result
        before = self.inspect_inventory(order.product_id, order_id)
        result["before"] = before
        if (before["stock"] is None or before["reservation"] is not None
            or before["stock"]["availableQuantity"] < order.quantity):
            result["reason"] = "DEMO_REQUIRES_SEEDED_AVAILABLE_STOCK_AND_NEW_KEY"
            return result
        submitted = self.place_order(order)
        result["submission"] = submitted
        body = submitted["body"]
        expected_order = {"orderId": order_id, **order.fields(),
                          "status": "PENDING_PAYMENT", "reservationId": order.reservation_id}
        if (submitted["httpStatus"] not in (200, 201)
            or not fields_match(body, expected_order)):
            result["reason"] = "ACCEPTANCE_NOT_CONFIRMED_RECONCILE_SAME_KEY"
            return result
        retrieved = self.get_order(order_id)
        after = self.inspect_inventory(order.product_id, order_id)
        stored_order = self.inspect_order(order_id)
        result.update(retrieved=retrieved, after=after, storedOrder=stored_order)
        observed = self.verify_event(order_id, polls)
        outbox = self.inspect_outbox(order_id)
        result.update(eventVerification=observed, outbox=outbox)
        stock_before, stock_after = before["stock"], after["stock"]
        checks = {
            "orderAccepted": retrieved["httpStatus"] == 200
                and fields_match(retrieved["body"], expected_order)
                and fields_match(stored_order, {**expected_order, "idempotencyKey": order.key,
                                                       "requestHash": order.request_hash}),
            "stockReserved": stock_after is not None
                and stock_after["onHandQuantity"] == stock_before["onHandQuantity"]
                and stock_after["availableQuantity"] == stock_before["availableQuantity"] - order.quantity
                and stock_after["reservedQuantity"] == stock_before["reservedQuantity"] + order.quantity
                and fields_match(after["reservation"], {"orderId": order_id,
                    "productId": order.product_id, "quantity": order.quantity,
                    "status": "RESERVED", "reservationId": order.reservation_id}),
            "outboxPublished": fields_match(outbox, {"eventId": order.event_id, "status": "PUBLISHED",
                                                    "correlationId": order.key})
                and fields_match(outbox["payload"], expected_order),
            "eventReceived": observed["verified"] and outbox is not None
                and canonical_json(observed["event"]["detail"]) == canonical_json(OutboxEvent.from_item(outbox).detail),
        }
        result["checks"] = checks
        result["passed"] = all(checks.values())
        if not result["passed"]:
            result["reason"] = "INCOMPLETE_EVIDENCE_INSPECT_EXISTING_ORDER"
        return result


def fields_match(item: Any, expected: dict[str, Any]) -> bool:
    return isinstance(item, dict) and all(
        key in item and type(item[key]) is type(value) and item[key] == value
        for key, value in expected.items()
    )


def evidence_path(name: str, root: Path = ROOT) -> Path:
    if not isinstance(name, str) or not EVIDENCE_NAME.fullmatch(name):
        raise ClientFailure("Evidence must be a simple new .json filename (no directory path).")
    directory = root / "evidence" / "raw"
    # Avoid accidentally writing private results outside the ignored folder.
    if directory.resolve() != (root.resolve() / "evidence" / "raw"):
        raise ClientFailure("Evidence directory must not be redirected.")
    path = directory / name
    if path.exists() or path.is_symlink():
        raise ClientFailure("Evidence filename already exists. Choose a new name.")
    return path


def render_result(command: str, mode: str, result: Any) -> str:
    return json.dumps({"capturedAt": utc_timestamp(), "mode": mode,
                       "command": command, "result": result},
                      indent=2, ensure_ascii=True, allow_nan=False)


def emit(command: str, mode: str, result: Any, path: Path | None = None) -> bool:
    text = render_result(command, mode, result)
    print(text)
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as file:
                file.write(text + "\n")
        except OSError:
            print("Unable to save evidence; result was printed. Do not repeat a new order to recreate evidence.",
                  file=sys.stderr)
            return False
    return True


def add_order_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--customer-id", default="CUST-001")
    parser.add_argument("--product-id", required=True)
    parser.add_argument("--quantity", type=int, required=True)
    parser.add_argument("--idempotency-key", required=True, help="Stable key; reuse exactly for retries.")


def add_identity_args(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    identity = parser.add_mutually_exclusive_group(required=required)
    identity.add_argument("--order-id")
    identity.add_argument("--idempotency-key")


def identity_from_args(args: argparse.Namespace) -> str | None:
    if args.idempotency_key is not None:
        return order_id_from_key(args.idempotency_key)
    if args.order_id is not None:
        return require_order_id(args.order_id)
    return None


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", help="Explicitly allow calls to the Task 5 deployment.")
    cli.add_argument("--profile", default=PROFILE)
    cli.add_argument("--expected-account-id", default=os.environ.get("TF_VAR_expected_account_id"))
    cli.add_argument("--outputs-file", type=Path, help="Trusted local Terraform output -json file; otherwise read state.")
    cli.add_argument("--evidence", help="New JSON filename under ignored evidence/raw/.")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("preview-order", "place-order", "demo"):
        sub = commands.add_parser(name)
        add_order_args(sub)
        if name == "demo":
            sub.add_argument("--polls", type=int, choices=range(1, 13), default=6)
    for name in ("get-order", "inspect-order", "inspect-outbox", "verify-event"):
        sub = commands.add_parser(name)
        add_identity_args(sub)
        if name == "verify-event":
            sub.add_argument("--polls", type=int, choices=range(1, 13), default=6)
    sub = commands.add_parser("inspect-inventory")
    sub.add_argument("--product-id", required=True)
    add_identity_args(sub, required=False)
    return cli


def accepted_result(result: dict[str, Any], order: OrderRequest) -> bool:
    return result["httpStatus"] in (200, 201) and fields_match(
        result["body"], {"orderId": order.order_id, **order.fields(),
                         "status": "PENDING_PAYMENT", "reservationId": order.reservation_id})


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    path = None
    mode = "LIVE" if args.command != "preview-order" else "PREVIEW"
    order = None
    order_id = None
    try:
        if args.command != "preview-order" and not args.live:
            cli.error("Live commands require --live; do not execute them until Task 5.")
        if args.command == "preview-order" and args.live:
            cli.error("preview-order is offline; omit --live.")
        path = evidence_path(args.evidence) if args.evidence else None
        if args.command in ("preview-order", "place-order", "demo"):
            order = OrderRequest(args.idempotency_key, args.customer_id, args.product_id, args.quantity)
        else:
            order_id = identity_from_args(args)
            if args.command == "inspect-inventory" and not valid_id(args.product_id):
                raise ClientFailure("Invalid product identifier.")
        if args.command == "preview-order":
            result = {"method": "POST", "path": "/orders", "idempotencyKey": order.key,
                      "body": order.fields(), "expectedOrderId": order.order_id,
                      "expectedEventId": order.event_id}
            return 0 if emit(args.command, mode, result, path) else 1
        if not ACCOUNT.fullmatch(args.expected_account_id or ""):
            cli.error("Supply --expected-account-id or TF_VAR_expected_account_id for live commands.")
        deployment = load_outputs(args.expected_account_id, args.outputs_file)
        client = PrototypeClient.connect(deployment, args.profile)
        if args.command == "place-order":
            result = client.place_order(order)
            success = accepted_result(result, order)
        elif args.command == "get-order":
            result = client.get_order(order_id)
            success = (result["httpStatus"] == 200 and result["body"].get("orderId") == order_id
                       and result["body"].get("status") in STATES)
        elif args.command == "inspect-order":
            result = {"order": client.inspect_order(order_id)}
            success = result["order"] is not None
        elif args.command == "inspect-inventory":
            result = client.inspect_inventory(args.product_id, order_id)
            success = result["stock"] is not None and (order_id is None or result["reservation"] is not None)
        elif args.command == "inspect-outbox":
            result = {"outbox": client.inspect_outbox(order_id)}
            success = result["outbox"] is not None
        elif args.command == "verify-event":
            result = client.verify_event(order_id, args.polls)
            success = result["verified"]
        else:
            result = client.demo(order, args.polls)
            success = result["passed"]
        saved = emit(args.command, mode, result, path)
        return 0 if success and saved else 1
    except (ClientFailure, BotoCoreError, ClientError, RuntimeError, ValueError, OSError) as exc:
        # Raw credential-provider, SDK, transport and stored-record exceptions
        # can contain private identifiers, tokens or request metadata.
        message = str(exc) if isinstance(exc, (ClientFailure, InvalidRequest)) else "Operation failed; check local configuration and AWS permissions."
        error = {"error": type(exc).__name__, "message": message}
        if order is not None:
            error.update(expectedOrderId=order.order_id, idempotencyKey=order.key,
                         retryGuidance="For an uncertain order submission, reconcile the same key and payload.")
        emit(args.command, mode, error, path)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
