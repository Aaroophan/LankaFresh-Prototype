locals {
  tables = {
    orders    = { name = local.names.orders_table, key = "orderId" }
    inventory = { name = local.names.inventory_table, key = "pk" }
    outbox    = { name = local.names.outbox_table, key = "eventId" }
  }
}

resource "aws_dynamodb_table" "context" {
  for_each     = local.tables
  name         = each.value.name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = each.value.key

  attribute {
    name = each.value.key
    type = "S"
  }

  # Only the outbox needs a stream; the publisher reads the durable record.
  stream_enabled   = each.key == "outbox"
  stream_view_type = each.key == "outbox" ? "KEYS_ONLY" : null

  # Default AWS-owned encryption at rest; no TTL or paid PITR in this slice.
  deletion_protection_enabled = false
}
