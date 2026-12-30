output "aws_region" {
  description = "Region for the signed API client and AWS verification commands."
  value       = var.aws_region
}

output "api_base_url" {
  description = "REST API stage URL; sign POST /orders and GET /orders/{orderId} with SigV4."
  value       = aws_api_gateway_stage.demo.invoke_url
}

output "lambda_function_names" {
  value = { for key, fn in aws_lambda_function.context : key => fn.function_name }
}

output "dynamodb_table_names" {
  value = { for key, table in aws_dynamodb_table.context : key => table.name }
}

output "event_bus_name" {
  value = aws_cloudwatch_event_bus.domain.name
}

output "verification_queue_url" {
  value = aws_sqs_queue.events["verification"].url
}

output "delivery_dlq_url" {
  value = aws_sqs_queue.events["delivery_dlq"].url
}

output "recovery_schedule_group" {
  value = aws_scheduler_schedule_group.recovery.name
}

output "recovery_schedule_names" {
  value = { for key, schedule in aws_scheduler_schedule.recovery : key => schedule.name }
}

output "lambda_log_group_names" {
  value = { for key, group in aws_cloudwatch_log_group.lambda : key => group.name }
}
