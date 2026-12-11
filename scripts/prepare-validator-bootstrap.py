#!/usr/bin/env python3
"""Render review-only EKS validator prerequisites. Makes no cloud or cluster calls."""

import argparse
import json
from pathlib import Path
import re

import yaml

MODULE = Path(__file__).resolve().parents[1] / "infrastructure/modules/migration-management"
GROUP = "navigan-admission-validator"
RBAC_API = "rbac.authorization.k8s.io/v1"


def render(namespace, cluster_arn, task_role):
    cluster = re.fullmatch(r"arn:aws:eks:([a-z0-9-]+):([0-9]{12}):cluster/([A-Za-z0-9][A-Za-z0-9_-]{0,99})",
                           cluster_arn)
    if not cluster:
        raise ValueError("Use the registered EKS cluster ARN")
    region, account, name = cluster.groups()
    if not re.fullmatch(rf"arn:aws:iam::{account}:role/[A-Za-z0-9_+=,.@/-]+", task_role):
        raise ValueError("The dedicated validator task role must belong to the target account")
    if (not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", namespace)
            or namespace.startswith("kube-") or namespace == "default"):
        raise ValueError("Use one reviewed workload namespace")

    manifests = list(yaml.safe_load_all((MODULE / "validation-worker-rbac.yaml").read_text()))
    reader = f"{GROUP}-read-{namespace}"
    subject = {"kind": "Group", "name": GROUP, "apiGroup": "rbac.authorization.k8s.io"}
    manifests.extend([
        {
            "apiVersion": RBAC_API, "kind": "ClusterRole", "metadata": {"name": reader},
            "rules": [{"apiGroups": [""], "resources": ["namespaces"],
                       "resourceNames": [namespace], "verbs": ["get"]}],
        },
        {
            "apiVersion": RBAC_API, "kind": "ClusterRoleBinding", "metadata": {"name": reader},
            "subjects": [subject],
            "roleRef": {"kind": "ClusterRole", "name": reader, "apiGroup": "rbac.authorization.k8s.io"},
        },
        {
            "apiVersion": RBAC_API, "kind": "RoleBinding",
            "metadata": {"name": GROUP, "namespace": namespace},
            "subjects": [subject],
            "roleRef": {"kind": "ClusterRole", "name": GROUP, "apiGroup": "rbac.authorization.k8s.io"},
        },
    ])
    return {
        "region": region,
        "clusterName": name,
        "principalArn": task_role,
        "kubernetesGroups": [GROUP],
        "type": "STANDARD",
    }, manifests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--cluster-arn", required=True)
    parser.add_argument("--task-role", required=True)
    parser.add_argument("--output", required=True, type=Path, help="New private review directory")
    args = parser.parse_args()
    try:
        entry, manifests = render(args.namespace, args.cluster_arn, args.task_role)
    except ValueError as error:
        parser.error(str(error))
    args.output.mkdir(mode=0o700)
    # Review enforcement before binding the group or creating its EKS mapping.
    guards = [item for item in manifests if item["apiVersion"].startswith("admissionregistration.k8s.io/")]
    rbac = [item for item in manifests if item["apiVersion"] == RBAC_API]
    (args.output / "dry-run-guard.yaml").write_text(yaml.safe_dump_all(guards, sort_keys=False))
    (args.output / "scoped-rbac.yaml").write_text(yaml.safe_dump_all(rbac, sort_keys=False))
    (args.output / "proposed-eks-access-entry.json").write_text(json.dumps(entry, indent=2) + "\n")
    print("Wrote review-only validator prerequisites to " + str(args.output))


if __name__ == "__main__":
    main()
