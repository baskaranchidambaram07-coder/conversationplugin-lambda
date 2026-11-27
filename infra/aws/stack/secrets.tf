# The settings that are secret, in Secrets Manager under the environment's name (ucp-dev-fn/ in dev). Lambda cannot
# hand a function its secrets as a container platform does, so each instance reads them once when it starts
# (ucp.aws_lambda). Generated values are written once, write-only, and never stored in the state. The platform's own
# PF connection profiles, if any, come from .env through infra/aws/secret_store.py, so they never pass through
# Terraform at all; a customer's organisations connect PF in the admin console instead.

ephemeral "random_password" "session_key" {
  length  = 43
  special = false
}

ephemeral "random_password" "smoke_secret" {
  length  = 43
  special = false
}

# Seals the secrets administrators set through the admin API (ucp.vault): 43 base64url characters are 32 bytes.
ephemeral "random_password" "secrets_key" {
  length  = 43
  special = false
}

resource "aws_secretsmanager_secret" "session_keys" {
  name                    = "${var.name}/session-keys"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "session_keys" {
  secret_id                = aws_secretsmanager_secret.session_keys.id
  secret_string_wo         = "k1:${ephemeral.random_password.session_key.result}"
  secret_string_wo_version = 1
}

resource "aws_secretsmanager_secret" "host_secrets" {
  name                    = "${var.name}/host-secrets"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "host_secrets" {
  secret_id        = aws_secretsmanager_secret.host_secrets.id
  secret_string_wo = jsonencode({ smoke = "k1:${ephemeral.random_password.smoke_secret.result}" })
  # A customer's secret is added later with infra/aws/secret_store.py, not here. Raising this number writes the whole
  # value again and drops those: add them again afterwards, and hand the customers their new secrets.
  secret_string_wo_version = 1
}

resource "aws_secretsmanager_secret" "secrets_key" {
  name                    = "${var.name}/secrets-key"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "secrets_key" {
  secret_id                = aws_secretsmanager_secret.secrets_key.id
  secret_string_wo         = "k1:${ephemeral.random_password.secrets_key.result}"
  secret_string_wo_version = 1 # never written again: a new key would leave the sealed secrets unreadable
}

resource "aws_secretsmanager_secret" "agent_profiles" {
  name                    = "${var.name}/agent-profiles"
  recovery_window_in_days = 0
}

# Starts empty, so the functions can start: organisations connect PF in the console. Where the platform has PF
# connections of its own (dev), secret_store.py writes them over this, and Terraform does not write it again.
resource "aws_secretsmanager_secret_version" "agent_profiles" {
  secret_id                = aws_secretsmanager_secret.agent_profiles.id
  secret_string_wo         = "{}"
  secret_string_wo_version = 1
}

# Not secret, but known only once everything is built: the two public addresses and the sign-in pool's details. A
# function cannot be given them as its own settings, because the addresses belong to the CloudFront distributions,
# which are made after the functions they lead to. So they are kept here and read with the secrets.
resource "aws_secretsmanager_secret" "settings" {
  name                    = "${var.name}/settings"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "settings" {
  secret_id = aws_secretsmanager_secret.settings.id
  secret_string = jsonencode({
    UCP_PUBLIC_ORIGIN  = "https://${aws_cloudfront_distribution.edge.domain_name}"
    UCP_GATEWAY_ORIGIN = "https://${aws_cloudfront_distribution.edge.domain_name}"
    UCP_ADMIN_ORIGINS  = "https://${aws_cloudfront_distribution.console.domain_name}"
    UCP_ADMIN_ISSUER   = "https://${aws_cognito_user_pool.admins.endpoint}"
    UCP_ADMIN_AUDIENCE = aws_cognito_user_pool_client.console.id
  })
}

locals {
  # What every function reads when an instance starts.
  secrets = [
    aws_secretsmanager_secret.session_keys.arn,
    aws_secretsmanager_secret.host_secrets.arn,
    aws_secretsmanager_secret.secrets_key.arn,
    aws_secretsmanager_secret.agent_profiles.arn,
    aws_secretsmanager_secret.settings.arn,
  ]
}
