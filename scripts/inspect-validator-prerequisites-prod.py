#!/usr/bin/env python3
"""Preflight or start a separately approved managed private validator operation."""

import argparse
import hashlib
import json
from pathlib import Path
import re

import boto3

ACCOUNT = "905418045935"
REGION = "ap-south-1"
PARENT = "navigan-custmanagement-cfnstk"
PROJECT = "NaviganClusterInstaller"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/NaviganClusterInstallerRole"
INSPECT = "inspect-migration-validator"
BOOTSTRAP = "bootstrap-migration-validator"
PREFLIGHT_BOOTSTRAP = "bootstrap-staging-preflight"
BOOTSTRAP_INPUT = "NAVIGAN_VALIDATOR_BOOTSTRAP"
ROOT = Path(__file__).resolve().parents[1]
BUILDSPEC_SOURCES = (
    ROOT / "infrastructure/bootstrap/aws-connector-installer-v1.0.0/buildspec.yml",
    ROOT / "infrastructure/bootstrap/aws-customer-v1.2.0/connector-installer-buildspec.yml",
)
BUILDSPECS = tuple(path.with_name(path.stem + "-inline.yml") for path in BUILDSPEC_SOURCES)
# Keep the existing inspected 68af976 installer compatible until an explicitly
# approved release installs the reviewed new transport. It does not support
# the new preflight bootstrap operation.
LEGACY_BUILDSPEC_HASHES = frozenset({
    "ea418e1109b13dadf833324038173d8fd51dcb888bdc62adaad499a105620b8d",
    "bf6a45b45bdfa3c398401923ff758ef84751cfa49b55354e6bed772230e31775",
})


def reviewed_installed(installed, operation):
    if not isinstance(installed, str):
        return False
    if any(installed == path.read_text() for path in BUILDSPECS):
        return True
    return (operation in (INSPECT, BOOTSTRAP)
            and hashlib.sha256(installed.encode()).hexdigest() in LEGACY_BUILDSPEC_HASHES)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def registered_target(session, target_id):
    parent = session.client("cloudformation").describe_stacks(StackName=PARENT)["Stacks"][0]
    settings = {entry["ParameterKey"]: entry["ParameterValue"] for entry in parent.get("Parameters", [])}
    secret = settings.get("ApiDatabaseSecretArn", "")
    require(settings.get("DatabaseName") == "navigan"
            and secret.startswith(f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:"),
            "Unexpected production registration database binding")

    response = session.client("rds-data").execute_statement(
        resourceArn=f"arn:aws:rds:{REGION}:{ACCOUNT}:cluster:aws-infra-platform-db",
        secretArn=secret, database="navigan", formatRecordsAs="JSON",
        sql="""SELECT c.cluster_name,
                      e.snapshot#>>'{configuration,account,accountId}' AS account,
                      e.snapshot#>>'{configuration,location,region}' AS region
               FROM cluster_management.clusters c
               JOIN environment_management.environment_versions e
                 ON (e.environment_id,e.version) = (c.environment_id,c.environment_approved_version)
               WHERE c.cluster_id = :target AND c.platform = 'EKS' AND c.status = 'ACTIVE'
                 AND COALESCE(c.workflow->>'ownershipStatus','') <> 'ARCHIVED'""",
        parameters=[{"name": "target", "value": {"stringValue": target_id}}],
    )
    rows = json.loads(response["formattedRecords"])
    require(len(rows) == 1, "Expected one active Navigan-managed EKS target")
    target = rows[0]
    require(target["account"] == ACCOUNT and target["region"] == REGION
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", target["cluster_name"] or ""),
            "Registered cluster identity differs from the approved production environment")
    return target["cluster_name"]


def preflight(session, target_id, namespace, operation=INSPECT):
    require(operation in (INSPECT, BOOTSTRAP, PREFLIGHT_BOOTSTRAP), "Choose a supported validator operation")
    require(re.fullmatch(r"CLU-[a-f0-9]{32}", target_id), "Use the registered cluster ID")
    require(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", namespace)
            and not namespace.startswith("kube-") and namespace != "default",
            "Use the reviewed workload namespace")
    require(session.client("sts").get_caller_identity()["Account"] == ACCOUNT, "Unexpected AWS account")
    name = registered_target(session, target_id)
    cluster = session.client("eks").describe_cluster(name=name)["cluster"]
    expected_arn = f"arn:aws:eks:{REGION}:{ACCOUNT}:cluster/{name}"
    network = cluster["resourcesVpcConfig"]
    require(cluster["arn"] == expected_arn and cluster["status"] == "ACTIVE"
            and network["endpointPrivateAccess"] is True and network["endpointPublicAccess"] is False,
            "Expected the registered active private-only target")
    codebuild = session.client("codebuild")
    projects = codebuild.batch_get_projects(names=[PROJECT])["projects"]
    require(len(projects) == 1, "Expected the existing managed installer project")
    project = projects[0]
    require(project["name"] == PROJECT and project["serviceRole"] == ROLE
            and project["vpcConfig"]["vpcId"] == network["vpcId"]
            and project["source"]["type"] == "NO_SOURCE"
            and project["environment"]["privilegedMode"] is False,
            "Installer project identity, network, or configuration differs from the reviewed scope")

    require(all(entry["name"] != BOOTSTRAP_INPUT
                for entry in project["environment"].get("environmentVariables", [])),
            "The bootstrap input must be supplied per approved build")
    payload = {"operation": operation, "schemaVersion": "1.0",
               "clusterId": target_id, "clusterArn": expected_arn, "namespace": namespace}
    installed = project["source"].get("buildspec")
    return payload, reviewed_installed(installed, operation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="navigan")
    parser.add_argument("--target-id", required=True)
    parser.add_argument("--namespace", required=True)
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument("--bootstrap", action="store_true",
                            help="Choose the namespace, dry-run guard and scoped RBAC setup operation")
    operations.add_argument("--staging-preflight-bootstrap", action="store_true",
                            help="Verify/setup the read-only guard on an existing active workload namespace")
    parser.add_argument("--start", action="store_true", help="Start the separately approved operation")
    parser.add_argument("--request-id", help="Stable CodeBuild idempotency token for an approved start")
    args = parser.parse_args()
    if args.start != bool(args.request_id):
        parser.error("--start and --request-id must be supplied together")
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    operation = PREFLIGHT_BOOTSTRAP if args.staging_preflight_bootstrap else (
        BOOTSTRAP if args.bootstrap else INSPECT
    )
    payload, installed = preflight(session, args.target_id, args.namespace, operation)
    print(json.dumps({"project": PROJECT, "reviewedBuildspecInstalled": installed, **payload}), flush=True)
    if args.start:
        require(installed, "Deploy the reviewed installer buildspec before starting the operation")
        result = session.client("codebuild").start_build(
            projectName=PROJECT,
            idempotencyToken=args.request_id,
            environmentVariablesOverride=[{
                "name": BOOTSTRAP_INPUT if operation != INSPECT else "NAVIGAN_CONNECTOR_INSTALLATION",
                "value": json.dumps(payload, sort_keys=True, separators=(",", ":")),
                "type": "PLAINTEXT",
            }],
        )
        print(json.dumps({"buildId": result["build"]["id"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
