"""One environment of the Conversation Plugin on AWS Lambda, built and run from the code (docs/lambda-plan.md).

    python infra/aws/stack.py [--env NAME] COMMAND

NAME picks the settings file infra/aws/environments/NAME.tfvars.json (dev when left out; UCP_ENV also sets it).

    policies      the two access policies for this environment, written to infra/aws/iam/out/ for an AWS
                  administrator to publish (infra/aws/SETUP.md)
    bootstrap     once: the bucket for Terraform's state, then Terraform's set-up
    package       build the functions' package, dist/ucp-lambda.zip (infra/aws/package.py)
    plan          what Terraform would change
    up            build or update everything and release: the database if there is none yet, Terraform, then the
                  database migrations (about 20 minutes the first time, a few after). Builds the package first,
                  unless --keep-package is given or this is a bundle, which carries it ready-built
    status        the addresses, whether they answer, and whether the database is awake
    admin EMAIL   invite an administrator to the admin console (infra/aws/console_admin.py)
    teardown      everything removed but Terraform's state bucket (and, in dev, GitHub's sign-in, which the deploying
                  user may create but not delete; up adopts it again). It stops at the database, the files and the
                  sign-in pool while protect_data is true

Nothing runs between requests, so there is nothing to put to sleep: the database pauses by itself when no one is
connected. Run from the repository's (or the bundle's) root with the AWS command line signed in as the deploying
identity. Terraform comes from .tools/terraform when present, else from the PATH. Nothing here prints a secret.
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STACK = HERE / "stack"
# Tools kept in the project folder: this repository's own, or the one it sits inside on the build machine.
TOOLS = next((folder for folder in (ROOT / ".tools", ROOT.parent / ".tools") if folder.exists()), ROOT / ".tools")
LOCAL = TOOLS / "terraform" / ("terraform.exe" if os.name == "nt" else "terraform")
TERRAFORM = str(LOCAL) if LOCAL.exists() else "terraform"

COMMANDS = ["policies", "bootstrap", "package", "plan", "up", "status", "admin", "teardown"]
arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
arguments.add_argument("--env", default=os.environ.get("UCP_ENV", "dev"), help="the environment's settings file name")
arguments.add_argument("command", choices=COMMANDS)
arguments.add_argument("email", nargs="?", help="admin: their email address, which is also their user name")
arguments.add_argument("--label", help="admin: how other administrators know them (their email when left out)")
arguments.add_argument("--pool-only", action="store_true", help="admin: only add them to the pool, print their ID")
arguments.add_argument("--keep-package", action="store_true", help="up, plan: use dist/ucp-lambda.zip as it is")
ARGS = arguments.parse_args()
os.environ["UCP_ENV"] = ARGS.env  # read by deploy.py, and by the scripts run from here

from deploy import ENVIRONMENT, NAME, REGION, SETTINGS  # noqa: E402

ENVIRONMENTS = HERE / "environments"
PACKAGE = ROOT / "dist" / "ucp-lambda.zip"
VARS = [f"-var-file={ENVIRONMENTS / f'{ENVIRONMENT}.tfvars.json'}", f"-var=package={PACKAGE.as_posix()}"]
BACKEND = ENVIRONMENTS / f"{ENVIRONMENT}.backend.hcl"
DATABASE = f"{NAME}-database"
GITHUB = "aws_iam_openid_connect_provider.github[0]"
PROTECTED = SETTINGS.get("protect_data", True)
SOURCE = "ucp-dev-fn"  # the name the policies in iam/ are written for


def terraform(folder: Path, *args: str, data: str = ENVIRONMENT, capture: bool = False) -> str:
    """Each environment keeps Terraform's working data apart, so several can be run from one copy."""
    env = {**os.environ, "TF_DATA_DIR": str(ENVIRONMENTS / ".terraform" / data), "TF_IN_AUTOMATION": "1"}
    if TOOLS.exists():
        (TOOLS / "terraform-plugins").mkdir(exist_ok=True)
        env["TF_PLUGIN_CACHE_DIR"] = str(TOOLS / "terraform-plugins")
    result = subprocess.run(
        [TERRAFORM, f"-chdir={folder}", *args], env=env, check=True, text=True, capture_output=capture
    )
    return result.stdout if capture else ""


def stack(*args: str, capture: bool = False) -> str:
    if not (ENVIRONMENTS / ".terraform" / ENVIRONMENT / "terraform.tfstate").exists():
        if not BACKEND.exists():
            sys.exit(f"no state bucket for {ENVIRONMENT} yet: python infra/aws/stack.py --env {ENVIRONMENT} bootstrap")
        terraform(STACK, "init", "-input=false", "-reconfigure", f"-backend-config={BACKEND}")
    return terraform(STACK, *args, capture=capture)


