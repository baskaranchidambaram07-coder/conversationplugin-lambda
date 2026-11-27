"""Invites an administrator to the admin console (M9), in dev unless UCP_ENV names another environment.

    python infra/aws/console_admin.py EMAIL [--label NAME] [--pool-only]

Adds them to the console's Cognito user pool, which emails them a temporary password, and makes them a platform
administrator (python -m ucp.admin first-administrator) as a one-off job in the ops function. At their first
sign-in, at the console's address, they choose a password and set up an authenticator app. With --pool-only they are
only added to the pool, and their user ID is printed: a customer's administrator or viewer, whose role a platform
administrator then gives through the admin API (POST /admin/v1/administrators). Prints no secret or account number.
"""

import argparse
import subprocess
import sys

from deploy import NAME, aws, job, late_settings

POOL = f"{NAME}-admins"


def pool_id() -> str:
    pools = aws("cognito-idp", "list-user-pools", "--max-results", "60")["UserPools"]
    found = [pool["Id"] for pool in pools if pool["Name"] == POOL]
    if not found:
        sys.exit(f"no user pool named {POOL}: build the environment first (python infra/aws/stack.py up)")
    return found[0]


def subject(pool: str, email: str) -> str:
    """Their ID in the pool, the `sub` claim the admin API reads; invites them if they are new."""
    try:
        made = aws(
            "cognito-idp",
            "admin-create-user",
            "--user-pool-id",
            pool,
            "--username",
            email,
            "--user-attributes",
            f"Name=email,Value={email}",
            "Name=email_verified,Value=true",
            "--desired-delivery-mediums",
            "EMAIL",
        )["User"]["Attributes"]
        print(f"invited {email}: Cognito has emailed them a temporary password")
    except subprocess.CalledProcessError as error:
        if "UsernameExistsException" not in (error.stderr or ""):
            raise
        made = aws("cognito-idp", "admin-get-user", "--user-pool-id", pool, "--username", email)["UserAttributes"]
        print(f"{email} is already in the pool")
    return next(attribute["Value"] for attribute in made if attribute["Name"] == "sub")


def main(email: str, label: str | None, pool_only: bool) -> None:
    user = subject(pool_id(), email)
    print(f"their user ID (sub): {user}")
    if pool_only:
        return
    made = ("ucp.admin", "first-administrator", user, "--label", label or email, "--by", "console_admin.py")
    job("making them a platform administrator", *made)
    print(f"they sign in at {late_settings()['UCP_ADMIN_ORIGINS']}")


if __name__ == "__main__":
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("email", help="their email address, which is also their user name")
    arguments.add_argument("--label", help="how other administrators know them (their email when left out)")
    arguments.add_argument("--pool-only", action="store_true", help="only add them to the pool, and print their ID")
    args = arguments.parse_args()
    main(args.email, args.label, args.pool_only)
