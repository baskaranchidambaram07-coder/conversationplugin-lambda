# Attached files (M10; docs/lambda-plan.md, L4). A visitor's browser sends a file straight to this bucket, through an
# address the chat's server signs for that one file, since a request to a function may not carry 10 MB. GuardDuty
# Malware Protection scans each new object and tags it with its verdict, and the server keeps a file only once its
# tag says it is clean (ucp.blobs). It fails closed.

resource "random_id" "files" {
  byte_length = 4 # bucket names are global; the account number stays out of the name
}

#trivy:ignore:AWS-0089 Access logs come with production; every upload and download is logged by the server that allows it
#trivy:ignore:AWS-0132 Encrypted with S3's own keys; customer-managed keys come with production (infra/aws/SETUP.md)
#trivy:ignore:AWS-0090 A file is written once and never changed, so there are no earlier versions to keep
resource "aws_s3_bucket" "files" {
  bucket        = "${var.name}-files-${random_id.files.hex}"
  force_destroy = !var.protect_data
}

resource "aws_s3_bucket_server_side_encryption_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# The chat's page is on the chat's address and the bucket on another, so the browser asks the bucket first whether
# that page may send it a file. Only that page may, and only send.
resource "aws_s3_bucket_cors_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  cors_rule {
    allowed_origins = ["https://${aws_cloudfront_distribution.edge.domain_name}"]
    allowed_methods = ["PUT"]
    allowed_headers = ["content-type"]
    max_age_seconds = 3000
  }
}

# A file that was sent but never kept (refused, or its visitor left) is deleted after a day.
resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    id     = "forget-what-was-never-kept"
    status = "Enabled"
    filter {
      prefix = "incoming/"
    }
    expiration {
      days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

resource "aws_s3_bucket_policy" "files" {
  bucket = aws_s3_bucket.files.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "TlsOnly"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.files.arn, "${aws_s3_bucket.files.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        # Nothing but the scan itself may read an object until the scan has tagged it clean: not even the server.
        Sid       = "OnlyScannedFilesAreRead"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource  = "${aws_s3_bucket.files.arn}/*"
        Condition = {
          StringNotEquals = { "s3:ExistingObjectTag/GuardDutyMalwareScanStatus" = "NO_THREATS_FOUND" }
          ArnNotEquals    = { "aws:PrincipalArn" = aws_iam_role.scan.arn }
        }
      },
    ]
  })
  depends_on = [aws_s3_bucket_public_access_block.files]
}

# The scan: GuardDuty Malware Protection for S3, on this bucket alone, for what has just been sent. It needs no
# other part of GuardDuty to be on. It takes this role to read each new object and tag it.
resource "aws_iam_role" "scan" {
  name                 = "${var.name}-scan"
  permissions_boundary = local.boundary
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "malware-protection-plan.guardduty.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# As GuardDuty's guide gives it: the rule it manages to hear of new objects, and reading and tagging them.
resource "aws_iam_role_policy" "scan" {
  name = "scan-new-files"
  role = aws_iam_role.scan.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["events:PutRule", "events:DeleteRule", "events:PutTargets", "events:RemoveTargets"]
        Resource = "arn:aws:events:${var.region}:${data.aws_caller_identity.here.account_id}:rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*"
        Condition = {
          StringLike = { "events:ManagedBy" = "malware-protection-plan.guardduty.amazonaws.com" }
        }
      },
      {
        Effect   = "Allow"
        Action   = ["events:DescribeRule", "events:ListTargetsByRule"]
        Resource = "arn:aws:events:${var.region}:${data.aws_caller_identity.here.account_id}:rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*"
      },
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging", "s3:GetObjectVersionTagging",
          "s3:PutObjectTagging", "s3:PutObjectVersionTagging",
        ]
        Resource = "${aws_s3_bucket.files.arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutBucketNotification", "s3:GetBucketNotification", "s3:ListBucket"]
        Resource = aws_s3_bucket.files.arn
      },
      {
        Effect   = "Allow"
        Action   = "s3:PutObject" # the object GuardDuty writes once, to prove to itself that it can
        Resource = "${aws_s3_bucket.files.arn}/malware-protection-resource-validation-object"
      },
    ]
  })
}

resource "aws_guardduty_malware_protection_plan" "files" {
  role = aws_iam_role.scan.arn
  protected_resource {
    s3_bucket {
      bucket_name     = aws_s3_bucket.files.bucket
      object_prefixes = ["incoming/"]
    }
  }
  actions {
    tagging {
      status = "ENABLED"
    }
  }
  depends_on = [aws_iam_role_policy.scan]
}
