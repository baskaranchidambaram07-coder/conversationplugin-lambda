# The public way in: CloudFront, on an address AWS provides, in front of the chat's function. Only CloudFront can
# call the function: its address takes requests signed by AWS alone, and CloudFront signs each one for this
# distribution (an origin access control). The console has its own distribution (console.tf), so it is its own
# origin, as its policies require.

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized" # keeps a reply for as long as the function's own cache-control says
}

# Everything the visitor sent but the Host header: a function's address answers only to its own name.
data "aws_cloudfront_origin_request_policy" "all_but_host" {
  name = "Managed-AllViewerExceptHostHeader"
}

resource "aws_cloudfront_origin_access_control" "functions" {
  name                              = "${var.name}-functions"
  description                       = "Signs every request CloudFront sends to a function"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# Lambda adds headers of its own to every reply: its trace ID and two it renames. A visitor needs none of them, so
# CloudFront takes them off. (Its request ID stays: CloudFront will not remove that one.)
resource "aws_cloudfront_response_headers_policy" "plain" {
  name    = "${var.name}-plain"
  comment = "Takes off the headers Lambda adds to a function's replies"
  remove_headers_config {
    dynamic "items" {
      for_each = toset(["x-amzn-trace-id", "x-amzn-remapped-date", "x-amzn-remapped-content-length"])
      content {
        header = items.value
      }
    }
  }
}

# Runs on each request before it is signed. Signing puts CloudFront's own signature in the Authorization header, so
# the visitor's is copied aside first, and the function's entry puts it back (ucp.aws_lambda). The visitor's address,
# for the limits per address, is written here too: whatever a visitor wrote in either header is overwritten.
resource "aws_cloudfront_function" "forward" {
  name    = "${var.name}-forward"
  runtime = "cloudfront-js-2.0"
  comment = "Keeps the visitor's Authorization header and address for the function"
  publish = true
  code    = <<-EOT
    function handler(event) {
      var request = event.request;
      delete request.headers["x-ucp-authorization"];
      if (request.headers.authorization) {
        request.headers["x-ucp-authorization"] = { value: request.headers.authorization.value };
      }
      request.headers["x-ucp-viewer-address"] = { value: event.viewer.ip + ":0" };
      return request;
    }
  EOT
}

#trivy:ignore:AWS-0011 A web firewall is outside the base version (docs/tech-stack.md section 5); it comes with production
#trivy:ignore:AWS-0010 CloudFront's access logs come with production; each function logs its own requests
#trivy:ignore:AWS-0013 The address is CloudFront's own, whose certificate fixes the least TLS version; ours come with our own domain
resource "aws_cloudfront_distribution" "edge" {
  enabled             = true
  comment             = "${var.name} chat"
  price_class         = "PriceClass_100"
  http_version        = "http2and3"
  is_ipv6_enabled     = true
  wait_for_deployment = false

  origin {
    origin_id                = "gateway"
    domain_name              = replace(replace(aws_lambda_function_url.gateway.function_url, "https://", ""), "/", "")
    origin_access_control_id = aws_cloudfront_origin_access_control.functions.id
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
      # The first request after a quiet spell waits for the database to resume, about 15 seconds; an answer's
      # stream sends a heartbeat every 15.
      origin_read_timeout      = 60
      origin_keepalive_timeout = 5
    }
  }

  default_cache_behavior {
    target_origin_id           = "gateway"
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

  # What every visitor's page fetches, the same for all: the loader, the chat's files (named by their content) and
  # a widget's public settings. Kept at the edge for as long as the function says (five minutes, a year, a minute),
  # so a page view does not start a function or wake the database.
  dynamic "ordered_cache_behavior" {
    for_each = toset(["/loader.js", "/assets/*", "/v1/widgets/*", "/v1/images/*"])
    content {
      path_pattern               = ordered_cache_behavior.value
      target_origin_id           = "gateway"
      viewer_protocol_policy     = "redirect-to-https"
      allowed_methods            = ["GET", "HEAD"]
      cached_methods             = ["GET", "HEAD"]
      cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
      compress                   = true
      response_headers_policy_id = aws_cloudfront_response_headers_policy.plain.id
    }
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

# CloudFront, for these two distributions alone, may call the functions through their addresses. AWS asks for both
# permissions.
resource "aws_lambda_permission" "cloudfront_url" {
  for_each = {
    gateway = aws_cloudfront_distribution.edge.arn
    admin   = aws_cloudfront_distribution.console.arn
  }
  statement_id           = "CloudFrontCallsTheAddress"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = "${var.name}-${each.key}"
  principal              = "cloudfront.amazonaws.com"
  source_arn             = each.value
  function_url_auth_type = "AWS_IAM"
  depends_on             = [aws_lambda_function.gateway, aws_lambda_function.admin]
}

resource "aws_lambda_permission" "cloudfront_function" {
  for_each = {
    gateway = aws_cloudfront_distribution.edge.arn
    admin   = aws_cloudfront_distribution.console.arn
  }
  statement_id  = "CloudFrontCallsTheFunction"
  action        = "lambda:InvokeFunction"
  function_name = "${var.name}-${each.key}"
  principal     = "cloudfront.amazonaws.com"
  source_arn    = each.value
  depends_on    = [aws_lambda_function.gateway, aws_lambda_function.admin]
}
