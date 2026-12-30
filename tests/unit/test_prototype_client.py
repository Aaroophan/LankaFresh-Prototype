"""Offline client, signing, AWS request-shape and demonstration tests."""

import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import boto3
import pytest
from boto3.dynamodb.types import TypeSerializer
from botocore.credentials import Credentials
from botocore.stub import Stubber

from order_management.models import Order, OrderRequest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("prototype_client", ROOT / "scripts" / "prototype_client.py")
cli = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = cli
SPEC.loader.exec_module(cli)

ACCOUNT = "123456789012"  # synthetic test account
PREFIX = "lanka-fresh-prototype"
NOW = "2026-12-30T00:00:00.000Z"
REQUEST = OrderRequest("demo-order-001", "CUST-001", "PROD-001", 2)
OID = REQUEST.order_id
ORDER = Order.intent(REQUEST, NOW).accepted(NOW)
EVENT = ORDER.outbox_item()
PUBLISHED = {**EVENT, "status": "PUBLISHED", "attemptCount": 1,
             "eventBridgeEventId": "outer-ack", "publishedAt": NOW}
DETAIL = cli.OutboxEvent.from_item(EVENT).detail
PUBLIC = ORDER.public()
STOCK = {"pk": "STOCK#PROD-001", "productId": "PROD-001", "productName": "Rice",
         "locationId": "STORE-001", "onHandQuantity": 100, "availableQuantity": 100,
         "reservedQuantity": 0}
RESERVATION = {"pk": "RESERVATION#" + OID, "orderId": OID, "productId": "PROD-001",
               "quantity": 2, "reservationId": REQUEST.reservation_id, "status": "RESERVED"}
STOCK_AFTER = {**STOCK, "availableQuantity": 98, "reservedQuantity": 2}
ORDER_ARGS = ["--product-id", "PROD-001", "--quantity", "2", "--idempotency-key", REQUEST.key]


def outputs():
    return {k: {"value": v, "sensitive": False} for k, v in {
        "aws_region": "ap-south-1",
        "api_base_url": "https://abc123.execute-api.ap-south-1.amazonaws.com/demo",
        "dynamodb_table_names": {"orders": PREFIX + "-orders", "inventory": PREFIX + "-inventory",
                                 "outbox": PREFIX + "-order-outbox"},
        "verification_queue_url": f"https://sqs.ap-south-1.amazonaws.com/{ACCOUNT}/{PREFIX}-event-verification",
    }.items()}


@pytest.fixture
def deployment():
    return cli.Deployment.from_outputs(outputs(), ACCOUNT)


def test_outputs_match_real_contract(deployment):
    assert deployment.orders == PREFIX + "-orders"
    assert deployment.outbox == PREFIX + "-order-outbox"
    assert deployment.region == "ap-south-1"
    assert deployment.account_id == ACCOUNT


@pytest.mark.parametrize("url", [
    "http://abc123.execute-api.ap-south-1.amazonaws.com/demo",
    "https://abc123.execute-api.us-east-1.amazonaws.com/demo",
    "https://abc123.execute-api.ap-south-1.amazonaws.com.evil.test/demo",
    "https://user@abc123.execute-api.ap-south-1.amazonaws.com/demo",
    "https://abc123.execute-api.ap-south-1.amazonaws.com/demo?redirect=x",
    "https://abc123.execute-api.ap-south-1.amazonaws.com/prod",
])
def test_disallow_untrusted_api_urls(url):
    data = outputs()
    data["api_base_url"]["value"] = url
    with pytest.raises(cli.ClientFailure):
        cli.Deployment.from_outputs(data, ACCOUNT)


@pytest.mark.parametrize("key,value", [
    ("aws_region", "us-east-1"),
    ("dynamodb_table_names", {"orders": PREFIX + "-orders", "inventory": "other-inventory", "outbox": PREFIX + "-order-outbox"}),
    ("verification_queue_url", f"https://sqs.ap-south-1.amazonaws.com/000000000000/{PREFIX}-event-verification"),
    ("verification_queue_url", f"https://sqs.ap-south-1.amazonaws.com/{ACCOUNT}/{PREFIX}-event-delivery-dlq"),
])
def test_reject_wrong_deployment_resources(key, value):
    data = outputs()
    data[key]["value"] = value
    with pytest.raises(cli.ClientFailure):
        cli.Deployment.from_outputs(data, ACCOUNT)


