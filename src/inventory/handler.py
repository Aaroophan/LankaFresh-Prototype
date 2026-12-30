"""Internal synchronous Lambda interface for Order Management."""
import logging
from typing import Any

import boto3
from botocore.config import Config

from inventory.models import InvalidRequest, ReservationRequest
from inventory.repository import InventoryRepository
from lanka_fresh_common.config import required_env

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


def build_repository() -> InventoryRepository:
    # Construct the SDK client only when the Lambda is invoked, never at import.
    table_name = required_env("INVENTORY_TABLE_NAME")
    # Bound transport calls; the repository already performs up to four
    # application attempts. A Lambda deadline is still an uncertain result.
    config = Config(connect_timeout=1, read_timeout=2,
                    retries={"mode": "standard", "total_max_attempts": 1})
    return InventoryRepository(boto3.client("dynamodb", config=config), table_name)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    try:
        request = ReservationRequest.from_event(event)
    except InvalidRequest as exc:
        return {"status": "INVALID_REQUEST", "code": "INVALID_REQUEST", "message": str(exc)}

    try:
        result = build_repository().reserve(request)
    except Exception:
        # Configuration/schema/permission defects are Lambda function
        # errors. Order Management must reconcile rather than reject stock.
        LOG.exception("Inventory operation failed: orderId=%s", request.order_id)
        raise
    LOG.info("Inventory outcome: orderId=%s productId=%s status=%s",
             request.order_id, request.product_id, result["status"])
    return result
