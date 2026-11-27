# The product as three Lambda functions from one package (docs/lambda-plan.md, L1): the chat's server, the admin
# API with the console, and the one-off jobs. The first two run the app's own web server inside the function, behind
# the AWS Lambda Web Adapter, and are called only by CloudFront (edge.tf, console.tf). Nothing runs, and nothing is
# charged, between requests.

data "aws_caller_identity" "here" {}

locals {
  # Every role the stack creates must carry this boundary: an AWS administrator publishes it once, by this name
  # (infra/aws/iam, infra/aws/SETUP.md).
  boundary = "arn:aws:iam::${data.aws_caller_identity.here.account_id}:policy/${var.name}-boundary"
  adapter  = "arn:aws:lambda:${var.region}:${var.adapter_layer.account}:layer:LambdaAdapterLayerArm64:${var.adapter_layer.version}"

  # Each instance signs in to the database with a token made from its own role, never a password (database.tf),
  # over TLS with the server's certificate checked (ucp.database).
  settings = {
    UCP_DATABASE_URL = "postgresql+asyncpg://${local.database.user}@${local.database.host}:5432/${local.database.name}"
    UCP_DATABASE_IAM = "1"
    UCP_REGION       = var.region
    UCP_SECRETS_FROM = var.name # the secrets and the late settings, read when an instance starts (secrets.tf)
    UCP_WEB_DIR      = "/var/task/web"
    # The visitor's address, written by CloudFront (edge.tf), which alone can call the functions.
    UCP_VISITOR_ADDRESS_HEADER = "x-ucp-viewer-address"
  }
  # How the Web Adapter runs the app: it starts the handler script, waits for /healthz, then passes each request on
  # and streams the reply.
  served = {
    AWS_LAMBDA_EXEC_WRAPPER      = "/opt/bootstrap"
    AWS_LWA_PORT                 = "8000"
    AWS_LWA_READINESS_CHECK_PATH = "/healthz"
    AWS_LWA_INVOKE_MODE          = "response_stream"
  }
  lambda_trust = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

# The package, uploaded once and used by all three functions. A new package is a new object version.
resource "random_id" "code" {
  byte_length = 4 # bucket names are global; the account number stays out of the name
}

#trivy:ignore:AWS-0089 Access logs for a bucket that holds only our own published code would cost more than they tell
resource "aws_s3_bucket" "code" {
  bucket        = "${var.name}-code-${random_id.code.hex}"
  force_destroy = true
}

resource "aws_s3_bucket_versioning" "code" {
  bucket = aws_s3_bucket.code.id
  versioning_configuration {
    status = "Enabled"
  }
}

#trivy:ignore:AWS-0132 Encrypted with S3's own keys; customer-managed keys come with production (infra/aws/SETUP.md)
resource "aws_s3_bucket_server_side_encryption_configuration" "code" {
  bucket = aws_s3_bucket.code.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "code" {
  bucket                  = aws_s3_bucket.code.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "code" {
  bucket = aws_s3_bucket.code.id
  rule {
    id     = "keep-the-last-releases"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days           = 30
      newer_noncurrent_versions = 10
    }
  }
}

resource "aws_s3_object" "package" {
  bucket      = aws_s3_bucket.code.id
  key         = "ucp.zip"
  source      = var.package
  source_hash = filemd5(var.package)
  depends_on  = [aws_s3_bucket_versioning.code]
}

resource "aws_cloudwatch_log_group" "function" {
  for_each          = toset(["gateway", "admin", "ops"])
  name              = "/${var.name}/${each.key}"
  retention_in_days = 14
}

# One role a function, each with only what that function does.
resource "aws_iam_role" "function" {
  for_each             = toset(["gateway", "admin", "ops"])
  name                 = "${var.name}-${each.key}"
  assume_role_policy   = local.lambda_trust
  permissions_boundary = local.boundary
}

# What all three do: write their own log, read the deployment's secrets when an instance starts, and sign in to the
# database as the application's user.
resource "aws_iam_role_policy" "function" {
  for_each = aws_iam_role.function
  name     = "run"
  role     = each.value.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.function[each.key].arn}:*"
      },
      { Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = local.secrets },
      { Effect = "Allow", Action = "rds-db:connect", Resource = local.database.sign_in },
    ]
  })
}

