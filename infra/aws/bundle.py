"""Makes the bundle a customer installs the Conversation Plugin from, in their own AWS account.

    python infra/aws/bundle.py VERSION

Builds the functions' package from this checkout (infra/aws/package.py) and writes
dist/conversation-plugin-lambda-VERSION.zip: the guide (SETUP.md, at its root), the Terraform, the scripts, the sources
of the access policies, and the package itself, ready to run, so the customer needs neither Node nor uv. Everything in
it is in this public repository, or is built from it. Run it from a clean checkout of the commit being released.
"""

import argparse
import io
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "dist" / "ucp-lambda.zip"
FILES = [
    "infra/aws/SETUP.md",
    "infra/aws/stack",
    "infra/aws/bootstrap/main.tf",
    "infra/aws/bootstrap/.terraform.lock.hcl",
    "infra/aws/environments/example.tfvars.json",
    "infra/aws/iam/ucp-dev-fn-boundary.json",
    "infra/aws/iam/ucp-dev-fn-deployer.json",
    "infra/aws/stack.py",
    "infra/aws/deploy.py",
    "infra/aws/console_admin.py",
    "infra/aws/secret_store.py",
]


def bundle(version: str) -> Path:
    if subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True).stdout.strip():
        sys.exit("uncommitted changes: a bundle is made from a commit, so that it can be made again")
    subprocess.run([sys.executable, str(Path(__file__).parent / "package.py")], check=True)
    archive = subprocess.run(
        ["git", "-C", str(ROOT), "archive", "--format=zip", "HEAD", "--", *FILES], check=True, capture_output=True
    ).stdout
    folder = f"conversation-plugin-lambda-{version}/"
    out = ROOT / "dist" / f"conversation-plugin-lambda-{version}.zip"
    with zipfile.ZipFile(io.BytesIO(archive)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            if not item.is_dir():
                name = "SETUP.md" if item.filename == "infra/aws/SETUP.md" else item.filename
                target.writestr(folder + name, source.read(item))
        target.write(PACKAGE, folder + "dist/ucp-lambda.zip", zipfile.ZIP_STORED)  # a zip already
        target.writestr(folder + "VERSION", version + "\n")
    return out


if __name__ == "__main__":
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("version", help="the version, such as 1.0.0")
    made = bundle(arguments.parse_args().version)
    print(f"{made.relative_to(ROOT)}: {made.stat().st_size / 1e6:.1f} MB")
