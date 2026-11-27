# Conversation Plugin on AWS Lambda: setup guide

The Conversation Plugin puts a chat assistant on your website with one script tag. Visitors' questions are answered by your Purple Fabric agent. This guide installs the whole service in your own AWS account: the chat's server, its database and an admin console where you set up your assistants. One script, `infra/aws/stack.py`, does every step.

This build runs on AWS Lambda. Nothing runs, and nothing is charged by the hour, while nobody is using it.

Plan on about an hour for a first install, most of it waiting for AWS.

## What gets built

| Part | AWS service | Notes |
|---|---|---|
| Two web addresses, for the chat and for the admin console | Amazon CloudFront | HTTPS on addresses AWS provides, such as `https://d1234abcd.cloudfront.net` |
| The chat's server, the admin API and one-off jobs | AWS Lambda | Three functions from one package. Only CloudFront can call the first two, and only for these two addresses |
| Database | Amazon Aurora PostgreSQL Serverless | Pauses when nobody is connected and resumes on the next request. Sign-in is by short-lived IAM tokens only; it has no password |
| Attached files | Amazon S3 | Private and encrypted. Each file is scanned by Amazon GuardDuty Malware Protection before it is kept |
| Voice | Amazon Transcribe and Amazon Polly | Only for assistants with voice switched on, and only in your region |
| Secrets | AWS Secrets Manager | Under `NAME/`, where NAME is the name you choose in step 1 |
| Administrators' sign-in | Amazon Cognito | By invitation only, with an authenticator app required |
| Logs and alarms | Amazon CloudWatch | 14 days of logs, plus alarms for failing and turned-away requests |

There is no network to manage, no load balancer and no server. Every resource's name starts with the name you choose, and every resource carries the tags `project=ucp` and `environment=<yours>`.

## Before you start

- **An AWS account and a region,** for example `eu-west-2` (London).
- **Someone with IAM administrator rights,** once, for step 2.
- **A computer** with:
  - Python 3.11 or later;
  - the AWS command line, version 2.34 or later, signed in to the account;
  - Terraform 1.11 or later.

  The functions' package comes ready-built in `dist/ucp-lambda.zip`. Docker isn't needed. (Installing from the source repository instead also needs Node.js 24 and `uv`, to build the package.)
- **Your Purple Fabric agent's connection details,** which you enter in the admin console in step 6. They are stored encrypted in the database and never reach a visitor's browser.
- **The first administrator's email address,** and an authenticator app on their phone.

Run every command from the folder this guide is in. The examples use an environment called `prod`.

## 1. Choose your settings

Copy `infra/aws/environments/example.tfvars.json` to `infra/aws/environments/prod.tfvars.json`, and edit it:

| Setting | What it is | Example |
|---|---|---|
| `name` | The start of every resource's name: 4 to 20 lower-case letters, digits and hyphens, starting with a letter. It can't change once built | `ucp-prod` |
| `environment` | The `environment` tag on every resource. The access policies check it | `prod` |
| `region` | Where everything is built | `eu-west-2` |
| `gateway_memory` | The chat function's memory in MB. Its speed follows it | `1536` |
| `database_max_capacity` | The most the database may grow to, in Aurora capacity units (one is about 2 GB of memory) | `4` |
| `database_pause_seconds` | How long the database stays up with nobody connected before it pauses | `300` |
| `protect_data` | The database, the files and the administrators' sign-in pool refuse to be deleted | `true` |

Every command below takes `--env prod`, the name of this file without `.tfvars.json`.

## 2. Give access to the person or machine that installs (AWS administrator, once)

Write the two access policies for your settings:

```
python infra/aws/stack.py --env prod policies
```

This writes `infra/aws/iam/out/ucp-prod-boundary.json` and `infra/aws/iam/out/ucp-prod-deployer.json`:

- **The deployer policy** lets the installing identity create and change only resources whose names start with your `name`, in your region.
- **The boundary policy** is a ceiling on every role the installation creates. The installation can't create a role without it.

An AWS administrator then creates both as **managed policies**, not inline policies. Their names must be exactly as shown. The deployer policy goes to the IAM user or role that will run the commands:

```
aws iam create-policy --policy-name ucp-prod-boundary --policy-document file://infra/aws/iam/out/ucp-prod-boundary.json
aws iam create-policy --policy-name ucp-prod-deployer --policy-document file://infra/aws/iam/out/ucp-prod-deployer.json
aws iam attach-user-policy --user-name <the installing user> --policy-arn arn:aws:iam::<account-id>:policy/ucp-prod-deployer
```

