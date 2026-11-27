# The admin console (M9) and the admin API behind it: the admin function, reached through a CloudFront address of
# its own, so the console is its own origin, as its policies require. Administrators sign in with an Amazon Cognito
# user pool: no self sign-up, an authenticator app required, Cognito's own sign-in pages.

#trivy:ignore:AWS-0011 A web firewall is outside the base version (docs/tech-stack.md section 5); it comes with production
#trivy:ignore:AWS-0010 CloudFront's access logs come with production; each function logs its own requests
#trivy:ignore:AWS-0013 The address is CloudFront's own, whose certificate fixes the least TLS version; ours come with our own domain
resource "aws_cloudfront_distribution" "console" {
  enabled             = true
  comment             = "${var.name} console"
  price_class         = "PriceClass_100"
  http_version        = "http2and3"
  is_ipv6_enabled     = true
  wait_for_deployment = false

  origin {
    origin_id                = "admin"
    domain_name              = replace(replace(aws_lambda_function_url.admin.function_url, "https://", ""), "/", "")
    origin_access_control_id = aws_cloudfront_origin_access_control.functions.id
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
      # The slowest call is the install check, at most 10 s a page; the first after a quiet spell also waits for
      # the database to resume.
      origin_read_timeout      = 60
      origin_keepalive_timeout = 5
    }
  }

  default_cache_behavior {
    target_origin_id           = "admin"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods             = ["GET", "HEAD"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_but_host.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.plain.id
    compress                   = true
    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.forward.arn
    }
  }

  ordered_cache_behavior {
    path_pattern               = "/assets/*" # the console's and the preview's files, named by their content
    target_origin_id           = "admin"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    compress                   = true
    response_headers_policy_id = aws_cloudfront_response_headers_policy.plain.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

resource "aws_cognito_user_pool" "admins" {
  name                     = "${var.name}-admins"
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  mfa_configuration        = "ON"
  deletion_protection      = var.protect_data ? "ACTIVE" : "INACTIVE"
  software_token_mfa_configuration {
    enabled = true # an authenticator app, set up at the first sign-in
  }
  admin_create_user_config {
    allow_admin_create_user_only = true # administrators are invited (infra/aws/console_admin.py), never sign up
  }
  password_policy {
    minimum_length                   = 14
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 3
  }
  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

resource "random_id" "admins" {
  byte_length = 4 # sign-in addresses are global; the account number stays out of the name
}

resource "aws_cognito_user_pool_domain" "admins" {
  domain                = "${var.name}-admins-${random_id.admins.hex}"
  user_pool_id          = aws_cognito_user_pool.admins.id
  managed_login_version = 2 # Cognito's current sign-in pages, which set up the authenticator app
}

resource "aws_cognito_user_pool_client" "console" {
  name                                 = "${var.name}-console"
  user_pool_id                         = aws_cognito_user_pool.admins.id
  generate_secret                      = false # a browser app: the code is exchanged with PKCE (web/console/src/signIn.ts)
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = ["https://${aws_cloudfront_distribution.console.domain_name}/signed-in"]
  explicit_auth_flows                  = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true
  id_token_validity                    = 60 # the console's session ends a minute before its ID token expires
  access_token_validity                = 60
  refresh_token_validity               = 1
  token_validity_units {
    id_token      = "minutes"
    access_token  = "minutes"
    refresh_token = "days"
  }
}

resource "aws_cognito_managed_login_branding" "console" {
  user_pool_id                = aws_cognito_user_pool.admins.id
  client_id                   = aws_cognito_user_pool_client.console.id
  use_cognito_provided_values = true
}
