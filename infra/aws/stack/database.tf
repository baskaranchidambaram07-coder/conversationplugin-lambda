# The database: Aurora PostgreSQL Serverless, which scales down to nothing and pauses when no one is connected, and
# resumes on the next connection (docs/lambda-plan.md, L3). It is reached over Aurora's internet access gateway, with
# IAM sign-in only: the functions are in no private network, since a function there could not stream answers.
#
# Terraform's AWS provider cannot yet make a cluster of this kind, so infra/aws/stack.py makes it with the AWS command
# line before this runs, and removes it on teardown. Here it is only read.

data "aws_rds_cluster" "main" {
  cluster_identifier = "${var.name}-database"
}

locals {
  database = {
    host = data.aws_rds_cluster.main.endpoint
    name = coalesce(data.aws_rds_cluster.main.database_name, "postgres") # the engine's own, if none was named
    user = data.aws_rds_cluster.main.master_username
    # What a role needs to sign in as that user: named by the cluster's own ID, not its name.
    sign_in = join("", [
      "arn:aws:rds-db:${var.region}:${data.aws_caller_identity.here.account_id}:dbuser:",
      "${data.aws_rds_cluster.main.cluster_resource_id}/${data.aws_rds_cluster.main.master_username}",
    ])
  }
}
