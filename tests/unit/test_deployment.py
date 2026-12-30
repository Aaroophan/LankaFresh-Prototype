"""Offline deployment safety and verification checks; no actual Terraform or AWS."""
import copy
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import boto3
from botocore.exceptions import ClientError
from botocore.stub import Stubber

ROOT = Path(__file__).resolve().parents[2]
# Scripts are deliberately not Lambda packages.
sys.path.insert(0, str(ROOT / "scripts"))
import deployment as dep
import deployment_checks as dc
sys.path.pop(0)

ACCOUNT = "123456789012"  # synthetic test value only
ADDR = 'aws_dynamodb_table.context["orders"]'


def plan(kind="create", before=None):
    addresses = dc.resource_addresses() if kind == "create" else set(before or ())
    return {"applyable": True, "complete": True, "errored": False, "resource_drift": [],
            "variables": {k: {"value": v} for k, v in {
                "expected_account_id": ACCOUNT, "aws_region": dc.REGION, "aws_profile": dc.PROFILE,
                "project_prefix": dc.PREFIX, "log_retention_days": 7, "recovery_interval_minutes": 5}.items()},
            "resource_changes": [{"address": a, "mode": "managed",
                                  "provider_name": "registry.terraform.io/hashicorp/aws",
                                  "change": {"actions": ["create" if kind == "create" else "delete"]}}
                                 for a in sorted(addresses)]}


def test_exact_42_create_inventory():
    assert len(dc.resource_addresses()) == 42
    assert set(dep.validate_plan(plan(), "create", {}, ACCOUNT)) == dc.resource_addresses()


@pytest.mark.parametrize("corruption", ["extra", "missing", "duplicate", "wrong-action", "replace",
                                         "import", "wrong-account", "wrong-region", "wrong-prefix",
                                         "drift", "incomplete", "errored", "wrong-provider", "data"])
def test_unexpected_create_plan_is_rejected(corruption):
    p = plan()
    row = p["resource_changes"][0]
    if corruption == "extra":
        row["address"] = "aws_instance.unapproved"
    elif corruption == "missing":
        p["resource_changes"].pop()
    elif corruption == "duplicate":
        p["resource_changes"].append(copy.deepcopy(row))
    elif corruption == "wrong-action":
        row["change"]["actions"] = ["update"]
    elif corruption == "replace":
        row["change"]["actions"] = ["delete", "create"]
    elif corruption == "import":
        row["change"]["importing"] = {"id": "unapproved"}
    elif corruption == "wrong-account":
        p["variables"]["expected_account_id"]["value"] = "999999999999"
    elif corruption == "wrong-region":
        p["variables"]["aws_region"]["value"] = "us-east-1"
    elif corruption == "wrong-prefix":
        p["variables"]["project_prefix"]["value"] = "another-project"
    elif corruption == "drift":
        p["resource_drift"] = [row]
    elif corruption == "incomplete":
        p["complete"] = False
    elif corruption == "errored":
        p["errored"] = True
    elif corruption == "wrong-provider":
        row["provider_name"] = "registry.terraform.io/example/aws"
    else:
        row["mode"] = "data"
    with pytest.raises(dc.DeploymentError):
        dep.validate_plan(p, "create", {}, ACCOUNT)


def test_creation_requires_empty_state_and_destroy_only_deletes_exact_state():
    with pytest.raises(dc.DeploymentError):
        dep.validate_plan(plan(), "create", {ADDR: {}}, ACCOUNT)
    assert dep.validate_plan(plan("destroy", {ADDR}), "destroy", {ADDR: {}}, ACCOUNT) == [ADDR]
    with pytest.raises(dc.DeploymentError):
        dep.validate_plan(plan("destroy", {ADDR}), "destroy", {ADDR: {}, "aws_iam_role.scheduler": {}}, ACCOUNT)
    with pytest.raises(dc.DeploymentError):
        dep.validate_plan(plan("destroy", set()), "destroy", {}, ACCOUNT)


