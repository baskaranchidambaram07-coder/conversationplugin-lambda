"""Releases the product in one environment (M14-T5): dev unless UCP_ENV names another
(infra/aws/environments/NAME.tfvars.json). The pipeline runs it after building a package; stack.py up runs it once
Terraform has finished.

    python infra/aws/deploy.py [--package ZIP] [--by NAME] [--url | --console-url]

With --package, the zip (infra/aws/package.py) is uploaded and given to the three functions. Then, with the code now
in place: the database migrations, publishing the widget file if the environment has one (dev:
backend/deploy/widgets.dev.json) with --by recorded in the audit log, and the check of the platform's PF connections
if it has its own. Each is a one-off job in the ops function. Uses the AWS command line; prints no secret or account
number.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ENVIRONMENT = os.environ.get("UCP_ENV", "dev")
SETTINGS_FILE = Path(__file__).resolve().parent / "environments" / f"{ENVIRONMENT}.tfvars.json"
if not SETTINGS_FILE.exists():
    sys.exit(f"no settings for the environment {ENVIRONMENT}: {SETTINGS_FILE} (infra/aws/SETUP.md, step 1)")
SETTINGS = json.loads(SETTINGS_FILE.read_text())
NAME = SETTINGS["name"]
REGION = SETTINGS.get("region", "us-east-1")  # the default in stack/variables.tf
FUNCTIONS = [f"{NAME}-{part}" for part in ("gateway", "admin", "ops")]
OPS = f"{NAME}-ops"
PACKAGE_KEY = "ucp.zip"  # as infra/aws/stack/functions.tf names it


def aws(*args: str) -> dict:
    out = subprocess.run(
        ["aws", *args, "--region", REGION, "--output", "json"], check=True, text=True, capture_output=True
    ).stdout
    return json.loads(out) if out.strip() else {}


def late_settings() -> dict[str, str]:
    """What is known only once everything is built, such as the two public addresses (stack/secrets.tf)."""
    return json.loads(aws("secretsmanager", "get-secret-value", "--secret-id", f"{NAME}/settings")["SecretString"])


def job(what: str, module: str, *args: str, unless: str | None = None) -> str:
    """Runs one of the product's own commands in the ops function, as `python -m MODULE ARGS` would. The first one
    after a quiet spell waits for the database to resume. A failure that prints `unless` is passed over."""
    print(f"{what} ...", flush=True)
    with tempfile.TemporaryDirectory() as folder:
        reply = Path(folder) / "reply.json"
        invoked = aws(
            "lambda", "invoke", "--function-name", OPS, "--cli-binary-format", "raw-in-base64-out",
            "--cli-read-timeout", "330", "--payload", json.dumps({"module": module, "args": list(args)}), str(reply),
        )  # fmt: skip
        result = json.loads(reply.read_text(encoding="utf-8"))
    printed = result.get("output") or result.get("errorMessage") or ""
    for line in printed.strip().splitlines()[-40:]:
        print(f"  {line}")
    if (invoked.get("FunctionError") or result.get("exit") != 0) and not (unless and unless in printed):
        sys.exit(f"{what} failed")
    return printed


def code_bucket() -> str:
    """The bucket releases are uploaded to, found by its name: its last part is random (stack/functions.tf)."""
    named = aws("s3api", "list-buckets", "--query", f"Buckets[?starts_with(Name, '{NAME}-code-')].Name")
    if not named:
        sys.exit(f"no code bucket for {NAME}: build the environment first (python infra/aws/stack.py up)")
    return named[0]


def release(package: Path) -> None:
    """Uploads a package and gives it to the three functions, waiting until each runs it."""
    bucket = code_bucket()
    stored = aws("s3api", "put-object", "--bucket", bucket, "--key", PACKAGE_KEY, "--body", str(package))
    for function in FUNCTIONS:
        aws(
            "lambda", "update-function-code", "--function-name", function, "--s3-bucket", bucket,
            "--s3-key", PACKAGE_KEY, "--s3-object-version", stored["VersionId"],
        )  # fmt: skip
    for function in FUNCTIONS:
        subprocess.run(
            ["aws", "lambda", "wait", "function-updated-v2", "--function-name", function, "--region", REGION],
            check=True,
        )
    print(f"released {package.name} to {', '.join(FUNCTIONS)}")


def main(package: Path | None, by: str) -> None:
    if package:
        release(package)
    job("running database migrations", "ucp.migrate")
    if widget_file := SETTINGS.get("widget_file"):
        job(f"publishing the widgets in {widget_file}", "ucp.widgets", "seed", widget_file, "--by", by)
    if SETTINGS.get("pf_profiles_from_script"):  # the platform's own PF connections; elsewhere the console tests them
        none_yet = "no profiles in UCP_AGENT_PROFILES"  # a first build: store them, then release again
        if none_yet in job("checking the PF connections", "ucp.pf", "check", unless=none_yet):
            print(
                "  store them with infra/aws/secret_store.py agent-profiles (infra/aws/README.md), then release again"
            )
    url = late_settings()["UCP_PUBLIC_ORIGIN"]
    if output := os.environ.get("GITHUB_OUTPUT"):  # for the pipeline's smoke suite
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"url={url}\n")
    print(f"released at {url}")


if __name__ == "__main__":
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("--package", type=Path, help="the zip to release (infra/aws/package.py builds it)")
    arguments.add_argument("--by", default="deploy.py", help="who is releasing, for the audit log")
    arguments.add_argument("--url", action="store_true", help="print the chat's public address and do nothing else")
    arguments.add_argument("--console-url", action="store_true", help="print the console's public address")
    args = arguments.parse_args()
    if args.url or args.console_url:
        print(late_settings()["UCP_PUBLIC_ORIGIN" if args.url else "UCP_ADMIN_ORIGINS"])
    else:
        main(args.package, args.by)
