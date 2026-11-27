# Conversation Plugin, the Lambda build

An embeddable chat assistant that any website adds with one script tag, powered by a Purple Fabric (PF) agent. The backend is Python (FastAPI), the chat is React inside a hosted iframe, and the loader on the customer's page is plain TypeScript.

This repository is the product as it was at `v1.1.0` in the `conversationplugin` repository, rebuilt to run on AWS Lambda so that nothing is charged by the hour while nobody uses it. The container build stays in the other repository. The College pages and the language sample sites are not here.

## Read before working

- `docs/lambda-plan.md`: what differs from the container build and why (decisions L1 to L7), what changed for the browser, the known limits, and the progress checklist. Tick its section 7 as steps land.
- `docs/module-breakdown.md`: requirements R1 to R13, decisions D1 to D16, and modules M0 to M15, as written for the container build. Where it and the Lambda plan differ, the plan is right for this repository.
- `docs/tech-stack.md`: every tool with its version and state, and the commands to run.
- `docs/pf-capability-sheet.md`: how the PF conversation API really behaves. Read it before touching anything that talks to PF.
- `docs/government-readiness.md`: what UK customers require.
- `infra/aws/README.md`: running the development environment.

## How to work

- Use the ponytail skill at level full for all code: the smallest change that fully solves the task.
- Load the impeccable skill before designing or changing any user interface (loader, chat, admin console). The interface must not look machine-made.
- The chat and the launcher follow the PF design language (PFDL), Intellect's design system; `DESIGN.md` records how. The console is designed more freely, with PFDL as a guide: `DESIGN.md` and `.impeccable/surfaces/web-console.md` record its direction.
- Every change ships with its tests. A task is finished only when its tests pass on the build machine and in the GitHub pipeline.
- A hook in `.claude/settings.json` runs the publish scan before every push and blocks the push if the scan finds anything.

## Branches

Work goes to `develop`. A larger piece of work is done on a `feature/topic` branch and merged into `develop` when its tests pass. `main` takes released code only, with the user's word.

## Rules

- **The repository is public.** Run `python scripts/scan-tracked-files.py` before every push, and look at its last line: never pipe its output into something that hides its result. Never commit `.env`, anything under `.tools/` or `spikes/pf_capture_out/`, PF identifiers, or AWS account numbers.
- **Nothing about PF reaches the browser (R13).** No PF address, workspace, agent or conversation ID, token or raw error. Build every payload sent to the browser from an allow-list.
- **Two AWS addresses do reach the browser, by design:** the bucket a file is uploaded to and the speech service's socket, each through a link signed for one use (`docs/lambda-plan.md`, section 3). Nothing else of AWS does.
- **Everything stays inside the project folder.** Local tools, the local database and the test browsers live in `.tools/`, this repository's own or, on the build machine, the one in the folder it sits inside. Do not create folders elsewhere on the machine.
- **Never read or print `.env`.** Scripts load it themselves.
- **AWS development resources** are in `us-east-1`, are named `ucp-dev-fn-*`, and every role carries the `ucp-dev-fn-boundary` permissions boundary.
- **No Docker anywhere.** The functions' package is built by `infra/aws/package.py` from ready-built wheels.

## Most used commands

Run from the repository root in Git Bash. The full list is in `docs/tech-stack.md`.

| Task | Command |
|---|---|
| Backend lint | `cd backend && uv run ruff check . ../infra && uv run ruff format --check . ../infra` |
| Backend tests | `cd backend && bash ../scripts/with-localdb.sh uv run --env-file ../.env pytest` |
| Web checks | `npm run typecheck && npm test && npm run build` |
| Browser tests | `npm run build && npm run e2e` |
| The functions' package | `python infra/aws/package.py` |
| Publish scan | `python scripts/scan-tracked-files.py` |
