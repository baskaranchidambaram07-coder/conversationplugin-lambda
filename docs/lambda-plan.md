# The Lambda build: plan and progress

This repository is the Conversation Plugin as tagged `v1.1.0` in the `conversationplugin` repository, rebuilt so that
nothing runs, and nothing is charged by the hour, while nobody is using it. The container build in the other
repository stays as it is. This document is the plan, the decisions behind it and the state of the work. Section 7 is
the checklist; it is updated as each step lands.

Decided with the product owner on 27 November 2026:

- **Classic AWS Lambda,** which is generally available in every region. The newer Lambda Web Functions suit a web
  application better, but their Python runtime is still a preview and they are not offered in London. The app stays
  an ordinary ASGI application, so moving to them later is a change to the infrastructure code, not to the product.
- **Voice goes straight to Amazon Transcribe** from the visitor's browser, through a short-lived link the gateway
  signs. Lambda cannot hold a WebSocket open.
- **The console is redesigned freely,** with the Purple Fabric design language as a guide and not a rule: a fluid
  layout, a stronger look, and the Sites step merged into the step before Go live. It offers one image, the
  assistant's picture: the logo address filled the same place in the chat and showed only without a picture, so the
  console no longer sets one, and clears one stored before when it saves the widget.
- **The College pages and the language sample sites are left out.** Every product function stays.

## 1. What runs where

| Part | Container build | Lambda build |
|---|---|---|
| Chat's server | Fargate task, always on | Lambda function `gateway`, behind CloudFront |
| Admin API and console | second container in the task | Lambda function `admin`, behind its own CloudFront address |
| One-off jobs (migrations, first administrator, PF check) | one-off Fargate tasks | Lambda function `ops`, invoked by the scripts |
| Load balancer, public IPv4 addresses, VPC | yes | none |
| Database | RDS PostgreSQL 17, always on | Aurora PostgreSQL Serverless, paused when idle |
| Attached files | PostgreSQL | S3 |
| Malware scan | ClamAV container | GuardDuty Malware Protection for S3 |
| Voice listening | WebSocket through the gateway | browser to Transcribe, link signed by the gateway |
| Voice speaking | Polly, in the answer stream | the same |
| Usage limits, circuit breaker | in the gateway's memory | PostgreSQL |
| Administrators' sign-in | Cognito | the same |

Idle, the Lambda build costs what its storage and secrets cost: a few dollars a month. In use, it is charged per
request, per second of work and per second the database is awake.

## 2. Decisions and their reasons

**L1. The app runs unchanged as a web server inside the function.** The AWS Lambda Web Adapter (an extension, shipped
as a layer we build from its published binary) starts `uvicorn` in the function and passes each request to it,
streaming the response. Function URLs in `RESPONSE_STREAM` mode carry the answer stream. One instance serves one
request at a time, so everything that used to be counted in memory moves to the database (L5).

**L2. Only CloudFront can call the functions.** Each function URL takes AWS IAM authentication, and CloudFront signs
every request with an origin access control. Two consequences, both handled at the edge of the app:

- CloudFront replaces the `Authorization` header with its own signature. A CloudFront Function copies the visitor's
  header to `x-ucp-authorization` first, and the Lambda entry (`ucp/aws_lambda.py`) puts it back. The same function
  writes the visitor's address to `x-ucp-viewer-address`.
- A request with a body must carry its SHA-256 in `x-amz-content-sha256`. The chat and the console add it in their
  one request function; `backend/journey.py` adds it for the smoke suite.

**L3. Aurora PostgreSQL Serverless with the internet access gateway.** The database scales to zero and resumes on the
first connection, in about 15 seconds (30 or more after a day asleep). A function behind a function URL cannot be in
a VPC and still stream, so the database is reached over Aurora's internet access gateway: the PostgreSQL protocol
over TLS, signed in with a 15-minute IAM token and never a password. The app keeps `asyncpg` and every SQL feature it
uses. Connections are closed at the end of each request, because an open connection keeps the database awake.

- The Terraform AWS provider (6.73) cannot yet create such a cluster, so `infra/aws/stack.py` creates it with the AWS
  command line and Terraform reads it as a data source.
