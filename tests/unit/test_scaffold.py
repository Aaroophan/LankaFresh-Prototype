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


def test_terraform_foundation_contains_no_resources():
    """Safety invariant for Task 4.1; replace this check in Task 4.5."""
    infrastructure = Path(__file__).resolve().parents[2] / "infrastructure"
    for file in infrastructure.glob("*.tf"):
        text = file.read_text(encoding="utf-8")
        assert not any(
            line.lstrip().startswith("resource ") for line in text.splitlines()
        ), f"Unexpected deployable resource in {file.name}"
