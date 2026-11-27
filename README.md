# Conversation Plugin

An embeddable chat assistant that any website can add with one script tag, in under 60 minutes.

This repository is the build that runs on AWS Lambda: nothing runs, and nothing is charged by the hour, while nobody is using it. It was made from version 1.1.0 of the container build, which lives in the `conversationplugin` repository. `docs/lambda-plan.md` says what differs and why.

## Documents

- `docs/lambda-plan.md`: the Lambda build's design, its decisions, what changed for the browser, and its progress
- `infra/aws/SETUP.md`: installing it in an AWS account
- `infra/aws/README.md`: running the development environment
- `docs/module-breakdown.md`: requirements, design decisions, and modules M0 to M15 with their tasks and tests
- `docs/pf-capability-sheet.md`: observed behaviour of the agent platform's conversation API
- `docs/government-readiness.md`: what UK public-sector and regulated customers require
- `docs/tech-stack.md`: the technology and infrastructure stack, its state, and the commands to run it
- `docs/threat-model.md`: what we protect, from whom, and which control and test answers each threat
- `docs/supported-browsers.md`: the browsers, devices and conditions the widget supports, and how each is tested
- `infra/aws/iam/`: the AWS policies for the development environment

## Branches

| Branch | Purpose |
|---|---|
| `main` | Released code only. |
| `develop` | Where work lands and is tested. |
| `feature/topic` | A larger piece of work, merged into `develop` when its tests pass. |