- Rejected: the RDS Data API (64 KB a row and 1 MiB a response, and it needs a driver of our own), Aurora DSQL (no
  triggers, foreign keys or savepoints, all of which the schema uses), and a NAT gateway (charged by the hour).

**L4. Files go to S3, and GuardDuty scans them there.** A request to a function carries at most 6 MB, and a file may
be 10 MB, so the browser uploads straight to S3 through a link the gateway signs. GuardDuty Malware Protection scans
each new object and tags it; a file is kept only once its tag says it is clean. It fails closed, as ClamAV did.

**L5. Shared counts live in PostgreSQL.** One table, `counters`, holds the per-minute limits, the circuit breaker's
state and the voice links issued. Running turns for a tenant are counted from the `messages` table itself.

**L6. Secrets are read when a function starts.** Lambda cannot inject Secrets Manager values as the container
platform did, so the entry reads them once per instance and sets the same `UCP_*` variables the app already reads.

**L7. No Docker anywhere.** `infra/aws/package.py` builds the function's zip on any machine: the web build, then
`uv pip install --target` with ready-built Linux ARM wheels.

## 3. What changes for the browser

### 3.1 Attachments

| Step | Request | Answer |
|---|---|---|
| 1 | `POST /v1/conversations/{id}/uploads` with `{"name", "size"}` | `201 {"id", "url", "expires_in"}` |
| 2 | `PUT {url}` with the file as the body, from the browser to S3 | `200` |
| 3 | `POST /v1/conversations/{id}/files` with `{"upload": id, "name"}` | `201` a `FileBlock`, as before |

- Step 1 refuses what the old upload refused before reading a byte: attachments off, too many a minute, a name whose
  extension is not allowed, an empty file or one over 10 MB (`invalid_request`), a conversation that is not the
  visitor's (`not_found`).
- Step 3 reads the object, checks that its bytes match its extension (`invalid_request`), and waits up to 20 seconds
  for the scan's verdict. Clean: the file is kept. Malware, or a file the scanner cannot read: `unsafe_file`.
  No verdict yet, or the scan failed: `assistant_unavailable`, retryable, with `retry_after`. The chat repeats step 3
  alone for up to two minutes and shows that the file is being checked.
- Step 3 is safe to repeat: a file already kept is returned again.
- Download (`GET /v1/conversations/{id}/files/{file_id}`) is unchanged.
- The chat page's policy gains the bucket's address in `connect-src`.

### 3.2 Voice

| Step | Request | Answer |
|---|---|---|
| 1 | `POST /v1/voice/listen` with `{"language"}` | `200 {"url", "expires_in"}` |
| 2 | WebSocket to `url` (Amazon Transcribe): audio out, transcript events in, in AWS's event-stream frames | |

- Step 1 makes every check the socket made: voice on, the language offered, the visitor's consent for the service,
  utterances a minute for the visitor, listeners a minute for the tenant.
- The link is good for 60 seconds and fixes the language, the encoding (16 kHz PCM) and the sample rate, so a browser
  cannot change them. It names Amazon Transcribe and carries a temporary key that can do nothing else. Nothing about
  Purple Fabric is in it (R13 holds).
- The browser frames the audio and reads the events itself (`web/widget/src/voice/eventstream.ts`). What the visitor
  sees does not change: words as they speak, the same end-of-speech rule, the same errors.
- The gateway can no longer end a stream that runs too long. The browser stops at 60 seconds as before; a client that
  ignores this is bounded by the link limits above and by Transcribe's own quota of streams.
- The `/v1/voice` WebSocket is removed. `POST /v1/voice/consent` is unchanged, and so is the spoken answer.
- The chat page's policy gains `wss://transcribestreaming.REGION.amazonaws.com:8443` in `connect-src`.

### 3.3 Every request with a body

`x-amz-content-sha256: <hex SHA-256 of the body>` (L2). Harmless anywhere else, so it is sent always.

## 4. Settings

