locals {
  api_stage_name = "demo"
  api_routes = {
    place_order = {
      resource_id     = aws_api_gateway_resource.orders.id
      method          = "POST"
      permission_path = "orders"
    }
    get_order = {
      resource_id     = aws_api_gateway_resource.order.id
      method          = "GET"
      permission_path = "orders/*"
    }
  }
}

resource "aws_api_gateway_rest_api" "orders" {
  name        = local.names.api
  description = "IAM-authenticated Lanka Fresh prototype order API"

  endpoint_configuration {
    types = ["REGIONAL"]
  }
}

resource "aws_api_gateway_resource" "orders" {
  rest_api_id = aws_api_gateway_rest_api.orders.id
  parent_id   = aws_api_gateway_rest_api.orders.root_resource_id
  path_part   = "orders"
}

resource "aws_api_gateway_resource" "order" {
  rest_api_id = aws_api_gateway_rest_api.orders.id
  parent_id   = aws_api_gateway_resource.orders.id
  path_part   = "{orderId}"
}

resource "aws_api_gateway_method" "route" {
  for_each      = local.api_routes
  rest_api_id   = aws_api_gateway_rest_api.orders.id
  resource_id   = each.value.resource_id
  http_method   = each.value.method
  authorization = "AWS_IAM"

  request_parameters = each.key == "get_order" ? {
    "method.request.path.orderId" = true
  } : {}
}

resource "aws_api_gateway_integration" "route" {
  for_each                = local.api_routes
  rest_api_id             = aws_api_gateway_rest_api.orders.id
  resource_id             = each.value.resource_id
  http_method             = aws_api_gateway_method.route[each.key].http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = aws_lambda_function.context["order_management"].invoke_arn
  timeout_milliseconds    = 29000
}

resource "aws_lambda_permission" "api" {
  for_each       = local.api_routes
  statement_id   = "AllowApi-${each.key}"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.context["order_management"].function_name
  principal      = "apigateway.amazonaws.com"
  source_account = var.expected_account_id
  source_arn     = "${aws_api_gateway_rest_api.orders.execution_arn}/${local.api_stage_name}/${each.value.method}/${each.value.permission_path}"
}

resource "aws_api_gateway_deployment" "orders" {
  rest_api_id = aws_api_gateway_rest_api.orders.id

  triggers = {
    redeployment = sha1(jsonencode({
      resources    = local.api_routes
      methods      = aws_api_gateway_method.route
      integrations = aws_api_gateway_integration.route
    }))
  }

  lifecycle {
    create_before_destroy = true
  }

  depends_on = [
    aws_api_gateway_integration.route,
    aws_lambda_permission.api,
    aws_cloudwatch_event_target.verification,
    aws_lambda_event_source_mapping.outbox
  ]
}

resource "aws_api_gateway_stage" "demo" {
  rest_api_id   = aws_api_gateway_rest_api.orders.id
  deployment_id = aws_api_gateway_deployment.orders.id
  stage_name    = local.api_stage_name
}

resource "aws_api_gateway_method_settings" "throttling" {
  rest_api_id = aws_api_gateway_rest_api.orders.id
  stage_name  = aws_api_gateway_stage.demo.stage_name
  method_path = "*/*"

  settings {
    throttling_rate_limit  = 5
    throttling_burst_limit = 10
    metrics_enabled        = false
    data_trace_enabled     = false
  }
}
