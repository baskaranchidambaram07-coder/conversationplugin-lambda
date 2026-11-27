"""Builds the package the three Lambda functions run (docs/lambda-plan.md, L7): the app, its Python packages for
Lambda's Linux on ARM, the built loader, chat and console, the dev widget file and the two start scripts. No Docker:
the packages are ready-built wheels fetched for that platform, so it builds the same on any machine.

    python infra/aws/package.py [--skip-web]

Writes dist/ucp-lambda.zip (git ignores dist/). --skip-web keeps the web build already in web/*/dist. Needs Node, npm
and uv. The same bytes in give the same zip out, so a release that changes nothing changes no function.
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
OUT = ROOT / "dist" / "ucp-lambda.zip"
PLATFORM = ("aarch64-manylinux_2_28", "3.12")  # the functions' architecture and runtime (stack/functions.tf)
WEB = ("loader", "widget", "console")
LIMIT = 250 * 1024 * 1024  # Lambda's limit on a package, unzipped
LEFT_OUT = ("__pycache__", ".pyc", ".pyi", "/tests/", "/test/")  # never run, so never shipped
NPM = "npm.cmd" if sys.platform == "win32" else "npm"


def run(*command: str, cwd: Path = ROOT) -> None:
    subprocess.run(command, cwd=cwd, check=True)


def build_web() -> None:
    if not (ROOT / "node_modules").exists():
        run(NPM, "ci", "--no-audit", "--no-fund")
    run(NPM, "run", "build", *(part for name in WEB for part in ("--workspace", f"@ucp/{name}")))


def packages(into: Path) -> None:
    """The app's own dependencies, as the lock file pins them, for Lambda's platform. A package with no ready-built
    wheel for it stops the build here: nothing is compiled."""
    wanted = into.parent / "requirements.txt"
    run("uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes", "-o", str(wanted), cwd=BACKEND)
    platform, python = PLATFORM
    run(
        "uv", "pip", "install", "--quiet", "--target", str(into), "--python-platform", platform,
        "--python-version", python, "--only-binary", ":all:", "--no-deps", "-r", str(wanted),
    )  # fmt: skip


def gather(into: Path) -> None:
    packages(into)
    shutil.copytree(BACKEND / "ucp", into / "ucp")
    shutil.copytree(BACKEND / "deploy", into / "deploy")  # the widget file a dev release publishes
    for name in WEB:
        shutil.copytree(ROOT / "web" / name / "dist", into / "web" / name / "dist")
    for script in sorted((Path(__file__).parent / "function").glob("*.sh")):
        shutil.copy(script, into / script.name)


def zipped(folder: Path) -> int:
    """Writes the zip with every file's time fixed and the files in order, so the same files give the same zip.
    Returns the unzipped size."""
    OUT.parent.mkdir(exist_ok=True)
    size = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(folder.rglob("*")):
            name = path.relative_to(folder).as_posix()
            if not path.is_file() or any(part in f"/{name}" for part in LEFT_OUT):
                continue
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            # Lambda runs the start scripts and the packages' own programs as files: keep them runnable.
            entry.external_attr = (0o755 if path.suffix == ".sh" else 0o644) << 16
            data = path.read_bytes()
            if path.suffix == ".sh":
                data = data.replace(b"\r\n", b"\n")  # a script checked out on Windows still starts on Linux
            archive.writestr(entry, data)
            size += len(data)
    return size


def main(skip_web: bool) -> None:
    if not skip_web:
        build_web()
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work) / "package"
        folder.mkdir()
        gather(folder)
        size = zipped(folder)
    if size > LIMIT:
        sys.exit(f"the package is {size / 1e6:.0f} MB unzipped, over Lambda's limit of 250 MB")
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size / 1e6:.1f} MB zipped, {size / 1e6:.0f} MB unzipped")


if __name__ == "__main__":
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("--skip-web", action="store_true", help="keep the web build already in web/*/dist")
    main(arguments.parse_args().skip_web)
