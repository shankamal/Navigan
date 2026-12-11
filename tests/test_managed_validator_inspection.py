"""Exercise the fixed installer inspection without AWS or cluster access."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = runpy.run_path(str(ROOT / "scripts/inspect-validator-prerequisites-prod.py"))
BUILDSPECS = SCRIPT["BUILDSPECS"]
CLUSTER_ID = "CLU-ab5d1625584e4c7197112c7c590698ae"
CLUSTER_ARN = "arn:aws:eks:ap-south-1:905418045935:cluster/dbs-sims-clus2"
PAYLOAD = {"schemaVersion": "1.0", "operation": "inspect-migration-validator",
           "clusterArn": CLUSTER_ARN, "clusterId": CLUSTER_ID, "namespace": "retailflow"}


def executable(path, text):
    path.write_text(text)
    path.chmod(0o700)


@pytest.fixture
def fake_tools(tmp_path):
    log = tmp_path / "calls"
    executable(tmp_path / "aws", """#!/bin/bash
set -eu
printf 'aws %s\n' "$*" >> "$CALLS"
case "$1 $2" in
  "sts get-caller-identity") echo 905418045935 ;;
  "eks describe-cluster")
    echo '{"arn":"arn:aws:eks:ap-south-1:905418045935:cluster/dbs-sims-clus2","status":"ACTIVE","version":"1.36","private":true,"public":false}' ;;
  "eks update-kubeconfig") touch "${@: -1}" ;;
  *) exit 80 ;;
esac
""")
    fixture = tmp_path / "fixture"
    executable(fixture, """#!/bin/bash
set -eu
printf 'kube %s\n' "$*" >> "$CALLS"
case "$*" in
  *"get namespace retailflow"*)
    if [[ "${NAMESPACE_ABSENT:-false}" == true ]]; then exit 0; fi
    echo '{"metadata":{"name":"retailflow","annotations":{"private":"omit-this"}}}' ;;
  *"get rolebindings"*)
    echo '{"items":[{"metadata":{"name":"validator","annotations":{"private":"omit-this"}},"roleRef":{"kind":"ClusterRole","name":"validator"},"subjects":[{"kind":"Group","name":"navigan-admission-validator"}]},{"metadata":{"name":"unrelated"},"subjects":[{"kind":"User","name":"other"}]}]}' ;;
  *"get validatingadmissionpolicybinding "*)
    echo '{"spec":{"validationActions":["Deny"]}}' ;;
  *"get validatingadmissionpolicy "*)
    echo '{"spec":{"failurePolicy":"Fail"}}' ;;
  *"get clusterrole "*|*"get clusterrolebinding "*) exit 0 ;;
  *) exit 81 ;;
esac
""")
    executable(tmp_path / "curl", """#!/bin/bash
set -eu
while [[ "$1" != --output ]]; do shift; done
case "$2" in
  *.sha256) sha256sum "$KUBE_FIXTURE" | cut -d ' ' -f1 > "$2" ;;
  *) cp "$KUBE_FIXTURE" "$2" ;;