@pytest.mark.parametrize("confirm,credits", [(False, "100"), (True, "4.99"),
                                             (True, "NaN"), (True, "Infinity"), (True, "not-a-number"),
                                             (True, None)])
def test_manual_credit_gate_rejects_unsafe_inputs(confirm, credits):
    with pytest.raises(dc.DeploymentError):
        dep.credit_gate(confirm, credits)


def test_manual_credit_threshold():
    dep.credit_gate(True, "5.00")


def test_state_guard_rejects_foreign_addresses_and_account():
    row = {"address": ADDR, "mode": "managed",
           "provider_name": "registry.terraform.io/hashicorp/aws",
           "values": {"name": dc.TABLES["orders"][0],
                      "arn": f"arn:aws:dynamodb:{dc.REGION}:{ACCOUNT}:table/{dc.TABLES['orders'][0]}"}}
    state = {"values": {"root_module": {"resources": [row]}}}
    resources = dep.state_resources(state)
    dep.validate_state_identity(resources, ACCOUNT)
    with pytest.raises(dc.DeploymentError):
        dep.validate_state_identity(resources, "999999999999")
    row["address"] = "aws_instance.unapproved"
    with pytest.raises(dc.DeploymentError):
        dep.state_resources(state)
    with pytest.raises(dc.DeploymentError):
        dep.state_resources({"values": {"root_module": {"child_modules": [{}]}}})


def test_wrong_named_role_and_queue_policy_block_cleanup():
    with pytest.raises(dc.DeploymentError):
        dep.validate_state_identity({"aws_iam_role.scheduler": {"name": dc.PREFIX + "-other"}}, ACCOUNT)
    with pytest.raises(dc.DeploymentError):
        dep.validate_state_identity({'aws_sqs_queue_policy.eventbridge["verification"]':
                                     {"queue_url": "https://other"}}, ACCOUNT)


@pytest.mark.parametrize("args", [
    ["plan"], ["preflight", "--live", "--run-id", "test"],
    ["apply", "--live", "--run-id", "test", "--confirm-free-plan", "--credits-usd", "100"],
    ["destroy-apply", "--live", "--run-id", "test"], ["plan", "--live", "--run-id", "../bad"],
    ["local-check", "--live"],
])
def test_incomplete_live_invocation_stops_before_aws(args, monkeypatch):
    monkeypatch.setenv("TF_VAR_expected_account_id", ACCOUNT)
    op = Mock()
    assert dep.main(args, op) == 1
    op.session.assert_not_called()
    op.tf.assert_not_called()


def test_cleanup_does_not_require_remaining_credits(monkeypatch):
    monkeypatch.setenv("TF_VAR_expected_account_id", ACCOUNT)
    op = Mock()
    assert dep.main(["verify-cleanup", "--live", "--run-id", "cleanup"], op) == 0
    op.cleanup.assert_called_once()
    op.session.assert_called_once_with(ACCOUNT)


@pytest.fixture
def operator(tmp_path, monkeypatch):
    op = dep.Operator(tmp_path)
    op.infra.mkdir()
    (op.infra / "main.tf").write_text("test-only fixture")
    (op.infra / ".terraform.lock.hcl").write_text("fixture")
    (op.root / "build/lambdas").mkdir(parents=True)
    for name in ("manifest.json", *(k + ".zip" for k in dc.FUNCTIONS)):
        (op.root / "build/lambdas" / name).write_text(name)
    monkeypatch.setattr(op, "workspace", Mock())
    monkeypatch.setattr(op, "package_check", Mock())
    return op


