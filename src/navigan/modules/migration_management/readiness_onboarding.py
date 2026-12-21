"""Environment-scoped reconciliation, separate from the read-only inspector."""

import os
import signal
import threading

import boto3

from navigan.shared.database import transaction
from .readiness_install import install, verify_scope
from .readiness_probe import report
from .validation_preparation import PreparationError, require

SECRET = "ONBOARDING_DB_SECRET_ARN"


def query(statement, params=()):
    with transaction(SECRET) as db:
        return db.execute(statement, params).fetchall()


def reconcile(target, config):
    enabled = config["OnboardingMode"] == "APPLY"

    def plan(reserve=False):
        return query("SELECT migration_management.onboarding_plan(%s,%s) AS plan", [target, reserve])[0][
            "plan"
        ]

    original = plan()
    verify_scope(original, config["AWS_REGION"], config["InstallerRoleArn"])
    if not enabled:
        return (
            "WOULD_ENROLL"
            if any(original[k]["status"] == "NEW" for k in ("admission", "preflight"))
            else "WOULD_VERIFY"
        )

    def authorize():
        require(plan(True) == original, "ONBOARDING_CHANGED")

    session = boto3.Session(region_name=config["AWS_REGION"])
    roles = install(session, original, config, authorize)
    if not roles:
        return "PROVISIONING"
    authorize()
    count = query(
        "SELECT migration_management.onboarding_register(%s,%s,%s,%s) AS requested",
        [target, original["policy_key"], *roles],
    )[0]["requested"]
    return "PROBES_REQUESTED" if count else "RECONCILED"


def scan(config, stopped):
    rows = query("SELECT t AS target FROM migration_management.onboarding_scan() t")
    if not rows:
        report("onboarding", "environment", "NO_ELIGIBLE_TARGETS")
    for row in rows:
        if stopped.is_set():
            return
        target = row["target"]
        try:
            state = reconcile(target, config)
        except Exception as exc:
            code = getattr(getattr(exc, "diag", None), "message_primary", None)
            if isinstance(exc, PreparationError):
                code = str(exc)
            # Log fixed categories only. Never echo SDK/SQL messages or secret ARNs.
            if code not in {
                "ONBOARDING_BUSY",
                "ONBOARDING_CAPACITY",
                "ONBOARDING_EXISTING_SCOPE",
                "ONBOARDING_LOGIN",
                "ONBOARDING_DRIFT",
                "ONBOARDING_NAMESPACE",
                "ONBOARDING_REPOSITORY",
                "ONBOARDING_CONTROL_CONFLICT",
                "ONBOARDING_STACK_DRIFT",
                "ONBOARDING_CHANGED",
                "ONBOARDING_UNEXPECTED_ACCESS",
                "READINESS_POLICY_DRIFT",
                "READINESS_NAMESPACE_UNAVAILABLE",
            }:
                code = "CHECK_FAILED"
            state = code
        report("onboarding", target, state)
    report("onboarding", "environment", "POLL_OK")


def main():
    require(
        "DATABASE_URL" not in os.environ and os.environ["OnboardingMode"] in ("PLAN", "APPLY"),
        "ONBOARDING_CONFIG",
    )
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    while not stopped.is_set():
        try:
            scan(os.environ, stopped)
        except Exception:
            report("onboarding", "environment", "CHECK_FAILED")
        stopped.wait(300)


if __name__ == "__main__":
    main()
