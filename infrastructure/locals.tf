locals {
  common_tags = {
    Project     = "LankaFresh-Prototype"
    Environment = "academic-prototype"
    ManagedBy   = "Terraform"
  }

  names = {
    api                 = "${var.project_prefix}-api"
    order_management    = "${var.project_prefix}-order-management"
    inventory           = "${var.project_prefix}-inventory"
    outbox_publisher    = "${var.project_prefix}-outbox-publisher"
    orders_table        = "${var.project_prefix}-orders"
    inventory_table     = "${var.project_prefix}-inventory"
    outbox_table        = "${var.project_prefix}-order-outbox"
    event_bus           = "${var.project_prefix}-events"
    verification_queue  = "${var.project_prefix}-event-verification"
    delivery_dlq        = "${var.project_prefix}-event-delivery-dlq"
    order_recovery      = "${var.project_prefix}-order-recovery"
    outbox_recovery     = "${var.project_prefix}-outbox-recovery"
  }

  lambda_runtime = "python3.14"
}