# The chat's server alone keeps visitors' files and speaks: Transcribe hears the visitor through an address this role
# signs, and Polly reads the answer, in this environment's own region (docs/voice.md).
#trivy:ignore:AWS-0057 Transcribe streaming has no resource to name, and Polly's only resources are lexicons, which we have none of; the boundary pins both to the region
resource "aws_iam_role_policy" "gateway" {
  name = "files-and-speech"
  role = aws_iam_role.function["gateway"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:GetObjectTagging", "s3:PutObjectTagging"]
        Resource = "${aws_s3_bucket.files.arn}/*"
      },
      # So that asking for a file that is not there is answered "not found", not "refused".
      { Effect = "Allow", Action = "s3:ListBucket", Resource = aws_s3_bucket.files.arn },
      {
        Effect   = "Allow"
        Action   = ["polly:SynthesizeSpeech", "transcribe:StartStreamTranscriptionWebSocket"]
        Resource = "*" # neither names a resource of ours: Polly's are lexicons, which we have none of
      },
    ]
  })
}

#trivy:ignore:AWS-0066 Tracing is outside the base version; the functions log each request with its reference
resource "aws_lambda_function" "gateway" {
  function_name     = "${var.name}-gateway"
  role              = aws_iam_role.function["gateway"].arn
  s3_bucket         = aws_s3_object.package.bucket
  s3_key            = aws_s3_object.package.key
  s3_object_version = aws_s3_object.package.version_id
  runtime           = "python3.12"
  architectures     = ["arm64"]
  handler           = "run-gateway.sh"
  layers            = [local.adapter]
  memory_size       = var.gateway_memory
  # An answer may take 5 minutes, and its reading aloud 2 more; the function ends with the stream.
  timeout = 600
  environment {
    variables = merge(local.settings, local.served, {
      UCP_FILES_BUCKET = aws_s3_bucket.files.bucket
      UCP_SPEECH       = "aws"
    }, var.test_page_widget == null ? {} : { UCP_TEST_PAGE_WIDGET = var.test_page_widget })
  }
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function["gateway"].name
  }
  depends_on = [aws_iam_role_policy.function]
}

#trivy:ignore:AWS-0066 Tracing is outside the base version; the functions log each request with its reference
resource "aws_lambda_function" "admin" {
  function_name     = "${var.name}-admin"
  role              = aws_iam_role.function["admin"].arn
  s3_bucket         = aws_s3_object.package.bucket
  s3_key            = aws_s3_object.package.key
  s3_object_version = aws_s3_object.package.version_id
  runtime           = "python3.12"
  architectures     = ["arm64"]
  handler           = "run-admin.sh"
  layers            = [local.adapter]
  memory_size       = var.admin_memory
  timeout           = 60 # the slowest call is the install check, at most 10 s a page
  environment {
    variables = merge(local.settings, local.served)
  }
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function["admin"].name
  }
  depends_on = [aws_iam_role_policy.function]
}

# The one-off jobs (ucp.aws_lambda.ops): migrations, a widget file, the first administrator, the PF check. A plain
# function, invoked by infra/aws/stack.py and deploy.py and by nothing else.
#trivy:ignore:AWS-0066 Tracing is outside the base version; the functions log each request with its reference
resource "aws_lambda_function" "ops" {
  function_name     = "${var.name}-ops"
  role              = aws_iam_role.function["ops"].arn
  s3_bucket         = aws_s3_object.package.bucket
  s3_key            = aws_s3_object.package.key
  s3_object_version = aws_s3_object.package.version_id
  runtime           = "python3.12"
  architectures     = ["arm64"]
  handler           = "ucp.aws_lambda.ops"
  memory_size       = 512
  timeout           = 300
  environment {
    variables = local.settings
  }
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function["ops"].name
  }
  depends_on = [aws_iam_role_policy.function]
}

# Each web function's own address, which takes only requests signed by AWS: CloudFront signs them (edge.tf), so
# nothing else can call a function, not even with the address.
resource "aws_lambda_function_url" "gateway" {
  function_name      = aws_lambda_function.gateway.function_name
  authorization_type = "AWS_IAM"
  invoke_mode        = "RESPONSE_STREAM"
}

resource "aws_lambda_function_url" "admin" {
  function_name      = aws_lambda_function.admin.function_name
  authorization_type = "AWS_IAM"
  invoke_mode        = "RESPONSE_STREAM"
}
