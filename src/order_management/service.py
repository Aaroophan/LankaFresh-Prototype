"""Order workflow: durable intent, immutable Inventory decision, atomic acceptance."""
import logging
from typing import Any

from order_management.inventory_client import InventoryClient
from order_management.models import Order, OrderRequest, InvalidRecord, PENDING, ACCEPTED, REJECTED
from order_management.repository import OrderRepository, SDK_ERRORS
from lanka_fresh_common.time_utils import utc_timestamp

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


class IdempotencyConflict(RuntimeError):
    """The stable order identity already belongs to a different request."""


class OrderService:
    def __init__(self, repository: OrderRepository, inventory: InventoryClient) -> None:
        self.repository = repository
        self.inventory = inventory

    def submit(self, request: OrderRequest) -> tuple[Order, bool]:
        order = self.repository.ensure_intent(request, utc_timestamp())
        if order.request != request:
            raise IdempotencyConflict("Idempotency-Key already used for different order data.")
        return self.process(order)

    def process(self, order: Order) -> tuple[Order, bool]:
        """Return latest known order and whether this call committed acceptance."""
        if order.status != PENDING:
            return order, False

        request = order.request
        decision = self.inventory.reserve(request)
        if decision is not None:
            status, code = decision
            terminal = (order.accepted(utc_timestamp()) if status == "RESERVED"
                        else order.rejected(utc_timestamp(), code))
            try:
                self.repository.transition(terminal)
                LOG.info("Order transition: orderId=%s status=%s", request.order_id, terminal.status)
                return terminal, terminal.status == ACCEPTED
            except SDK_ERRORS:
                # Includes CAS races and unknown commit outcomes. Never retry with
                # a different reservation or mark an uncertain order rejected.
                LOG.warning("Order transition needs reconciliation: orderId=%s", request.order_id, exc_info=True)

        try:
            current = self.repository.get(request.order_id)
        except SDK_ERRORS:
            LOG.warning("Order reconciliation read failed: orderId=%s", request.order_id, exc_info=True)
            return order, False
        if current is None or current.request != request:
            raise InvalidRecord("Durable order intent disappeared or changed.")
        LOG.info("Order reconciliation: orderId=%s status=%s", request.order_id, current.status)
        return current, False

    def recover(self, context: Any) -> dict[str, Any]:
        """Retry pending orders on a small table. Never mutate terminal orders."""
        summary = {"examined": 0, "accepted": 0, "rejected": 0,
                   "pending": 0, "errors": 0, "completeScan": True}

        def enough_time() -> bool:
            return (context is None or not hasattr(context, "get_remaining_time_in_millis")
                    or context.get_remaining_time_in_millis() > 35_000)

        pages = iter(self.repository.pending_pages())
        while enough_time():
            try:
                page = next(pages)
            except StopIteration:
                return summary
            for item in page:
                if not enough_time():
                    summary["completeScan"] = False
                    return summary
                summary["examined"] += 1
                try:
                    # Read the latest state because a public retry may have completed it.
                    candidate = Order.from_item(item)
                    current = self.repository.get(candidate.request.order_id)
                    if current is None or current.request != candidate.request:
                        raise InvalidRecord("Order recovery identity changed.")
                    result, _ = self.process(current)
                    key = {ACCEPTED: "accepted", REJECTED: "rejected", PENDING: "pending"}[result.status]
                    summary[key] += 1
                except (*SDK_ERRORS, InvalidRecord):
                    summary["errors"] += 1
                    LOG.exception("Order recovery failed: orderId=%s", item.get("orderId"))
        summary["completeScan"] = False
        return summary