def test_load_outputs_file(tmp_path):
    path = tmp_path / "outputs.json"
    path.write_text(json.dumps(outputs()), encoding="utf-8-sig")
    assert cli.load_outputs(ACCOUNT, path).inventory == PREFIX + "-inventory"


def test_load_outputs_only_runs_read_command(tmp_path, monkeypatch):
    mock = Mock(return_value=SimpleNamespace(stdout=json.dumps(outputs())))
    monkeypatch.setattr(cli.subprocess, "run", mock)
    cli.load_outputs(ACCOUNT, root=tmp_path)
    args = mock.call_args.args[0]
    assert args == ["terraform", f"-chdir={tmp_path / 'infrastructure'}", "output", "-json"]
    assert mock.call_args.kwargs["check"]


def test_missing_outputs_reports_safe_error(monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", Mock(side_effect=subprocess.CalledProcessError(1, ["terraform"], stderr="secret-token")))
    with pytest.raises(cli.ClientFailure, match="Deploy in Task 5") as exc:
        cli.load_outputs(ACCOUNT)
    assert "secret-token" not in str(exc.value)


def test_account_mismatch_before_any_prototype_client(deployment, monkeypatch):
    session = Mock()
    session.client.return_value.get_caller_identity.return_value = {"Account": "000000000000"}
    monkeypatch.setattr(cli.boto3, "Session", Mock(return_value=session))
    with pytest.raises(cli.ClientFailure, match="account mismatch"):
        cli.PrototypeClient.connect(deployment, cli.PROFILE)
    assert [call.args[0] for call in session.client.call_args_list] == ["sts"]


def test_account_verified_then_sdk_clients(deployment, monkeypatch):
    session = Mock()
    session.client.return_value.get_caller_identity.return_value = {"Account": ACCOUNT}
    factory = Mock(return_value=session)
    monkeypatch.setattr(cli.boto3, "Session", factory)
    cli.PrototypeClient.connect(deployment, cli.PROFILE)
    factory.assert_called_once_with(profile_name=cli.PROFILE, region_name=cli.REGION)
    assert [call.args[0] for call in session.client.call_args_list] == ["sts", "dynamodb", "sqs"]
    assert cli.SDK_CONFIG.ignore_configured_endpoint_urls


class HttpResponse(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode())
        self.status = status


def test_real_sigv4_signs_body_key_and_temporary_token(deployment):
    session = Mock()
    session.get_credentials.return_value = Credentials("AKIATESTONLY", "fake-secret", "fake-session-token")
    opener = Mock()
    opener.open.return_value = HttpResponse(201, {**PUBLIC, "message": "Order accepted"})
    api = cli.SignedApi(deployment, session, opener)
    result = api.request("POST", "/orders", order=REQUEST)
    request = opener.open.call_args.args[0]
    headers = {name.lower(): value for name, value in request.header_items()}
    assert request.full_url == deployment.base_url + "/orders"
    assert request.get_method() == "POST"
    assert request.data == cli.canonical_json(REQUEST.fields()).encode()
    assert headers["idempotency-key"] == REQUEST.key
    assert headers["x-amz-security-token"] == "fake-session-token"
    auth = headers["authorization"]
    assert "/ap-south-1/execute-api/aws4_request" in auth
    assert "idempotency-key" in auth.split("SignedHeaders=")[1].split(",")[0]
    assert "x-amz-security-token" in auth
    assert result == {"httpStatus": 201, "body": PUBLIC}
    assert "fake-session-token" not in json.dumps(result)


def test_get_is_signed_without_body(deployment):
    session = Mock()
    session.get_credentials.return_value = Credentials("key", "secret", "token")
    opener = Mock()
    opener.open.return_value = HttpResponse(200, PUBLIC)
    cli.SignedApi(deployment, session, opener).request("GET", "/orders/" + OID)
    request = opener.open.call_args.args[0]
    assert request.get_method() == "GET"
    assert request.data is None
    assert request.full_url.endswith("/orders/" + OID)


def test_api_error_does_not_leak_gateway_error_details(deployment):
    session = Mock()
    session.get_credentials.return_value = Credentials("key", "secret", "token")
    opener = Mock()
    opener.open.side_effect = urllib.error.HTTPError(
        deployment.base_url, 403, "Forbidden", {},
        io.BytesIO(b'{"message":"principal arn and signed request","token":"secret"}'))
    result = cli.SignedApi(deployment, session, opener).request("POST", "/orders", order=REQUEST)
    assert result == {"httpStatus": 403, "body": {}}


def test_business_error_retains_status_and_code(deployment):
    session = Mock()
    session.get_credentials.return_value = Credentials("key", "secret", "token")
    opener = Mock()
    opener.open.side_effect = urllib.error.HTTPError(
        deployment.base_url, 409, "Conflict", {},
        io.BytesIO(b'{"code":"INSUFFICIENT_STOCK","status":"REJECTED"}'))
    assert cli.SignedApi(deployment, session, opener).request("POST", "/orders", order=REQUEST) == {
        "httpStatus": 409, "body": {"code": "INSUFFICIENT_STOCK", "status": "REJECTED"}}


def test_no_redirect_and_no_automatic_post_retry(deployment):
    assert cli.NoRedirect().redirect_request(None, None, 302, None, None, "https://evil.test") is None
    session = Mock()
    session.get_credentials.return_value = Credentials("key", "secret", "token")
    opener = Mock()
    opener.open.side_effect = urllib.error.URLError("timeout")
    with pytest.raises(cli.ClientFailure, match="same order key"):
        cli.SignedApi(deployment, session, opener).request("POST", "/orders", order=REQUEST)
    assert opener.open.call_count == 1


def test_bad_success_body_never_reports_success(deployment):
    session = Mock()
    session.get_credentials.return_value = Credentials("key", "secret", "token")
    opener = Mock()
    opener.open.return_value = HttpResponse(201, ["unexpected"])
    with pytest.raises(cli.ClientFailure):
        cli.SignedApi(deployment, session, opener).request("POST", "/orders", order=REQUEST)


def test_json_numeric_normalization_and_type_strictness():
    assert cli.json_value({"qty": Decimal("100"), "nested": [Decimal("2")]}) == {"qty": 100, "nested": [2]}
    with pytest.raises(cli.ClientFailure):
        cli.json_value(Decimal("0.1"))
    assert not cli.fields_match({"quantity": True}, {"quantity": 1})


def sdk(service):
    return boto3.client(service, region_name="ap-south-1",
                        aws_access_key_id="test", aws_secret_access_key="test",
                        aws_session_token="test", config=cli.SDK_CONFIG)


def item(value):
    return {key: TypeSerializer().serialize(v) for key, v in value.items()}


def expect_read(stubber, table, key_name, key, value):
    stubber.add_response("get_item", {"Item": item(value)} if value is not None else {},
                         {"TableName": table, "Key": {key_name: {"S": key}}, "ConsistentRead": True})


def test_inventory_order_and_outbox_read_shapes(deployment):
    ddb = sdk("dynamodb")
    with Stubber(ddb) as stub:
        expect_read(stub, deployment.inventory, "pk", "STOCK#PROD-001", STOCK_AFTER)
        expect_read(stub, deployment.inventory, "pk", "RESERVATION#" + OID, RESERVATION)
        expect_read(stub, deployment.orders, "orderId", OID, ORDER.item())
        expect_read(stub, deployment.outbox, "eventId", REQUEST.event_id, PUBLISHED)
        client = cli.PrototypeClient(deployment, Mock(), ddb, Mock())
        assert client.inspect_inventory("PROD-001", OID) == {"stock": STOCK_AFTER, "reservation": RESERVATION}
        assert client.inspect_order(OID) == ORDER.item()
        assert client.inspect_outbox(OID) == PUBLISHED
        stub.assert_no_pending_responses()


def wire_message(detail=None, **changes):
    wire = {"version": "0", "id": "outer-previous-delivery",
            "source": "lankafresh.order", "detail-type": "OrderPlaced",
            "account": ACCOUNT, "region": "ap-south-1", "detail": DETAIL if detail is None else detail}
    wire.update(changes)
    return {"Body": json.dumps(wire), "MessageId": "sqs-id", "ReceiptHandle": "private-receipt"}


def test_sqs_verifies_domain_detail_not_latest_outer_id(deployment):
    ddb, sqs = sdk("dynamodb"), sdk("sqs")
    with Stubber(ddb) as ds, Stubber(sqs) as ss:
        expect_read(ds, deployment.outbox, "eventId", REQUEST.event_id, PUBLISHED)
        args = {"QueueUrl": deployment.queue_url, "MaxNumberOfMessages": 10,
                "WaitTimeSeconds": 10, "VisibilityTimeout": 30}
        ss.add_response("receive_message", {"Messages": [wire_message(source="other")]}, args)
        ss.add_response("receive_message", {"Messages": [wire_message()]}, args)
        result = cli.PrototypeClient(deployment, Mock(), ddb, sqs).verify_event(OID, 2)
        assert result["verified"] and result["polls"] == 2
        assert result["event"]["detail"] == DETAIL
        assert result["event"]["eventBridgeEventId"] != PUBLISHED["eventBridgeEventId"]
        assert "private-receipt" not in json.dumps(result)
        assert ACCOUNT not in json.dumps(result)
        ss.assert_no_pending_responses()
        ds.assert_no_pending_responses()


@pytest.mark.parametrize("changes", [
    {"account": "000000000000"}, {"region": "us-east-1"}, {"source": "other"},
    {"detail-type": "PaymentSucceeded"}, {"version": 0}, {"id": ""},
    {"detail": {**DETAIL, "eventId": "other"}},
    {"detail": {**DETAIL, "payload": {**DETAIL["payload"], "quantity": 3}}},
    {"detail": {**DETAIL, "version": True}},
])
def test_event_match_rejects_mismatches(deployment, changes):
    client = cli.PrototypeClient(deployment, Mock(), Mock(), Mock())
    assert client._matching_event(wire_message(**changes), cli.OutboxEvent.from_item(PUBLISHED)) is None


def test_missing_outbox_never_polls(deployment):
    ddb, sqs = Mock(), Mock()
    ddb.get_item.return_value = {}
    result = cli.PrototypeClient(deployment, Mock(), ddb, sqs).verify_event(OID)
    assert not result["verified"] and result["reason"] == "OUTBOX_NOT_FOUND"
    sqs.receive_message.assert_not_called()


def test_empty_queue_is_bounded_and_not_proof_of_absence(deployment):
    ddb, sqs = Mock(), Mock()
    ddb.get_item.return_value = {"Item": item(PUBLISHED)}
    sqs.receive_message.return_value = {}
    result = cli.PrototypeClient(deployment, Mock(), ddb, sqs).verify_event(OID, 2)
    assert not result["verified"] and result["reason"] == "NOT_OBSERVED_WITHIN_POLL_LIMIT"
    assert sqs.receive_message.call_count == 2
    sqs.delete_message.assert_not_called()


def demo_client(deployment):
    client = cli.PrototypeClient(deployment, Mock(), Mock(), Mock())
    client.get_order = Mock(side_effect=[{"httpStatus": 404, "body": {"code": "ORDER_NOT_FOUND"}},
                                         {"httpStatus": 200, "body": PUBLIC}])
    client.inspect_inventory = Mock(side_effect=[{"stock": STOCK, "reservation": None},
                                                  {"stock": STOCK_AFTER, "reservation": RESERVATION}])
    client.place_order = Mock(return_value={"httpStatus": 201, "body": PUBLIC})
    client.inspect_order = Mock(return_value=ORDER.item())
    client.verify_event = Mock(return_value={"verified": True, "event": {"detail": DETAIL}})
    client.inspect_outbox = Mock(return_value=PUBLISHED)
    return client


def test_demo_checks_all_three_required_operations(deployment):
    client = demo_client(deployment)
    result = client.demo(REQUEST, 1)
    assert result["passed"] and all(result["checks"].values())
    client.place_order.assert_called_once_with(REQUEST)


def test_demo_does_not_replay_existing_key(deployment):
    client = demo_client(deployment)
    client.get_order = Mock(return_value={"httpStatus": 200, "body": PUBLIC})
    assert not client.demo(REQUEST, 1)["passed"]
    client.place_order.assert_not_called()


def test_demo_pending_acceptance_stops_and_preserves_key(deployment):
    client = demo_client(deployment)
    client.place_order = Mock(return_value={"httpStatus": 202, "body": {"status": "PENDING_STOCK"}})
    result = client.demo(REQUEST, 1)
    assert not result["passed"] and result["idempotencyKey"] == REQUEST.key
    client.verify_event.assert_not_called()
    assert client.place_order.call_count == 1


@pytest.mark.parametrize("failure", ["stock", "outbox", "event", "stored_order"])
def test_demo_does_not_claim_success_from_partial_evidence(deployment, failure):
    client = demo_client(deployment)
    if failure == "stock":
        client.inspect_inventory = Mock(side_effect=[{"stock": STOCK, "reservation": None},
                                                      {"stock": STOCK, "reservation": RESERVATION}])
    elif failure == "outbox":
        client.inspect_outbox.return_value = EVENT
    elif failure == "event":
        client.verify_event.return_value = {"verified": False}
    else:
        client.inspect_order.return_value = None
    assert not client.demo(REQUEST, 1)["passed"]


def test_preview_order_is_offline(monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_outputs", Mock(side_effect=AssertionError("no state")))
    monkeypatch.setattr(cli.boto3, "Session", Mock(side_effect=AssertionError("no AWS")))
    assert cli.main(["preview-order", *ORDER_ARGS]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "PREVIEW"
    assert result["result"]["expectedOrderId"] == OID
    assert result["result"]["expectedEventId"] == REQUEST.event_id


def test_live_requires_opt_in(monkeypatch):
    monkeypatch.setattr(cli, "load_outputs", Mock(side_effect=AssertionError("no state")))
    with pytest.raises(SystemExit) as exc:
        cli.main(["place-order", *ORDER_ARGS])
    assert exc.value.code == 2


def test_live_requires_expected_account(monkeypatch):
    monkeypatch.delenv("TF_VAR_expected_account_id", raising=False)
    monkeypatch.setattr(cli, "load_outputs", Mock(side_effect=AssertionError("no state")))
    with pytest.raises(SystemExit) as exc:
        cli.main(["--live", "place-order", *ORDER_ARGS])
    assert exc.value.code == 2


def test_cli_incomplete_http_response_nonzero(deployment, monkeypatch, capsys):
    client = demo_client(deployment)
    client.place_order.return_value = {"httpStatus": 202, "body": {"status": "PENDING_STOCK"}}
    monkeypatch.setattr(cli, "load_outputs", Mock(return_value=deployment))
    monkeypatch.setattr(cli.PrototypeClient, "connect", Mock(return_value=client))
    assert cli.main(["--live", "--expected-account-id", ACCOUNT, "place-order", *ORDER_ARGS]) == 1
    assert json.loads(capsys.readouterr().out)["result"]["httpStatus"] == 202


@pytest.mark.parametrize("name", ["../private.json", "/tmp/file.json", "file.txt", "folder/a.json"])
def test_evidence_filename_restricted(tmp_path, name):
    with pytest.raises(cli.ClientFailure):
        cli.evidence_path(name, tmp_path)


def test_evidence_written_once_to_ignored_folder(tmp_path, capsys):
    path = cli.evidence_path("demo.json", tmp_path)
    assert cli.emit("demo", "LIVE", {"passed": True}, path)
    assert path.parent == tmp_path / "evidence" / "raw"
    assert json.loads(path.read_text()) == json.loads(capsys.readouterr().out)
    with pytest.raises(cli.ClientFailure):
        cli.evidence_path("demo.json", tmp_path)
    assert not cli.emit("demo", "LIVE", {"passed": False}, path)
    assert json.loads(path.read_text())["result"]["passed"]


def test_invalid_order_never_constructs_client(monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_outputs", Mock(side_effect=AssertionError("no state")))
    assert cli.main(["preview-order", "--product-id", "PROD-001", "--quantity", "0",
                     "--idempotency-key", "demo"]) == 1
    assert json.loads(capsys.readouterr().out)["result"]["error"] == "InvalidRequest"
