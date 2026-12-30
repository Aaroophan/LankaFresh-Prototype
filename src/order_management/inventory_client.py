"""Synchronous Inventory application interface; never access its database."""
import json
import logging
from typing import Any

from order_management.models import OrderRequest, REJECTION_CODES
from order_management.repository import SDK_ERRORS
from lanka_fresh_common.serialization import canonical_json

LOG = logging.getLogger(__name__)


class InventoryClient:
    def __init__(self, client: Any, function_name: str) -> None:
        self.client = client
        self.function_name = function_name

    def reserve(self, request: OrderRequest) -> tuple[str, str | None] | None:
        """Return only validated definitive decisions; all other outcomes are uncertain."""
        try:
            response = self.client.invoke(FunctionName=self.function_name, InvocationType="RequestResponse",
                                          Payload=canonical_json(request.inventory_event()).encode("utf-8"))
            stream = response["Payload"]
            try:
                if response.get("StatusCode") != 200 or response.get("FunctionError"):
                    LOG.warning("Inventory function outcome unknown: orderId=%s", request.order_id)
                    return None
                result = json.loads(stream.read())
            finally:
                stream.close()
        except (*SDK_ERRORS, KeyError, ValueError, TypeError, AttributeError, OSError):
            LOG.warning("Inventory invocation or response uncertain: orderId=%s", request.order_id, exc_info=True)
            return None
        if (not isinstance(result, dict)
            or result.get("orderId") != request.order_id
            or result.get("productId") != request.product_id
            or type(result.get("quantity")) is not int
            or result["quantity"] != request.quantity):
            LOG.warning("Inventory decision not established: orderId=%s", request.order_id)
            return None
        if (result.get("status") == "RESERVED" and result.get("reservationId") == request.reservation_id
            and "code" not in result):
            return ("RESERVED", None)
        if (result.get("status") == "REJECTED" and result.get("code") in REJECTION_CODES
            and "reservationId" not in result):
            return ("REJECTED", result["code"])
        LOG.warning("Inventory decision unrecognised: orderId=%s", request.order_id)
        return None