@pytest.mark.parametrize("name", ["TF_VAR_expected_account_id", "TF_VAR_EXPECTED_ACCOUNT_ID"])
def test_expected_account_environment_is_canonical(operator, monkeypatch, name):
    # Exercise both normal POSIX spelling and Windows os.environ spelling,
    # even when running the regression suite on Linux.
    monkeypatch.delenv("TF_VAR_expected_account_id", raising=False)
    monkeypatch.delenv("TF_VAR_EXPECTED_ACCOUNT_ID", raising=False)
    monkeypatch.setenv(name, ACCOUNT)
    env = operator.safe_environment(ACCOUNT)
    assert {k: v for k, v in env.items()
            if k.upper() == "TF_VAR_EXPECTED_ACCOUNT_ID"} == {
                "TF_VAR_expected_account_id": ACCOUNT}


def test_account_variable_does_not_allow_other_overrides(operator, monkeypatch):
    monkeypatch.setenv("TF_VAR_EXPECTED_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("TF_VAR_PROJECT_PREFIX", "other")
    with pytest.raises(dc.DeploymentError, match="Remove Terraform CLI/variable/workspace"):
        operator.safe_environment(ACCOUNT)


@pytest.mark.parametrize("name,value", [("TF_CLI_ARGS_plan", "-target=other"),
                                        ("TF_VAR_project_prefix", "other"),
                                        ("TF_WORKSPACE", "other"),
                                        ("TF_DATA_DIR", "other"),
                                        ("AWS_ENDPOINT_URL", "http://other")])
def test_unsafe_environment_overrides_rejected(operator, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(dc.DeploymentError):
        operator.safe_environment(ACCOUNT)


def test_tfvars_and_evidence_path_safety(operator):
    (operator.infra / "terraform.tfvars").write_text("not approved")
    with pytest.raises(dc.DeploymentError):
        operator.safe_environment(ACCOUNT)
    with pytest.raises(dc.DeploymentError):
        operator.folder("../escape", "create")


def simulate_plan(operator, monkeypatch, before=None, kind="create"):
    before = before or {}
    data = plan(kind, before)
    monkeypatch.setattr(operator, "resources", Mock(return_value=before))
    calls = []
    def tf(*args, **kwargs):
        calls.append(args)
        if args[0] == "plan":
            path = Path(next(a.removeprefix("-out=") for a in args if str(a).startswith("-out=")))
            path.write_bytes(b"synthetic saved plan")
        if args[:2] == ("show", "-json"):
            return json.dumps(data)
        return ""
    monkeypatch.setattr(operator, "tf", tf)
    inventory = Mock()
    inventory.discover.return_value = {"expected": None}
    operator.plan(kind, "run", ACCOUNT, {}, inventory)
    metadata = json.loads((operator.folder("run", kind) / "private-plan.json").read_text())
    return inventory, calls, metadata["planSha256"]


def test_apply_uses_only_reviewed_saved_plan(operator, monkeypatch):
    inventory, calls, approval = simulate_plan(operator, monkeypatch)
    assert len(approval) == 64
    with pytest.raises(dc.DeploymentError):
        operator.apply("create", "run", ACCOUNT, {}, "0" * 64, inventory)
    assert not any(c[0] == "apply" for c in calls)
    operator.apply("create", "run", ACCOUNT, {}, approval, inventory)
    call = next(c for c in calls if c[0] == "apply")
    assert str(call[-1]).endswith("reviewed.tfplan")
    assert "-auto-approve" not in call
    with pytest.raises(FileExistsError):
        operator.apply("create", "run", ACCOUNT, {}, approval, inventory)


@pytest.mark.parametrize("change", ["plan", "source", "state", "collision"])
def test_apply_refuses_changes_since_review(operator, monkeypatch, change):
    inventory, calls, approval = simulate_plan(operator, monkeypatch)
    if change == "plan":
        (operator.folder("run", "create") / "reviewed.tfplan").write_bytes(b"changed")
    elif change == "source":
        (operator.infra / "main.tf").write_text("changed")
    elif change == "state":
        operator.state.write_text("changed")
    else:
        inventory.discover.return_value = {"expected": {}}
    with pytest.raises(dc.DeploymentError):
        operator.apply("create", "run", ACCOUNT, {}, approval, inventory)
    assert not any(c[0] == "apply" for c in calls)


def test_destroy_plan_only_deletes_approved_existing_state(operator, monkeypatch):
    before = {ADDR: {"name": dc.TABLES["orders"][0],
                     "arn": f"arn:aws:dynamodb:{dc.REGION}:{ACCOUNT}:table/{dc.TABLES['orders'][0]}"}}
    inventory, calls, approval = simulate_plan(operator, monkeypatch, before, "destroy")
    assert "-destroy" in next(c for c in calls if c[0] == "plan")
    operator.apply("destroy", "run", ACCOUNT, {}, approval, inventory)
    assert any(c[0] == "apply" for c in calls)


def test_cleanup_verification_polls_for_absence(operator, monkeypatch):
    monkeypatch.setattr(operator, "resources", Mock(return_value={}))
    path = operator.folder("clean", "destroy")
    dep.write_new(path / "private-plan.json", {"kind": "destroy", "account": ACCOUNT,
        "region": dc.REGION, "profile": dc.PROFILE, "addresses": [ADDR],
        "ids": {"api_id": "test", "mapping_id": "mapping"}})
    inv = Mock()
    inv.discover.side_effect = [{"queue/verification": {}}, {"queue/verification": None}]
    monkeypatch.setattr(dep.time, "sleep", Mock())
    operator.cleanup("clean", ACCOUNT, {}, inv)
    report = json.loads((path / "cleanup-verified.json").read_text())
    assert report["status"] == "ABSENCE_VERIFIED"
    assert report["remainingNamedResources"] == []
    inv.discover.assert_called_with(api_id="test", mapping_id="mapping")


def test_cleanup_cannot_infer_absence_from_denial(operator, monkeypatch):
    monkeypatch.setattr(operator, "resources", Mock(return_value={}))
    path = operator.folder("clean", "destroy")
    dep.write_new(path / "private-plan.json", {"kind": "destroy", "account": ACCOUNT,
        "region": dc.REGION, "profile": dc.PROFILE, "addresses": [ADDR],
        "ids": {"api_id": None, "mapping_id": None}})
    inv = Mock()
    inv.discover.side_effect = ClientError({"Error": {"Code": "AccessDeniedException"}}, "Describe")
    with pytest.raises(ClientError):
        operator.cleanup("clean", ACCOUNT, {}, inv)
    assert not (path / "cleanup-verified.json").exists()


def test_actual_sdk_not_found_vs_access_denied():
    client = boto3.client("dynamodb", region_name=dc.REGION,
                          aws_access_key_id="test", aws_secret_access_key="test")
    with Stubber(client) as stub:
        for code in ("ResourceNotFoundException", "AccessDeniedException"):
            stub.add_client_error("describe_table", service_error_code=code,
                                  expected_params={"TableName": dc.TABLES["orders"][0]})
        assert dc.optional(client.describe_table, ("ResourceNotFoundException",),
                           TableName=dc.TABLES["orders"][0]) is None
        with pytest.raises(ClientError):
            dc.optional(client.describe_table, ("ResourceNotFoundException",),
                        TableName=dc.TABLES["orders"][0])
        stub.assert_no_pending_responses()


def test_verify_requires_all_named_resources(monkeypatch):
    inventory = dc.AwsInventory(Mock(), ACCOUNT, dep.CONFIG)
    monkeypatch.setattr(inventory, "discover", Mock(return_value={"api": None}))
    with pytest.raises(dc.DeploymentError):
        inventory.verify({"api_id": "test", "mapping_id": "test"}, {}, {})


def test_write_evidence_is_create_only(tmp_path):
    path = tmp_path / "report.json"
    dep.write_new(path, {"status": "original"})
    with pytest.raises(FileExistsError):
        dep.write_new(path, {"status": "new"})
    assert json.loads(path.read_text()) == {"status": "original"}


def test_exact_name_discovery_uses_real_sdk_models():
    from contextlib import ExitStack
    session = boto3.Session(aws_access_key_id="test", aws_secret_access_key="test",
                            region_name=dc.REGION)
    inv = dc.AwsInventory(session, ACCOUNT, dep.CONFIG)
    with ExitStack() as stack:
        stubs = {name: stack.enter_context(Stubber(client)) for name, client in inv.clients.items()}
        for name in dc.FUNCTIONS.values():
            stubs["lambda"].add_client_error("get_function_configuration",
                service_error_code="ResourceNotFoundException", expected_params={"FunctionName": name})
            stubs["logs"].add_response("describe_log_groups", {"logGroups": []},
                {"logGroupNamePrefix": "/aws/lambda/" + name})
        for name, _ in dc.TABLES.values():
            stubs["dynamodb"].add_client_error("describe_table",
                service_error_code="ResourceNotFoundException", expected_params={"TableName": name})
        for name in dc.QUEUES.values():
            stubs["sqs"].add_client_error("get_queue_url", service_error_code="QueueDoesNotExist",
                expected_params={"QueueName": name, "QueueOwnerAWSAccountId": ACCOUNT})
        stubs["events"].add_client_error("describe_event_bus", service_error_code="ResourceNotFoundException",
            expected_params={"Name": dc.BUS})
        stubs["scheduler"].add_client_error("get_schedule_group", service_error_code="ResourceNotFoundException",
            expected_params={"Name": dc.GROUP})
        for name, _ in dc.SCHEDULES.values():
            stubs["scheduler"].add_client_error("get_schedule", service_error_code="ResourceNotFoundException",
                expected_params={"Name": name, "GroupName": dc.GROUP})
        for name in dc.ROLES.values():
            stubs["iam"].add_client_error("get_role", service_error_code="NoSuchEntity",
                expected_params={"RoleName": name})
        stubs["apigateway"].add_response("get_rest_apis", {"items": []}, {})
        stubs["lambda"].add_client_error("get_event_source_mapping",
            service_error_code="ResourceNotFoundException", expected_params={"UUID": "12345678-1234-4234-8234-123456789abc"})
        items = inv.discover(mapping_id="12345678-1234-4234-8234-123456789abc", api_id="fixture-api")
        assert len(items) == 22 and all(value is None for value in items.values())
        for stub in stubs.values():
            stub.assert_no_pending_responses()


def test_full_configuration_verifier(monkeypatch):
    inv = dc.AwsInventory(Mock(), ACCOUNT, dep.CONFIG)
    inv.clients = {name: Mock() for name in inv.clients}
    c = inv.clients
    api_id = "fixtureapi"
    farn = {k: f"arn:aws:lambda:{dc.REGION}:{ACCOUNT}:function:{v}" for k, v in dc.FUNCTIONS.items()}
    role_arn = {k: f"arn:aws:iam::{ACCOUNT}:role/{v}" for k, v in dc.ROLES.items()}
    qarn = {k: f"arn:aws:sqs:{dc.REGION}:{ACCOUNT}:{v}" for k, v in dc.QUEUES.items()}
    stream = f"arn:aws:dynamodb:{dc.REGION}:{ACCOUNT}:table/{dc.TABLES['outbox'][0]}/stream/fixture"
    env = {
        "order_management": {"ORDERS_TABLE_NAME": dc.TABLES["orders"][0],
                             "OUTBOX_TABLE_NAME": dc.TABLES["outbox"][0],
                             "INVENTORY_FUNCTION_NAME": dc.FUNCTIONS["inventory"]},
        "inventory": {"INVENTORY_TABLE_NAME": dc.TABLES["inventory"][0]},
        "outbox_publisher": {"OUTBOX_TABLE_NAME": dc.TABLES["outbox"][0],
                             "EVENT_BUS_NAME": dc.BUS}}
    items = {}
    for key, timeout in zip(dc.FUNCTIONS, (120, 12, 90)):
        items["function/" + key] = {
            "FunctionArn": farn[key], "State": "Active", "LastUpdateStatus": "Successful",
            "Runtime": "python3.14", "Handler": f"{key}.handler.lambda_handler",
            "Architectures": ["x86_64"], "MemorySize": 128, "Timeout": timeout,
            "Role": role_arn[key], "Environment": {"Variables": env[key]}, "CodeSha256": "fixture"}
        items["log/" + key] = {"retentionInDays": 7}
    for key, (name, partition) in dc.TABLES.items():
        items["table/" + key] = {
            "TableArn": f"arn:aws:dynamodb:{dc.REGION}:{ACCOUNT}:table/{name}", "TableStatus": "ACTIVE",
            "KeySchema": [{"AttributeName": partition, "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": partition, "AttributeType": "S"}],
            "BillingModeSummary": {"BillingMode": "PAY_PER_REQUEST"},
            "StreamSpecification": {"StreamEnabled": key == "outbox", "StreamViewType": "KEYS_ONLY"},
            "LatestStreamArn": stream if key == "outbox" else None}
    items["stream-mapping"] = {
        "State": "Enabled", "EventSourceArn": stream, "FunctionArn": farn["outbox_publisher"],
        "BatchSize": 5, "MaximumRetryAttempts": 3, "MaximumRecordAgeInSeconds": 3600,
        "FunctionResponseTypes": ["ReportBatchItemFailures"],
        "FilterCriteria": {"Filters": [{"Pattern": '{"eventName":["INSERT"]}'}]}}
    queue_url = {k: f"https://sqs.{dc.REGION}.amazonaws.com/{ACCOUNT}/{v}" for k, v in dc.QUEUES.items()}
    for key, url in queue_url.items():
        items["queue/" + key] = {"QueueUrl": url}
    def queue_attributes(QueueUrl, AttributeNames):
        key = next(k for k,v in queue_url.items() if v == QueueUrl)
        return {"Attributes": {"QueueArn": qarn[key], "MessageRetentionPeriod": "604800",
            "VisibilityTimeout": "30", "ReceiveMessageWaitTimeSeconds": "10", "SqsManagedSseEnabled": "true",
            "Policy": json.dumps({"Statement": [{"Effect": "Allow", "Principal": {"Service": "events.amazonaws.com"},
                "Action": "sqs:SendMessage", "Resource": qarn[key],
                "Condition": {"ArnEquals": {"aws:SourceArn": f"arn:aws:events:{dc.REGION}:{ACCOUNT}:rule/{dc.BUS}/{dc.RULE}"}}}]})}}
    c["sqs"].get_queue_attributes.side_effect = queue_attributes
    items["bus"] = {"Arn": f"arn:aws:events:{dc.REGION}:{ACCOUNT}:event-bus/{dc.BUS}"}
    items["rule"] = {"State": "ENABLED", "EventPattern": json.dumps(
        {"source": ["lankafresh.order"], "detail-type": ["OrderPlaced"], "account": [ACCOUNT]})}
    items["schedule-group"] = {"State": "ACTIVE"}
    for key, (_, action) in dc.SCHEDULES.items():
        items["schedule/" + key] = {"State": "ENABLED", "ScheduleExpression": "rate(5 minutes)",
            "FlexibleTimeWindow": {"Mode": "OFF"}, "Target": {"Arn": farn[key], "RoleArn": role_arn["scheduler"],
                "Input": json.dumps({"action": action})}}
    resources = {}
    policy = {"Version": "2012-10-17", "Statement": []}
    for key in dc.ROLES:
        items["role/" + key] = {"Role": {"Arn": role_arn[key], "AssumeRolePolicyDocument": policy}}
        ra = "aws_iam_role.scheduler" if key == "scheduler" else f'aws_iam_role.lambda["{key}"]'
        pa = "aws_iam_role_policy.scheduler" if key == "scheduler" else f'aws_iam_role_policy.lambda["{key}"]'
        resources[ra] = {"assume_role_policy": json.dumps(policy)}
        resources[pa] = {"policy": json.dumps(policy)}
    c["iam"].get_role_policy.return_value = {"PolicyDocument": policy}
    c["lambda"].get_function_event_invoke_config.return_value = {
        "MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 300}
    items["api"] = [{"id": api_id, "name": dc.API, "endpointConfiguration": {"types": ["REGIONAL"]}}]
    routes = [{"id": "root", "path": "/"},
              {"id": "orders", "path": "/orders", "resourceMethods": {"POST": {}}},
              {"id": "order", "path": "/orders/{orderId}", "resourceMethods": {"GET": {}}}]
    c["apigateway"].get_method.return_value = {"authorizationType": "AWS_IAM",
        "methodIntegration": {"type": "AWS_PROXY", "httpMethod": "POST", "timeoutInMillis": 29000,
                              "uri": "prefix/" + farn["order_management"] + "/invocations"}}
    c["apigateway"].get_stage.return_value = {"methodSettings": {"*/*": {
        "throttlingRateLimit": 5.0, "throttlingBurstLimit": 10}}}
    c["lambda"].get_policy.return_value = {"Policy": json.dumps({"Statement": [
        {"Sid": "AllowApi-" + key, "Principal": {"Service": "apigateway.amazonaws.com"},
         "Effect": "Allow", "Action": "lambda:InvokeFunction", "Resource": farn["order_management"],
         "Condition": {"StringEquals": {"AWS:SourceAccount": ACCOUNT},
                       "ArnLike": {"AWS:SourceArn": f"arn:aws:execute-api:{dc.REGION}:{ACCOUNT}:{api_id}/demo/{verb}/{path}"}}}
        for key, verb, path in (("place_order", "POST", "orders"), ("get_order", "GET", "orders/*"))]})}
    def paginate(client, operation, key, **kwargs):
        if operation == "list_targets_by_rule":
            return [{"Id": "verification-queue", "Arn": qarn["verification"],
                     "DeadLetterConfig": {"Arn": qarn["delivery_dlq"]},
                     "RetryPolicy": {"MaximumRetryAttempts": 3, "MaximumEventAgeInSeconds": 3600}}]
        if operation == "list_role_policies":
            return ["invoke-recovery-functions" if kwargs["RoleName"] == dc.ROLES["scheduler"] else "context-access"]
        if operation == "list_attached_role_policies":
            return []
        if operation == "get_resources":
            return routes
        raise AssertionError(operation)
    monkeypatch.setattr(dc, "paged", paginate)
    monkeypatch.setattr(inv, "discover", Mock(return_value=items))
    ids = {"api_id": api_id, "mapping_id": "mapping"}
    hashes = {k: "fixture" for k in dc.FUNCTIONS}
    assert inv.verify(ids, hashes, resources) == sorted(items)
    items["function/inventory"]["CodeSha256"] = "different"
    with pytest.raises(dc.DeploymentError, match="package mismatch"):
        inv.verify(ids, hashes, resources)


def test_accountless_api_gateway_control_arn_is_scoped_to_same_api():
    resources = {"aws_api_gateway_rest_api.orders": {"id": "fixture", "name": dc.API,
        "arn": f"arn:aws:apigateway:{dc.REGION}::/restapis/fixture",
        "execution_arn": f"arn:aws:execute-api:{dc.REGION}:{ACCOUNT}:fixture"},
        "aws_api_gateway_stage.demo": {"rest_api_id": "fixture",
            "arn": f"arn:aws:apigateway:{dc.REGION}::/restapis/fixture/stages/demo"}}
    dep.validate_state_identity(resources, ACCOUNT)
    resources["aws_api_gateway_stage.demo"]["arn"] = f"arn:aws:apigateway:{dc.REGION}::/restapis/other/stages/demo"
    with pytest.raises(dc.DeploymentError):
        dep.validate_state_identity(resources, ACCOUNT)