def aws(*args: str) -> str:
    return subprocess.run(["aws", *args, "--region", REGION], check=True, text=True, capture_output=True).stdout.strip()


def policies() -> None:
    """The development environment's two policies (iam/), rewritten for this environment's name, region and tag."""
    out = HERE / "iam" / "out"
    out.mkdir(exist_ok=True)
    tag = SETTINGS.get("environment", "prod")
    dropped = {"InspectOwnAccess"} | (set() if SETTINGS.get("github_subject_prefix") else {"GitHubSignIn"})
    for kind in ("boundary", "deployer"):
        text = (HERE / "iam" / f"{SOURCE}-{kind}.json").read_text(encoding="utf-8")
        text = text.replace(SOURCE, NAME).replace("us-east-1", REGION)
        policy = json.loads(text.replace('environment": "dev"', f'environment": "{tag}"'))
        policy["Statement"] = [s for s in policy["Statement"] if s.get("Sid") not in dropped]
        size = len(json.dumps(policy, separators=(",", ":")))  # IAM counts the policy without its spaces
        if size > 6144:
            sys.exit(f"{kind}: {size} characters, over IAM's limit of 6,144: choose a shorter name")
        path = out / f"{NAME}-{kind}.json"
        path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
        print(f"{path.relative_to(ROOT)}: the policy {NAME}-{kind} ({size} of 6,144 characters)")


def bootstrap() -> None:
    folder = HERE / "bootstrap"
    state = f"-state={ENVIRONMENTS / f'{ENVIRONMENT}.bootstrap.tfstate'}"
    tag = SETTINGS.get("environment", "prod")
    names = [f"-var=name={NAME}", f"-var=region={REGION}", f"-var=environment={tag}"]
    terraform(folder, "init", "-input=false", data="bootstrap")
    terraform(folder, "apply", "-input=false", "-auto-approve", state, *names, data="bootstrap")
    bucket = terraform(folder, "output", state, "-raw", "bucket", data="bootstrap", capture=True).strip()
    BACKEND.write_text(
        f'bucket       = "{bucket}"\nkey          = "{ENVIRONMENT}/terraform.tfstate"\nregion       = "{REGION}"\n'
        "encrypt      = true\nuse_lockfile = true\n",
        encoding="utf-8",
    )
    terraform(STACK, "init", "-input=false", "-reconfigure", f"-backend-config={BACKEND}")
    print(f"state bucket ready; Terraform set up for {ENVIRONMENT}")


def package() -> None:
    """Builds the functions' package, unless it is to be kept as it is: asked for, or this is a customer's bundle,
    which carries the package ready-built and none of the source to build it from."""
    if PACKAGE.exists() and (ARGS.keep_package or not (ROOT / "backend").exists()):
        return
    subprocess.run([sys.executable, str(HERE / "package.py")], check=True)


def database() -> dict | None:
    try:
        found = aws("rds", "describe-db-clusters", "--db-cluster-identifier", DATABASE, "--output", "json")
    except subprocess.CalledProcessError:
        return None
    return json.loads(found)["DBClusters"][0]


def make_database() -> None:
    """The database, if there is none yet: Aurora PostgreSQL Serverless reached over Aurora's internet access
    gateway with IAM sign-in, which pauses when idle (docs/lambda-plan.md, L3). Made here because Terraform's AWS
    provider cannot yet make one; Terraform reads it (stack/database.tf). A cluster made this way takes no name
    for a first database, so the app uses the engine's own, `postgres`."""
    scaling = (
        f"MinCapacity=0,MaxCapacity={SETTINGS.get('database_max_capacity', 4)},"
        f"SecondsUntilAutoPause={SETTINGS.get('database_pause_seconds', 300)}"
    )
    tags = ["Key=project,Value=ucp", f"Key=environment,Value={SETTINGS.get('environment', 'prod')}"]
    if not database():
        print("making the database (a few minutes)", flush=True)
        aws(
            "rds", "create-db-cluster", "--db-cluster-identifier", DATABASE, "--engine", "aurora-postgresql",
            "--with-express-configuration", "--master-username", "ucp",
            "--serverless-v2-scaling-configuration", scaling, "--tags", *tags,
        )  # fmt: skip
    aws("rds", "wait", "db-cluster-available", "--db-cluster-identifier", DATABASE)
    aws("rds", "wait", "db-instance-available", "--filters", f"Name=db-cluster-id,Values={DATABASE}")
    # Settings that may change later, and those the short way of making it does not take: set them every time.
    protect = "--deletion-protection" if PROTECTED else "--no-deletion-protection"
    aws(
        "rds", "modify-db-cluster", "--db-cluster-identifier", DATABASE, "--apply-immediately", protect,
        "--serverless-v2-scaling-configuration", scaling, "--backup-retention-period", "7",
    )  # fmt: skip
    aws("rds", "wait", "db-cluster-available", "--db-cluster-identifier", DATABASE)


