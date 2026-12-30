"""Smoke checks for importable Lambda entry points and offline setup."""

import importlib
import sys
from pathlib import Path


def test_lambda_entry_points_import_without_aws(monkeypatch):
    # Avoid depending on developer credentials or instance metadata.
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    for package in ("inventory", "order_management", "outbox_publisher"):
        module = importlib.import_module(f"{package}.handler")
        assert callable(module.lambda_handler)


def test_python_version_supported():
    assert (3, 12) <= sys.version_info[:2] < (3, 15)


def test_terraform_configuration_present():
    """IaC exists; tests never run an AWS plan or apply."""
    infrastructure = Path(__file__).resolve().parents[2] / "infrastructure"
    for name in ("lambda.tf", "dynamodb.tf", "apigateway.tf", "iam.tf",
                 "eventbridge.tf", "scheduler.tf", "sqs.tf", "cloudwatch.tf",
                 "packaging.tf", "outputs.tf"):
        assert (infrastructure / name).is_file()
