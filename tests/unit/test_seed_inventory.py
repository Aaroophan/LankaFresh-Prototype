"""Verify seed validation, safe default and create-only writes."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from inventory.repository import decode

PATH = Path(__file__).resolve().parents[2] / "scripts" / "seed_inventory.py"
SPEC = importlib.util.spec_from_file_location("seed_inventory", PATH)
seed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seed)


def test_seed_records_match_agreed_synthetic_data():
    records = seed.load_stock()
    assert [r["productId"] for r in records] == [f"PROD-00{i}" for i in range(1, 6)]
    assert [r["onHandQuantity"] for r in records] == [100, 50, 20, 5, 0]
    assert all(r["availableQuantity"] == r["onHandQuantity"] and r["reservedQuantity"] == 0 for r in records)


def test_dry_run_does_not_create_a_session(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["seed_inventory.py"])
    def no_session(*args, **kwargs):
        pytest.fail("Dry run must not construct an AWS session.")
    monkeypatch.setattr(seed.boto3, "Session", no_session)
    seed.main()
    assert json.loads(capsys.readouterr().out)["mode"] == "DRY_RUN"


def test_seed_is_create_only_and_never_resets_reserved_stock():
    class Client:
        def __init__(self):
            self.items = {}
        def put_item(self, *, TableName, Item, ConditionExpression):
            assert ConditionExpression == "attribute_not_exists(pk)"
            item = decode(Item)
            if item["pk"] in self.items:
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
            self.items[item["pk"]] = item
    client = Client()
    records = seed.load_stock()
    assert seed.seed(client, "test", records) == {"created": 5, "skipped": 0}
    client.items["STOCK#PROD-001"]["reservedQuantity"] = 2
    client.items["STOCK#PROD-001"]["availableQuantity"] = 98
    assert seed.seed(client, "test", records) == {"created": 0, "skipped": 5}
    assert client.items["STOCK#PROD-001"]["availableQuantity"] == 98


def test_duplicate_seed_rejected(tmp_path):
    path = tmp_path / "duplicate.json"
    rows = json.loads(seed.DATA.read_text())
    path.write_text(json.dumps([rows[0], rows[0]]))
    with pytest.raises(ValueError, match="duplicate"):
        seed.load_stock(path)


def test_apply_requires_expected_account_id(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["seed_inventory.py", "--apply"])
    def no_session(*args, **kwargs):
        pytest.fail("Invalid live parameters must not initialise AWS.")
    monkeypatch.setattr(seed.boto3, "Session", no_session)
    with pytest.raises(SystemExit) as exc:
        seed.main()
    assert exc.value.code == 2


def test_account_mismatch_prevents_inventory_writes(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["seed_inventory.py", "--apply", "--expected-account-id", "111111111111"])
    class Session:
        def __init__(self, **kwargs):
            assert kwargs["region_name"] == "ap-south-1"
        def client(self, name):
            assert name == "sts"
            return self
        def get_caller_identity(self):
            return {"Account": "222222222222"}
    monkeypatch.setattr(seed.boto3, "Session", Session)
    with pytest.raises(SystemExit, match="account mismatch"):
        seed.main()