For a role, use `aws iam attach-role-policy --role-name <role>` instead of the last line.

If an administrator runs the installation themselves, the deployer policy isn't needed, but the boundary policy is: every role the installation makes refers to it by name.

## 3. Create the bucket for Terraform's state

```
python infra/aws/stack.py --env prod bootstrap
```

It takes about a minute. It creates an encrypted, versioned, private bucket named `ucp-prod-tfstate-…` for Terraform's record of what it built. It also writes two files beside your settings, `prod.backend.hcl` and `prod.bootstrap.tfstate`.

**Keep the whole `infra/aws/environments` folder.** Every later command needs it, including upgrades.

## 4. Build and start

```
python infra/aws/stack.py --env prod up
```

It makes the database, builds everything else from the package and prepares the database's tables. The first run takes about twenty minutes. When it finishes, it prints two addresses:

- **`chat at https://….cloudfront.net`:** the chat's address. The script tag on your pages loads from here.
- **`console at https://….cloudfront.net`:** the admin console.

Check that both answer:

```
python infra/aws/stack.py --env prod status
```

Both should say `answering (200)`. On a first install CloudFront can take up to 15 minutes to reach every location. If either says `not answering`, wait and try again.

## 5. Invite the first administrator

```
python infra/aws/stack.py --env prod admin you@example.com
```

This does two things:

- **It adds them to the sign-in pool.** Cognito emails them a temporary password, valid for 3 days, from `no-reply@verificationemail.com`; check spam if it doesn't arrive.
- **It makes them a platform administrator,** who can see and change every organisation.

At the console's address they sign in, choose a password, and set up their authenticator app. The password needs at least 14 characters, with upper and lower case, a digit and a symbol.

Invite more platform administrators the same way. Narrower roles, an organisation's administrator or a read-only viewer, are given through the admin API for now.

## 6. Set up your first assistant

In the admin console, create an organisation, then a widget, and follow its steps to go live: connect your Purple Fabric agent, choose who may chat, set the look, name the sites that may show the chat and put its script tag on them, then publish. **The chat appears on a page only once its widget has been published.** Each publish is a version you can compare with another and roll back to.

To check a page while testing, add `data-debug` to the script tag. The browser's console then lists each step. Take it out before the page goes live.

## Everyday operation

| Task | How |
|---|---|
| What answers, and whether the database is awake | `python infra/aws/stack.py --env prod status` |
| Logs | CloudWatch log groups `/ucp-prod/gateway` (the chat), `/ucp-prod/admin` (the console) and `/ucp-prod/ops` (one-off jobs) |
| Alarms | `ucp-prod-gateway-errors` and `ucp-prod-admin-errors` (more than 5 failed requests in 5 minutes), and `ucp-prod-gateway-throttled` (requests turned away because too many functions were running). To be notified, an administrator adds an SNS action to each |
| Restore the database | Automatic backups allow a restore to any moment in the last 7 days: in the RDS console, choose **Restore to point in time** |
| Rotate the key that signs visitors' sessions | Set `UCP_ENV=prod` (PowerShell: `$env:UCP_ENV="prod"`), then `python infra/aws/secret_store.py session-keys`. Sessions in progress keep working |

There is nothing to switch off overnight: with no visitors, nothing runs.

## What visitors and administrators will notice

- **The first request after a quiet spell is slow.** The database pauses after `database_pause_seconds` with nobody connected, and takes about 15 seconds to resume, or 30 and more after a day. The chat shows that it is starting. To trade cost for speed, raise `database_pause_seconds` (up to a day).
- **An attached file is checked before it is kept.** The scan usually takes a few seconds. The chat shows that the file is being checked.
- **Voice goes from the visitor's browser straight to Amazon Transcribe,** through a link the chat's server signs for one utterance. No audio passes through or is kept by the service.

## Upgrading to a new version

1. Unpack the new version next to the old one.
2. Copy your `infra/aws/environments` folder from the old one into the new one. It holds your settings and the state bucket's details.
3. If the new version's notes mention changed access policies, run `policies` again. An administrator then publishes each file as a new version of its policy:

   ```
   aws iam create-policy-version --policy-arn arn:aws:iam::<account-id>:policy/ucp-prod-deployer --policy-document file://infra/aws/iam/out/ucp-prod-deployer.json --set-as-default
   ```

