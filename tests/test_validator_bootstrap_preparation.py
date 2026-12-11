"""Checks for review-only target validator prerequisite rendering."""

from pathlib import Path
import runpy

import pytest


ROOT = Path(__file__).resolve().parents[1]
render = runpy.run_path(str(ROOT / "scripts/prepare-validator-bootstrap.py"))["render"]
CLUSTER = "arn:aws:eks:ap-south-1:905418045935:cluster/dbs-sims-clus2"
ROLE = "arn:aws:iam::905418045935:role/validator"


def test_bootstrap_preserves_deny_guard_and_scopes_reads_and_writes():
    entry, manifests = render("retailflow", CLUSTER, ROLE)
    assert entry == {
        "region": "ap-south-1", "clusterName": "dbs-sims-clus2", "principalArn": ROLE,
        "kubernetesGroups": ["navigan-admission-validator"], "type": "STANDARD",
    }
    guard, policy_binding, role, reader, cluster_binding, namespace_binding = manifests
    assert guard["spec"]["failurePolicy"] == "Fail"
    assert policy_binding["spec"]["validationActions"] == ["Deny"]
    assert namespace_binding["metadata"]["namespace"] == "retailflow"
    assert namespace_binding["roleRef"]["name"] == role["metadata"]["name"]
    assert cluster_binding["roleRef"]["name"] == reader["metadata"]["name"]
    assert reader["rules"] == [
        {"apiGroups": [""], "resources": ["namespaces"], "resourceNames": ["retailflow"], "verbs": ["get"]},
    ]
    assert {item["kind"] for item in manifests} == {
        "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding",
        "ClusterRole", "ClusterRoleBinding", "RoleBinding",
    }


@pytest.mark.parametrize("namespace,cluster,role", [
    ("default", CLUSTER, ROLE),
    ("kube-system", CLUSTER, ROLE),
    ("retailflow", "https://cluster.example.com", ROLE),
    ("retailflow", CLUSTER, "arn:aws:iam::000000000000:role/validator"),
])
def test_bootstrap_rejects_protected_namespaces_or_wrong_target_identity(namespace, cluster, role):
    with pytest.raises(ValueError):
        render(namespace, cluster, role)