esac
""")
    return log, {
        **os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "AWS_DEFAULT_REGION": "ap-south-1",
        "CALLS": str(log), "KUBE_FIXTURE": str(fixture),
        "NAVIGAN_CONNECTOR_INSTALLATION": json.dumps(PAYLOAD),
    }


def command(buildspec):
    commands = yaml.safe_load(buildspec.read_text())["phases"]["build"]["commands"]
    assert len(commands) == 1
    return commands[0]


@pytest.mark.parametrize("buildspec", BUILDSPECS)
@pytest.mark.parametrize("namespace_absent", [False, True])
def test_inspection_reads_only_scoped_objects_and_preserves_absence(fake_tools, buildspec, namespace_absent):
    log, env = fake_tools
    env["NAMESPACE_ABSENT"] = str(namespace_absent).lower()
    result = subprocess.run(["bash", "-c", command(buildspec)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout.splitlines()[-1])
    assert output["status"] == "INSPECTION_COMPLETED"
    assert output["clusterArn"] == CLUSTER_ARN
    assert output["namespacePresent"] is not namespace_absent
    assert output["admissionPolicy"]["failurePolicy"] == "Fail"
    assert output["admissionBinding"]["validationActions"] == ["Deny"]
    assert output["validatorRules"] is None
    expected_names = [] if namespace_absent else ["validator"]
    assert [row["name"] for row in output["namespaceValidatorBindings"]] == expected_names
    assert "omit-this" not in result.stdout
    assert "unrelated" not in result.stdout
    calls = log.read_text().splitlines()
    assert all(line.startswith(("aws sts get-caller-identity ", "aws eks describe-cluster ",
                                "aws eks update-kubeconfig ", "kube --kubeconfig ")) for line in calls)
    for line in calls:
        if line.startswith("kube "):
            assert " get " in line
            assert "secret" not in line
        if " get rolebindings " in line:
            assert "-n retailflow " in line


@pytest.mark.parametrize("payload", [
    {**PAYLOAD, "namespace": "kube-system"},
    {**PAYLOAD, "operation": "unknown"},
    {**PAYLOAD, "extra": "ignored"},
    {**PAYLOAD, "clusterArn": "https://other.example"},
])
def test_invalid_inspection_never_falls_into_installation(fake_tools, payload):
    log, env = fake_tools
    env["NAVIGAN_CONNECTOR_INSTALLATION"] = json.dumps(payload)
    result = subprocess.run(["bash", "-c", command(BUILDSPECS[0])], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert not log.exists()


@pytest.mark.parametrize("start,installed", [(False, False), (False, True), (True, False), (True, True)])
def test_launcher_requires_approved_installed_buildspec_for_start(monkeypatch, start, installed):
    main = SCRIPT["main"]
    launch = main.__globals__
    codebuild = Mock()
    codebuild.start_build.return_value = {"build": {"id": "inspection:build"}}
    session = SimpleNamespace(client=lambda service: codebuild)
    monkeypatch.setattr(launch["boto3"], "Session", lambda **kwargs: session)
    monkeypatch.setitem(launch, "preflight", lambda *args: (PAYLOAD, installed))
    flags = ["--start", "--request-id", "retailflow-inspection"] if start else []
    monkeypatch.setattr(sys, "argv", ["inspect", "--target-id", CLUSTER_ID, "--namespace", "retailflow", *flags])
    if start and not installed:
        with pytest.raises(RuntimeError, match="reviewed installer buildspec"):
            main()
    else:
        assert main() == 0
    if start and installed:
        request = codebuild.start_build.call_args.kwargs
        assert set(request) == {"projectName", "idempotencyToken", "environmentVariablesOverride"}
        override, = request["environmentVariablesOverride"]
        assert override["name"] == "NAVIGAN_CONNECTOR_INSTALLATION"
        assert json.loads(override["value"]) == PAYLOAD
    else:
        codebuild.start_build.assert_not_called()


def test_both_installer_variants_use_identical_inspection_commands():
    delimiter = '\ntest "$OPERATION" = "install-connector"\n'
    prefixes = [command(buildspec).split(delimiter)[0] for buildspec in BUILDSPECS]
    assert prefixes[0] == prefixes[1]


@pytest.mark.parametrize("installed,wrong_vpc", [(False, False), (True, False), (True, True)])
def test_preflight_resolves_canonical_target_and_private_project(installed, wrong_vpc):
    preflight = SCRIPT["preflight"]
    sts = Mock()
    sts.get_caller_identity.return_value = {"Account": "905418045935"}
    cfn = Mock()
    cfn.describe_stacks.return_value = {"Stacks": [{"Parameters": [
        {"ParameterKey": "DatabaseName", "ParameterValue": "navigan"},
        {"ParameterKey": "ApiDatabaseSecretArn",
         "ParameterValue": "arn:aws:secretsmanager:ap-south-1:905418045935:secret:db"},
    ]}]}
    database = Mock()
    database.execute_statement.return_value = {"formattedRecords": json.dumps([
        {"cluster_name": "dbs-sims-clus2", "account": "905418045935", "region": "ap-south-1"},
    ])}
    eks = Mock()
    eks.describe_cluster.return_value = {"cluster": {
        "arn": CLUSTER_ARN, "status": "ACTIVE", "resourcesVpcConfig": {
            "vpcId": "vpc-target", "endpointPrivateAccess": True, "endpointPublicAccess": False,
        },
    }}
    codebuild = Mock()
    codebuild.batch_get_projects.return_value = {"projects": [{
        "name": SCRIPT["PROJECT"], "serviceRole": SCRIPT["ROLE"],
        "vpcConfig": {"vpcId": "vpc-other" if wrong_vpc else "vpc-target"},
        "source": {"type": "NO_SOURCE", "buildspec": BUILDSPECS[0].read_text() if installed else "old"},
        "environment": {"privilegedMode": False},
    }]}
    clients = {"sts": sts, "cloudformation": cfn, "rds-data": database, "eks": eks, "codebuild": codebuild}
    session = SimpleNamespace(client=clients.__getitem__)
    if wrong_vpc:
        with pytest.raises(RuntimeError, match="Installer project identity, network"):
            preflight(session, CLUSTER_ID, "retailflow")
    else:
        assert preflight(session, CLUSTER_ID, "retailflow") == (PAYLOAD, installed)
    codebuild.start_build.assert_not_called()