4. Optionally preview the changes with `python infra/aws/stack.py --env prod plan`. Then run `python infra/aws/stack.py --env prod up`.

New requests run the new version as soon as each function has it. An answer in progress finishes on the old one.

## Removing everything

1. **Take a snapshot if you want to keep the data.** `teardown` deletes the database and its automatic backups. In the RDS console, choose **Actions**, then **Take snapshot**. Copy any attached files you need from the files' bucket.
2. **If `protect_data` is `true`:** set it to `false` in your settings, then run `python infra/aws/stack.py --env prod up` to apply it.
3. **Run `python infra/aws/stack.py --env prod teardown`.** It removes everything except the state bucket.
4. **Clean up what remains:** empty and delete the `ucp-prod-tfstate-…` bucket in the S3 console. An administrator deletes the two policies.

## What it costs

Rough figures from AWS list prices for `us-east-1`. Other regions cost a little more. Check them with the AWS Pricing Calculator before you rely on them.

| Part | When nobody uses it | In use |
|---|---|---|
| Functions (Lambda) | nothing | About US$0.40 for 1,000 answers of 20 seconds each, at 1.5 GB |
| Database (Aurora Serverless) | Storage only: about US$0.10 a GB a month | About US$0.06 for each hour it is awake at its smallest, more as it grows |
| Attached files (S3 and GuardDuty) | Storage: about US$0.02 a GB a month | About US$0.09 a GB scanned, plus US$0.22 for 1,000 files |
| Voice (Transcribe and Polly) | nothing | By the minute heard and the character read |
| Secrets, logs, alarms | About US$3 to 5 a month | The same |
| CloudFront and data transfer | nothing | Depends on traffic; small for text chat |
| Cognito, for a few administrators | Expected to be free | The same |
| **Altogether** | **about US$5 a month** | **in proportion to use** |

A site with a steady trickle of chats all day keeps the database awake all day: about US$45 a month for the database at its smallest. If that is your case and cost matters more than the pause, the container build of this product, with a small always-on database, may cost less.

## Security in brief

- **Purple Fabric stays private.** Nothing about it reaches a visitor's browser: no address, identifier, token or raw error. Connection credentials are sealed in the database with a key kept in Secrets Manager.
- **Only CloudFront can call the functions.** Each function's own address takes only requests signed by AWS, and CloudFront signs them for these two distributions alone.
- **The database has no password.** Each function signs in with a 15-minute token made from its own role. The database is reached over Aurora's internet access gateway, with TLS, and takes no other kind of sign-in.
- **No file is read before it is scanned.** The files' bucket refuses every reader but the scan until a file is tagged clean, and a file that isn't clean is deleted.
- **A visitor's browser reaches two AWS services directly,** each through a link signed for one use: S3, to send a file, and Transcribe, to speak. Neither link gives access to anything else.
- **Administrators are invited, never signed up.** They need an authenticator app, and their console sessions end after an hour.
- **Not included in this version:**
  - your own domain names (the addresses are CloudFront's);
  - a web application firewall;
  - encryption with your own KMS keys (the database's key in particular is AWS's own, and cannot be changed for this kind of database);
  - a choice of the database's engine version (it is Aurora's default when the database is made).

## If something goes wrong

| What you see | What to do |
|---|---|
| `no state bucket for prod yet` | Run `bootstrap` (step 3). After an upgrade, copy the `environments` folder across too |
| `AccessDenied` from Terraform or AWS | The deployer policy isn't attached, or your settings' `name`, `region` or `environment` differ from those the policies were written for. Run `policies` again, and have an administrator publish the files |
| `aws: error: … --with-express-configuration` | The AWS command line is too old to make the database. Update it to 2.34 or later |
| The chat doesn't appear on a page | Add `data-debug` to the script tag and read the browser's console. Usually the widget hasn't been published, or the page's address isn't among the widget's sites |
| The first message of the day fails | The database took longer than a minute to resume. Send it again. If it happens often, raise `database_pause_seconds` |
| The first administrator's temporary password expired | `aws cognito-idp admin-create-user --user-pool-id <pool id> --username you@example.com --message-action RESEND --region <region>`. The pool's ID is in the Cognito console, under the pool `ucp-prod-admins` |

When asking for help, send the output of `status` and of the command that failed. None of the commands prints a secret or your account number.
