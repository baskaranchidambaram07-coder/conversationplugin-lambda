# The development environment on AWS

The Conversation Plugin on AWS Lambda: nothing runs, and nothing is charged by the hour, while nobody uses it. `docs/lambda-plan.md` gives the design and its reasons; `SETUP.md` here is the guide a customer installs from. This page is for running our own development environment, `ucp-dev-fn`, in `us-east-1`.

Run every command from the repository root, in Git Bash, with the AWS command line signed in as the deploying user (`service-commandline-user`). Terraform comes from `.tools/terraform`. No command prints a secret or the account number.

## What is there

| Part | AWS service | Name |
|---|---|---|
| The chat's server | Lambda function, behind CloudFront | `ucp-dev-fn-gateway` |
| The admin API and console | Lambda function, behind its own CloudFront address | `ucp-dev-fn-admin` |
| One-off jobs: migrations, the widget file, the first administrator, the PF check | Lambda function | `ucp-dev-fn-ops` |
| Database | Aurora PostgreSQL Serverless, paused when idle | `ucp-dev-fn-database` |
| Attached files, scanned by GuardDuty | S3 | `ucp-dev-fn-files-…` |
| Releases | S3 | `ucp-dev-fn-code-…` |
| Secrets and late settings | Secrets Manager | `ucp-dev-fn/…` |
| Administrators' sign-in | Cognito | `ucp-dev-fn-admins` |
| Logs | CloudWatch | `/ucp-dev-fn/gateway`, `/admin`, `/ops` |

There is no network of our own, no load balancer, no container and no registry.

## Commands

| Task | Command | Takes |
|---|---|---|
| Write the two access policies for an administrator to publish | `python infra/aws/stack.py policies` | seconds |
| Once: the bucket for Terraform's state | `python infra/aws/stack.py bootstrap` | 1 minute |
| Build the functions' package | `python infra/aws/stack.py package` | 2 minutes |
| See what Terraform would change | `python infra/aws/stack.py plan` | 1 minute |
| Build or update everything and release | `python infra/aws/stack.py up` | 20 minutes the first time |
| The addresses, whether they answer, whether the database is awake | `python infra/aws/stack.py status` | seconds |
| Invite an administrator to the console | `python infra/aws/stack.py admin you@example.com` | seconds |
| Release a package without Terraform | `python infra/aws/deploy.py --package dist/ucp-lambda.zip` | 1 minute |
| The PF staging connection, from `.env` | `cd backend && uv run --env-file ../.env python ../infra/aws/secret_store.py agent-profiles` | seconds |
| A new key for visitors' sessions | `cd backend && uv run python ../infra/aws/secret_store.py session-keys` | seconds |
| A shared secret for a signed-in site | `cd backend && uv run python ../infra/aws/secret_store.py host-secret NAME` | seconds |
| The smoke suite | `cd backend && uv run python smoke.py "$(python ../infra/aws/deploy.py --url)" w_smoke` | 2 minutes |
| The bundle a customer installs from | `python infra/aws/bundle.py 1.0.0` | 2 minutes |
| Remove everything | `python infra/aws/stack.py teardown` | 15 minutes |

## A first build

1. An AWS administrator publishes the two policies (`iam/README.md`). Nothing can be built before this.
2. `python infra/aws/stack.py bootstrap`
3. `python infra/aws/stack.py up`. It makes the database, builds the rest with Terraform, and runs the migrations. Its last step, the PF check, finds no connection yet and says so.
4. Store the PF staging connection (the `agent-profiles` command above), then `python infra/aws/deploy.py` to publish the dev widgets against it and check the connection.
5. `python infra/aws/stack.py admin you@example.com`, and sign in at the console's address.
6. The smoke suite.

## How a release works

`deploy.py --package` uploads the zip to the code bucket and gives it to the three functions. Then, as jobs in the `ops` function: the database migrations, the dev widget file (`backend/deploy/widgets.dev.json`, which undoes console edits to the widgets it names), and the PF check. New requests run the new code as soon as each function has taken it; a request in progress finishes on the old.

The pipeline does not release yet. Until it does, release from the build machine. Adding that needs `github_subject_prefix` and `deploy_branches` in `environments/dev.tfvars.json`, the policies published again with `GitHubSignIn`, and a workflow that runs `package.py` then `deploy.py`.

## What it costs

Idle, a few dollars a month: five secrets, storage, and what CloudWatch keeps. In use: Lambda by the request and the second, the database at about US$0.06 an hour while it is awake (it pauses after five minutes with no connection), GuardDuty by the file scanned, Transcribe and Polly by the minute and the character, CloudFront by the request. `python infra/aws/stack.py status` shows whether the database is awake.

## Things to know

- **The first request after a quiet spell is slow.** The database takes about 15 seconds to resume, 30 or more after a day. CloudFront waits 60.
- **The database is not in Terraform.** `stack.py up` makes it with the AWS command line, because Terraform's provider cannot yet make one reached without a private network. Terraform reads it. `teardown` removes it.
- **A secret changed with `secret_store.py` takes effect at once.** The script starts every function afresh.
- **`up` sets the functions' descriptions back.** `secret_store.py` restarts functions by changing their description; the next `up` shows that as a change. It is harmless.
- **A place to try a widget made in the console.** The chat's own address shows a plain test page carrying the script tag of the widget named as `test_page_widget` in `environments/dev.tfvars.json`. The widget appears there once it is published (Go live) and names the chat's address among its sites. To try another widget, change the name and run `up`. Without the setting, as in production, the chat's address shows no page: it serves the loader, the chat and the API, not a site.
- **Logs.** `aws logs tail /ucp-dev-fn/gateway --since 10m --region us-east-1`. Each request's line carries its reference, the one a visitor's error message shows.

## Other environments, and customers

The same Terraform (`stack/`) and scripts build any environment, in any region and account:

- **Settings:** each environment has a settings file, `environments/NAME.tfvars.json`. `dev.tfvars.json` is this one, and `example.tfvars.json` is a customer's starting point. Every setting is described in `stack/variables.tf`.
- **Choosing one:** `stack.py` takes `--env NAME`, and the other scripts read `UCP_ENV=NAME`. Dev is the default.
- **Kept apart:** each environment has its own state bucket, backend settings (`environments/NAME.backend.hcl`) and Terraform working data (`environments/.terraform/NAME`).
- **Access:** `python infra/aws/stack.py --env NAME policies` writes the two access policies for it to `iam/out/`.

A customer's environment differs from dev in three ways: `protect_data` is on, so `teardown` stops at the database, the files and the sign-in pool; there is no widget file, so widgets are made only in the console; and there are no PF connections of the platform's own, so each organisation connects its agent in the console.

## Not in dev, by design

- **Our own domain names and certificates,** and a web application firewall: they come with production.
- **Budget alerts and notification topics,** since the deploying user may not create either.
- **Encryption with our own keys,** CloudFront's and the buckets' access logs, and tracing, which carry cost or need key permissions.

The misconfiguration scan (`trivy config`, in the pipeline) records each of these decisions where it applies, inline in the Terraform.
