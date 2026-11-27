# Dev only (github_subject_prefix). How the GitHub pipeline deploys without stored keys: GitHub signs each run's
# identity, and only runs on the named branches of this repository may take the deploy role. The role can upload a
# package, give it to the three functions, run the one-off jobs (migrations, publishing the widget file, the PF
# check) and read the smoke widget's secret. Nothing else, and never beyond the project's permissions boundary.

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.github_subject_prefix == null ? 0 : 1
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "deploy" {
  count                = var.github_subject_prefix == null ? 0 : 1
  name                 = "${var.name}-github-deploy"
  permissions_boundary = local.boundary
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github[0].arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = [
            for branch in var.deploy_branches : "${var.github_subject_prefix}:ref:refs/heads/${branch}"
          ]
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "deploy" {
  count = var.github_subject_prefix == null ? 0 : 1
  name  = "release-the-functions"
  role  = aws_iam_role.deploy[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "s3:ListAllMyBuckets", Resource = "*" }, # to find the code bucket by its name
      { Effect = "Allow", Action = ["s3:PutObject", "s3:GetObject"], Resource = "${aws_s3_bucket.code.arn}/*" },
      {
        Effect = "Allow"
        Action = [
          "lambda:UpdateFunctionCode", "lambda:GetFunction", "lambda:GetFunctionConfiguration",
          "lambda:InvokeFunction",
        ]
        Resource = [
          aws_lambda_function.gateway.arn, aws_lambda_function.admin.arn, aws_lambda_function.ops.arn,
        ]
      },
      {
        # The smoke widget's secret, and the public addresses to run the smoke suite against.
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = [aws_secretsmanager_secret.host_secrets.arn, aws_secretsmanager_secret.settings.arn]
      },
    ]
  })
}
