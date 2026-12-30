"""Offline ZIP verification and targeted Terraform/application contract checks.

These are not Terraform provider-schema or AWS integration tests.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "infrastructure"
SPEC = importlib.util.spec_from_file_location("package_lambdas", ROOT / "scripts" / "package_lambdas.py")
packager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packager)


@pytest.fixture
def project(tmp_path):
    shutil.copytree(ROOT / "src", tmp_path / "src",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"))
    return tmp_path


def test_build_manifest_and_repeated_build(project):
    manifest = packager.build(project)
    folder = project / "build" / "lambdas"
    assert json.loads((folder / "manifest.json").read_text()) == manifest
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in folder.iterdir()}
    assert packager.build(project) == manifest
    assert packager.build(project, check=True) == manifest
    assert before == {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in folder.iterdir()}


@pytest.mark.parametrize("package", packager.PACKAGES)
def test_zip_contains_only_owned_packages_and_manifest_hashes(project, package):
    manifest = packager.build(project)
    entry = manifest["packages"][package]
    path = project / "build" / "lambdas" / f"{package}.zip"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert f"{package}/handler.py" in names
        assert set(name.split("/")[0] for name in names) == {package, packager.COMMON}
        assert set(names) == set(entry["sources"])
        for name in names:
            data = archive.read(name)
            assert data == (project / "src" / name).read_bytes()
            assert hashlib.sha256(data).hexdigest() == entry["sources"][name]
            compile(data, name, "exec")


@pytest.mark.parametrize("package", packager.PACKAGES)
def test_real_handler_import_from_isolated_zip(project, package):
    packager.build(project)
    path = project / "build" / "lambdas" / f"{package}.zip"
    import boto3
    sdk_path = str(Path(boto3.__file__).resolve().parent.parent)
    code = (
        "import importlib,json,sys; sys.path.extend(json.loads(sys.argv[3])); "
        "sys.path.insert(0,sys.argv[1]); "
        "m=importlib.import_module(sys.argv[2]+'.handler'); "
        "assert callable(m.lambda_handler); assert m.__file__.startswith(sys.argv[1])"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("AWS_")}
    env["AWS_EC2_METADATA_DISABLED"] = "true"
    subprocess.run([sys.executable, "-I", "-S", "-c", code, str(path), package,
                    json.dumps([sdk_path])],
                   cwd=project, env=env, check=True, capture_output=True, timeout=20)


def test_source_change_rebuilds_only_affected_archive(project):
    before = packager.build(project)
    handler = project / "src" / "inventory" / "handler.py"
    handler.write_bytes(handler.read_bytes() + b"\n# package freshness check\n")
    with pytest.raises(ValueError, match="inventory.zip"):
        packager.build(project, check=True)
    after = packager.build(project)
    assert before["packages"]["inventory"]["sha256"] != after["packages"]["inventory"]["sha256"]
    for package in ("order_management", "outbox_publisher"):
        assert before["packages"][package] == after["packages"][package]


def test_shared_change_rebuilds_all_archives(project):
    before = packager.build(project)
    helper = project / "src" / packager.COMMON / "config.py"
    helper.write_bytes(helper.read_bytes() + b"\n# shared freshness check\n")
    after = packager.build(project)
    assert all(before["packages"][package]["sha256"] != after["packages"][package]["sha256"]
               for package in packager.PACKAGES)


@pytest.mark.parametrize("artifact", ["inventory.zip", "manifest.json"])
def test_detects_corrupted_artifact(project, artifact):
    packager.build(project)
    (project / "build" / "lambdas" / artifact).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match=artifact.replace(".", r"\.")):
        packager.build(project, check=True)


def test_missing_package_fails_without_partial_artifacts(project):
    (project / "src" / "inventory" / "handler.py").unlink()
    with pytest.raises(ValueError, match="Incomplete Lambda package"):
        packager.build(project)
    assert not (project / "build").exists()


def test_check_does_not_write_missing_artifacts(project):
    with pytest.raises(ValueError, match="Missing or stale"):
        packager.build(project, check=True)
    assert not (project / "build").exists()


def test_excludes_cache_and_non_python_files(project):
    inventory = project / "src" / "inventory"
    (inventory / "__pycache__").mkdir(exist_ok=True)
    (inventory / "__pycache__" / "test.pyc").write_bytes(b"not source")
    (inventory / "secret.txt").write_text("must not be packaged")
    manifest = packager.build(project)
    assert not any("__pycache__" in name or "secret.txt" in name
                   for name in manifest["packages"]["inventory"]["sources"])


def text(name):
    return (INFRA / name).read_text(encoding="utf-8")


def test_declared_table_keys_match_application():
    tf = text("dynamodb.tf")
    for key in ("orderId", "pk", "eventId"):
        assert re.search(r'key\s*=\s*"' + key + '"', tf)
    assert '"PAY_PER_REQUEST"' in tf and '"KEYS_ONLY"' in tf
    assert "stream_enabled" in tf and 'each.key == "outbox"' in tf
    assert not re.search(r"(?m)^\s*ttl\s*\{", tf)


def test_lambda_runtime_and_environment_contract():
    tf = text("lambda.tf")
    assert '"python3.14"' in text("locals.tf")
    for package in packager.PACKAGES:
        source = (ROOT / "src" / package / "handler.py").read_text()
        required = set(re.findall(r'required_env\("([A-Z_]+)"\)', source))
        assert required
        for name in required:
            assert re.search(rf'(?m)^\s*{name}\s*=', tf)
    assert 'handler' in tf and '${each.key}.handler.lambda_handler' in tf
    assert re.search(r'order_management\s*=\s*120\b', tf)
    assert re.search(r'inventory\s*=\s*12\b', tf)
    assert re.search(r'outbox_publisher\s*=\s*90\b', tf)
    assert "filebase64sha256" in tf and "precondition" in tf and "source_hashes" in tf


def test_api_gateway_only_two_signed_proxy_methods():
    tf = text("apigateway.tf")
    assert re.search(r'authorization\s*=\s*"AWS_IAM"', tf)
    assert re.search(r'type\s*=\s*"AWS_PROXY"', tf)
    assert re.search(r'path_part\s*=\s*"orders"', tf)
    assert re.search(r'path_part\s*=\s*"\{orderId\}"', tf)
    assert re.search(r'method\s*=\s*"POST"', tf)
    assert re.search(r'method\s*=\s*"GET"', tf)
    assert 'permission_path = "orders/*"' in tf
    assert "source_account" in tf and "execution_arn" in tf
    assert "throttling_rate_limit" in tf


def test_stream_contract_and_event_route():
    tf = text("eventbridge.tf")
    assert '"TRIM_HORIZON"' in tf and '"ReportBatchItemFailures"' in tf
    assert re.search(r'batch_size\s*=\s*5\b', tf)
    assert re.search(r'maximum_record_age_in_seconds\s*=\s*3600\b', tf)
    assert 'eventName = ["INSERT"]' in tf
    assert '["lankafresh.order"]' in tf and '["OrderPlaced"]' in tf
    assert 'aws_sqs_queue.events["verification"].arn' in tf
    assert 'aws_sqs_queue.events["delivery_dlq"].arn' in tf
    sqs = text("sqs.tf")
    assert "sqs:SendMessage" in sqs and "aws:SourceArn" in sqs
    assert re.search(r'sqs_managed_sse_enabled\s*=\s*true', sqs)


def test_recovery_contract_and_account_guard():
    tf = text("scheduler.tf")
    for action in ("recover_pending_orders", "recover_unpublished_events"):
        assert action in tf
    assert 'rate(${var.recovery_interval_minutes} minutes)' in tf
    assert "aws_iam_role.scheduler.arn" in tf
    assert "aws_scheduler_schedule_group.recovery.arn" in text("iam.tf")
    assert "allowed_account_ids = [var.expected_account_id]" in text("providers.tf")
    assert "nullable    = false" in text("variables.tf")


def test_iam_does_not_grant_administrator_or_cross_context_writes():
    tf = text("iam.tf")
    assert "AdministratorAccess" not in tf and '"dynamodb:*"' not in tf
    assert '"lambda:*"' not in tf and '"iam:*"' not in tf
    assert '"dynamodb:ConditionCheckItem"' in tf
    assert '"events:PutEvents"' in tf and '"events:DescribeEventBus"' in tf
    assert 'local.inventory_function_arn' in tf
    assert '"dynamodb:ListStreams"' in tf and '"aws:RequestedRegion"' in tf
    assert 'arn}:log-stream:*' in tf


def test_inventory_sdk_has_bounded_transport_config(monkeypatch):
    from inventory import handler

    captured = {}
    monkeypatch.setenv("INVENTORY_TABLE_NAME", "synthetic-inventory")

    def client(name, **kwargs):
        captured["name"] = name
        captured["config"] = kwargs["config"]
        return object()

    monkeypatch.setattr(handler.boto3, "client", client)
    repo = handler.build_repository()
    assert repo.table_name == "synthetic-inventory"
    assert captured["name"] == "dynamodb"
    assert captured["config"].connect_timeout == 1
    assert captured["config"].read_timeout == 2
    assert captured["config"].retries["total_max_attempts"] == 1