| Setting | Change |
|---|---|
| `UCP_DATABASE_URL` | No password in it on AWS. With `UCP_DATABASE_IAM=1` each connection signs in with an IAM token |
| `UCP_REGION` | New: the deployment's region, for the database token, S3 and speech. `UCP_SPEECH_REGION` is gone |
| `UCP_FILES_BUCKET` | New: the bucket for attached files. Unset: attachments are refused |
| `UCP_FILES_ENDPOINT` | New, for tests and local development: the stand-in for S3 (`backend/fakes3.py`) |
| `UCP_LISTEN_ENDPOINT` | New, for tests and local development: the stand-in for Transcribe's socket |
| `UCP_SECRETS_FROM` | New, on Lambda: the prefix of the Secrets Manager names read at start (L6) |
| `UCP_CLAMD_ADDRESS` | Gone, with ClamAV |

## 5. Known limits, to be measured on AWS

- **First request after a pause.** It waits for the database: about 15 seconds, more after a day. CloudFront's wait
  for the function is set to 60 seconds to cover it.
- **Whether stray connection attempts wake the database.** AWS's guide says an attempt without valid credentials
  resumes a paused instance. Whether the internet access gateway turns those away first is not documented. To be
  watched on dev through the database's capacity metric.
- **The scan's speed.** GuardDuty states no figure. The chat waits up to two minutes.
- **PF sign-in is per instance.** Each new instance signs in to PF once. Shared sign-in is a later step if PF minds.
- **The database's engine version** is Aurora's default when the cluster is made; it cannot be chosen with this kind
  of cluster. The tests run on PostgreSQL 17.
- **An answer the visitor walks away from** still finishes and is stored: a function keeps running after its caller
  has gone.

## 5a. What the first build on AWS showed (27 November 2026)

Proved on dev, `ucp-dev-fn` in `us-east-1`:

- **The whole path works.** CloudFront signs each request to a function; answers stream from PF staging; the database is reached over the internet access gateway with IAM tokens; the smoke suite passes all 18 steps.
- **The real scan works.** GuardDuty refused the test virus hidden in a Word document and passed a clean file, and the bucket's policy let the server read only the clean one.
- **A browser can send a file to the bucket and speak to Transcribe.** A PDF attached in Chromium went to S3, was checked, and the agent read it; a spoken question was heard word for word through the signed link.
- **Nothing of PF reaches the browser** in a real conversation (the leak search, `e2e/staging/leak.spec.ts`).

What it took, beyond what was written before the build:

- A database made with express configuration takes no name for a first database, so the app uses the engine's own, `postgres`.
- The driver's `verify-full` looks for a certificate file of its own; the database's certificate is checked against the machine's trusted authorities instead (`ucp/database.py`).
- Lambda adds its trace ID to every reply, a 24-character ID of the shape the leak search looks for. CloudFront now removes it.

Still to be measured: how long the scan takes on a busy day, whether the database pauses as expected under real use (section 5), and voice on phones and real microphones.

## 6. What the product owner must do

1. ~~Publish two IAM policies and attach the deployer to the deploying user.~~ Done on 27 November 2026.
2. **Look at the redesigned console** and say what to change. It is built and on the development environment; its direction was chosen without the owner seeing alternatives, so this look is the review.

## 7. Progress

- [x] Repository made from `v1.1.0`, on `develop`
- [x] This plan
- [x] Demonstration material removed (College pages, language sites, their tests)
- [x] Backend: AWS helper (credentials, signing), database sign-in by IAM token
- [x] Backend: shared limits, breaker and running turns in PostgreSQL (migration 0013)
- [x] Backend: files in S3, verdict from the scan's tag, the two-step upload, ClamAV removed
- [x] Backend: voice link; the voice socket removed
- [x] Backend: Lambda entry (secrets, headers, connections), `ops` function
- [x] Chat: upload in three steps, voice straight to Transcribe, body hash
- [x] Console: redesign (a board line that says what is live; five stops, with Sites and install together before Go live)
- [x] Infrastructure: Terraform, IAM policies, packaging, scripts
- [x] Pipeline: eight jobs on every change, all passing; its own release to dev is a later step (`infra/aws/README.md`)
- [x] Guides: setup, tech stack, costs, threat model, voice
- [x] Pushed to GitHub, pipeline green
- [x] Built on AWS dev on 27 November 2026; smoke suite passing all 18 steps; attachments and voice checked in a browser
