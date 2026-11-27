# Alarms (seen in the console; the deploying identity may not create notification topics), and what the scripts and
# the pipeline need to know. No output carries a secret.

resource "aws_cloudwatch_metric_alarm" "errors" {
  for_each            = toset(["gateway", "admin"])
  alarm_name          = "${var.name}-${each.key}-errors"
  alarm_description   = "The ${each.key} function failed"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = "${var.name}-${each.key}" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

# A function turned away because the account's share of running functions was used up: visitors saw errors.
resource "aws_cloudwatch_metric_alarm" "throttled" {
  alarm_name          = "${var.name}-gateway-throttled"
  alarm_description   = "Requests to the chat were turned away: too many functions running at once"
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  dimensions          = { FunctionName = aws_lambda_function.gateway.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

output "url" {
  description = "Where the loader, the chat and the API are served."
  value       = "https://${aws_cloudfront_distribution.edge.domain_name}"
}

output "console_url" {
  description = "The admin console, where administrators sign in with the Cognito pool (infra/aws/console_admin.py)."
  value       = "https://${aws_cloudfront_distribution.console.domain_name}"
}

output "functions" {
  description = "The functions' names, for the scripts that release code to them and run the one-off jobs."
  value = {
    gateway = aws_lambda_function.gateway.function_name
    admin   = aws_lambda_function.admin.function_name
    ops     = aws_lambda_function.ops.function_name
  }
}

output "code" {
  description = "Where a release's package is uploaded."
  value       = { bucket = aws_s3_object.package.bucket, key = aws_s3_object.package.key }
}

output "admin_pool" {
  description = "The administrators' sign-in pool, for inviting the first one."
  value       = aws_cognito_user_pool.admins.id
}

output "deploy_role_arn" {
  description = "For the pipeline's AWS_DEPLOY_ROLE_ARN secret (it contains the account number: never commit it)."
  value       = one(aws_iam_role.deploy[*].arn)
}
