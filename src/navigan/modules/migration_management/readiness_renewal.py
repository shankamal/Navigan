"""Dedicated private renewal operator. No user input, approval or dispatch."""

import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import boto3

from navigan.shared.database import transaction
from .readiness_inspection import inspect
from .readiness_probe import report

SECRET = "READINESS_DB_SECRET_ARN"


def review(item, region, role):
    state = item["state"]
    if state == "INSPECT":
        passed = False
        try:
            inspect(boto3.Session(region_name=region), item, region, role)
            passed = True
        except Exception:
            report(item["kind"], item["target"], "INSPECTION_FAILED")
        with transaction(SECRET) as db:
            accepted = db.execute(
                "SELECT migration_management.finish_readiness_check(%s,%s) AS accepted",
                [item["challenge"], passed],
            ).fetchone()["accepted"]
        state = "AWAITING_HEARTBEAT" if accepted else "REJECTED"
    report(item["kind"], item["target"], state)


def tick(scan, region, role):
    with transaction(SECRET) as db:
        changes = db.execute(
            "SELECT v AS item FROM migration_management.pending_readiness_checks() v"
        ).fetchall()
        states = (
            db.execute("SELECT * FROM migration_management.start_readiness_cycle()").fetchall()
            if scan
            else []
        )
    for row in states:
        report(row["capability"], row["target_id"], row["state"])
    if scan and not states:
        report("all", "domain", "NO_ELIGIBLE_BINDINGS")
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [(row["item"], pool.submit(review, row["item"], region, role)) for row in changes]
        for item, future in tasks:
            if future.exception():
                report(item["kind"], item["target"], "CHECK_FAILED")


def main():
    if "DATABASE_URL" in os.environ:
        raise RuntimeError("READINESS_CONFIGURATION_INVALID")
    region = os.environ["AWS_REGION"]
    role = os.environ["READINESS_ROLE_ARN"]
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    next_scan = 0
    while not stopped.is_set():
        try:
            now = time.monotonic()
            scan = now >= next_scan
            tick(scan, region, role)
            if scan:
                next_scan = now + 900
            report("all", "domain", "POLL_OK")
        except Exception:
            report("all", "domain", "CHECK_FAILED")
        stopped.wait(20)


if __name__ == "__main__":
    main()
