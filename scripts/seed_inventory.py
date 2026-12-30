"""Print synthetic stock by default; write only on explicit --apply in Task 5."""
import argparse
import json
import re
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError

from inventory.models import LOCATION_ID, MAX_QUANTITY, Stock, valid_id
from inventory.repository import encode
from lanka_fresh_common.time_utils import utc_timestamp

REGION = "ap-south-1"
DEFAULT_TABLE = "lanka-fresh-prototype-inventory"
DATA = Path(__file__).resolve().parents[1] / "data" / "inventory.json"


def load_stock(path: Path = DATA) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("Inventory seed must contain a nonempty list.")
    seen = set()
    records = []
    for row in raw:
        if not isinstance(row, dict):
            raise ValueError("Invalid synthetic stock entry.")
        product = row.get("productId")
        name = row.get("productName")
        count = row.get("onHandQuantity")
        if (not valid_id(product) or product in seen or not isinstance(name, str)
            or not name.strip() or row.get("locationId") != LOCATION_ID
            or type(count) is not int or not 0 <= count <= MAX_QUANTITY):
            raise ValueError("Invalid or duplicate synthetic stock entry.")
        seen.add(product)
        record = {
            "pk": f"STOCK#{product}", "productId": product, "productName": name,
            "locationId": LOCATION_ID, "onHandQuantity": count,
            "availableQuantity": count, "reservedQuantity": 0,
        }
        Stock.from_item(product, record)
        records.append(record)
    return records


def seed(client: Any, table: str, records: list[dict[str, Any]]) -> dict[str, int]:
    """Never reset existing stock or reservations. A partial seed can be rerun."""
    counts = {"created": 0, "skipped": 0}
    for record in records:
        try:
            client.put_item(
                TableName=table, Item=encode({**record, "updatedAt": utc_timestamp()}),
                ConditionExpression="attribute_not_exists(pk)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            counts["skipped"] += 1
        else:
            counts["created"] += 1
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", default=DEFAULT_TABLE)
    parser.add_argument("--profile", default="lanka-fresh-terraform")
    parser.add_argument("--expected-account-id", help="Required for live seeding; never commit this value.")
    parser.add_argument("--apply", action="store_true", help="Explicitly enable writes to the deployed prototype.")
    args = parser.parse_args()
    records = load_stock()
    if not args.apply:
        print(json.dumps({"mode": "DRY_RUN", "region": REGION, "table": args.table, "records": records}, indent=2))
        return
    if not re.fullmatch(r"[0-9]{12}", args.expected_account_id or ""):
        parser.error("--apply requires --expected-account-id with your 12-digit project account ID.")
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,30}[a-z0-9]-inventory", args.table):
        parser.error("Table name must match the Terraform prototype naming convention.")
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if session.client("sts").get_caller_identity()["Account"] != args.expected_account_id:
        raise SystemExit("AWS account mismatch; no inventory writes attempted.")
    result = seed(session.client("dynamodb"), args.table, records)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