def adopt_github() -> None:
    """GitHub's sign-in is one per account, and a teardown leaves it (the deploying user may not delete it)."""
    if not SETTINGS.get("github_subject_prefix") or GITHUB in stack("state", "list", capture=True).split():
        return
    account = aws("sts", "get-caller-identity", "--query", "Account", "--output", "text")
    provider = f"arn:aws:iam::{account}:oidc-provider/token.actions.githubusercontent.com"
    try:
        aws("iam", "get-open-id-connect-provider", "--open-id-connect-provider-arn", provider)
        stack("import", "-input=false", *VARS, GITHUB, provider)
    except subprocess.CalledProcessError:
        pass  # a first build: Terraform creates it


def up() -> None:
    package()
    make_database()
    adopt_github()
    stack("apply", "-input=false", "-auto-approve", *VARS)
    subprocess.run([sys.executable, str(HERE / "deploy.py"), "--by", "stack.py up"], check=True)
    outputs = json.loads(stack("output", "-json", capture=True))
    print(f"chat at    {outputs['url']['value']}")
    print(f"console at {outputs['console_url']['value']}")


def teardown() -> None:
    if GITHUB in stack("state", "list", capture=True).split():
        stack("state", "rm", GITHUB)  # the deploying user may not delete it; up adopts it again
    if not PACKAGE.exists():  # Terraform reads the package even to remove what runs it
        package()
    stack("destroy", "-input=false", "-auto-approve", *VARS)
    if found := database():
        if PROTECTED:
            sys.exit("the database is kept: set protect_data to false and run up, then teardown again")
        for member in found["DBClusterMembers"]:
            aws("rds", "delete-db-instance", "--db-instance-identifier", member["DBInstanceIdentifier"])
        aws("rds", "delete-db-cluster", "--db-cluster-identifier", DATABASE, "--skip-final-snapshot")
    print("torn down: only Terraform's state bucket remains")


def answers(url: str) -> str:
    try:
        with urllib.request.urlopen(f"{url}/healthz", timeout=30) as response:  # noqa: S310 Terraform's https address
            return f"answering ({response.status})"
    except urllib.error.HTTPError as error:
        return f"not answering ({error.code})"
    except OSError as error:
        return f"not answering ({error})"


def database_state() -> str:
    found = database()
    if not found:
        return "none yet"
    now = datetime.now(UTC)
    asked = [
        "cloudwatch", "get-metric-statistics", "--namespace", "AWS/RDS", "--metric-name", "ServerlessDatabaseCapacity",
        "--dimensions", f"Name=DBClusterIdentifier,Value={DATABASE}", "--statistics", "Maximum", "--period", "300",
        "--start-time", (now - timedelta(minutes=10)).isoformat(), "--end-time", now.isoformat(), "--output", "json",
    ]  # fmt: skip
    points = sorted(json.loads(aws(*asked))["Datapoints"], key=lambda point: point["Timestamp"])
    capacity = points[-1]["Maximum"] if points else None
    running = "paused" if capacity == 0 else "awake" if capacity else "no reading yet"
    return f"{found['Status']}, {running}" + (f" ({capacity:g} capacity units)" if capacity else "")


def status() -> None:
    outputs = json.loads(stack("output", "-json", capture=True) or "{}")
    for label, key in (("chat", "url"), ("console", "console_url")):
        url = outputs.get(key, {}).get("value")
        print(f"{label + ':':9} {url} ({answers(url)})" if url else f"{label + ':':9} not built")
    print(f"database: {database_state()}")


def admin() -> None:
    if not ARGS.email:
        sys.exit("usage: python infra/aws/stack.py [--env NAME] admin EMAIL [--label NAME] [--pool-only]")
    import console_admin

    console_admin.main(ARGS.email, ARGS.label, ARGS.pool_only)


if __name__ == "__main__":
    if ARGS.command == "plan":
        package()
        stack("plan", "-input=false", *VARS)
    else:
        run = {"policies": policies, "bootstrap": bootstrap, "package": package, "up": up, "status": status}
        run |= {"admin": admin, "teardown": teardown}
        run[ARGS.command]()
