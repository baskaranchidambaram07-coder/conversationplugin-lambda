# One environment's settings. Each environment has a file infra/aws/environments/NAME.tfvars.json, which
# infra/aws/stack.py passes to Terraform: dev.tfvars.json is our development environment, example.tfvars.json the
# starting point for a customer's (infra/aws/SETUP.md). The defaults suit a customer.

variable "name" {
  description = <<-EOT
    The prefix of every resource's name, such as ucp-prod. The access policies are written for it
    (python infra/aws/stack.py policies), so it cannot change once built.
  EOT
  type        = string
  validation {
    # Function and role names stay well inside AWS's limits; Cognito refuses these words in a sign-in address.
    condition     = can(regex("^[a-z][a-z0-9-]{2,18}[a-z0-9]$", var.name)) && !can(regex("aws|amazon|cognito", var.name))
    error_message = "4 to 20 lower-case letters, digits and hyphens, starting with a letter, without aws, amazon or cognito."
  }
}

variable "environment" {
  description = "The environment tag on every resource, such as prod or test. The access policies check it."
  type        = string
  default     = "prod"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "package" {
  description = <<-EOT
    The functions' code: the zip infra/aws/package.py builds (the app, its Python packages for Linux on ARM, and the
    built chat, loader and console). infra/aws/stack.py passes it.
  EOT
  type        = string
}

variable "adapter_layer" {
  description = <<-EOT
    The AWS Lambda Web Adapter, which runs the app's own web server inside a function and streams its answers: the
    layer AWS publishes in every region, by its publishing account and its version (1.1.0 is version 30). The
    account is AWS's, not ours.
  EOT
  type        = object({ account = string, version = number })
  default     = { account = "753240598075", version = 30 }
}

variable "gateway_memory" {
  description = <<-EOT
    The chat function's memory in MB (its processor share follows it). A question may bring five files of 10 MB,
    which are held in memory on their way to the agent.
  EOT
  type        = number
  default     = 1536
}

variable "admin_memory" {
  description = "The admin function's memory in MB."
  type        = number
  default     = 512
}

variable "database_max_capacity" {
  description = <<-EOT
    The most the database may scale to, in Aurora capacity units (one is about 2 GB of memory). It scales down to
    nothing and pauses when idle. Read by infra/aws/stack.py, which makes the database: Terraform's provider cannot
    yet make one that is reached without a private network (docs/lambda-plan.md, L3).
  EOT
  type        = number
  default     = 4
}

variable "database_pause_seconds" {
  description = "How long the database stays up with no connection before it pauses: 300 to 86,400 seconds."
  type        = number
  default     = 300
}

variable "protect_data" {
  description = <<-EOT
    true: the database, the files' bucket and the administrators' sign-in pool refuse to be deleted, so stack.py
    teardown stops at them until this is set to false and applied. Leave it true wherever the data matters.
  EOT
  type        = bool
  default     = true
}

variable "pf_profiles_from_script" {
  description = <<-EOT
    true (dev): the platform has PF connection profiles of its own, written by infra/aws/secret_store.py
    agent-profiles, and each release checks them. false: each organisation connects its PF agent in the admin
    console. Read by infra/aws/deploy.py.
  EOT
  type        = bool
  default     = false
}

variable "widget_file" {
  description = <<-EOT
    A widget file in the package that each release publishes (dev: deploy/widgets.dev.json), undoing console edits to
    the widgets it names. Unset: widgets are made only in the admin console. Read by infra/aws/deploy.py.
  EOT
  type        = string
  default     = null
}

variable "test_page_widget" {
  description = <<-EOT
    A widget made in the console whose script tag the chat's own address then shows on a plain test page, a stand-in
    for a customer's site (dev). The widget appears there once it is published and names the chat's address among its
    sites. Unset: the chat's address shows no page.
  EOT
  type        = string
  default     = null
}

variable "github_subject_prefix" {
  description = <<-EOT
    Only where GitHub's pipeline deploys (dev). How GitHub names the repository in a run's identity, in GitHub's
    immutable form, which adds the owner's and the repository's public IDs, so a renamed or re-created repository
    cannot take over the deploy role. Read it with: gh api repos/OWNER/REPO/actions/oidc/customization/sub
    (sub_claim_prefix). Unset: no GitHub sign-in is made.
  EOT
  type        = string
  default     = null
}

variable "deploy_branches" {
  description = "Branches whose pushes may deploy to this environment (with github_subject_prefix)."
  type        = list(string)
  default     = []
}
