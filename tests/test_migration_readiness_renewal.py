"""Offline contract, identity separation and failure-path tests."""

from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock, patch
import uuid

from botocore.exceptions import ClientError
import pytest
import yaml

from navigan.modules.migration_management import readiness_inspection as audit
from navigan.modules.migration_management import readiness_probe as probe
from navigan.modules.migration_management import readiness_renewal as operator
from navigan.modules.migration_management.validation_preparation import PreparationError

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infrastructure/modules/migration-management"
ACCOUNT = "111111111111"
REGION = "ap-south-1"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/worker"
TARGET = "CLU-" + uuid.uuid4().hex
CLUSTER = f"arn:aws:eks:{REGION}:{ACCOUNT}:cluster/test"
REPO = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/team/worker"
REQUEST = dict(
    challenge=str(uuid.uuid4()),
    target=TARGET,
    kind="admission",
    role=ROLE,
    cluster=CLUSTER,
    namespaces=["payments", "orders"],
    repositories=[REPO],
)


def manifests(kind, ns):
    text = (ROOT / "infrastructure/bootstrap/aws-connector-installer-v1.0.0/buildspec.yml").read_text()
    token = ("PREFLIGHT_" if kind == "preflight" else "") + "MANIFESTS_JSON"
    block = text.split("<<'" + token + "'\n")[1].split("\n        " + token)[0]
    return json.loads(block.replace("namespace-placeholder", ns).replace("-read-NAMESPACE", "-read-" + ns))


def get_fixture(kind):
    data = {audit.BASE + k: dict(metadata={}, items=[]) for k in ("rolebindings", "clusterrolebindings")}
    for ns in REQUEST["namespaces"]:
        policy, binding, role, reader, link, local = manifests(kind, ns)
        policy["status"] = dict(observedGeneration=1, typeChecking={})
        policy["metadata"]["generation"] = 1
        policy["spec"]["matchConstraints"].update(namespaceSelector={}, matchPolicy="Equivalent")
        data[audit.POLICY + "ies/" + policy["metadata"]["name"]] = policy
        data[audit.POLICY + "ybindings/" + binding["metadata"]["name"]] = binding
        for obj in (role, reader):
            data[audit.BASE + "clusterroles/" + obj["metadata"]["name"]] = obj
        data[audit.BASE + "clusterrolebindings"]["items"].append(link)
        data[audit.BASE + "rolebindings"]["items"].append(local)
    return data


@pytest.mark.parametrize("kind", ["admission", "preflight"])
@pytest.mark.parametrize(
    "change", ["none", "stale", "policy", "binding", "extra", "missing", "partial", "rules"]
)
def test_installer_contract(kind, change):
    control = audit.CONTROLS[kind]
    data = get_fixture(kind)
    policy = data[audit.POLICY + "ies/" + control[0]]
    bindings = data[audit.BASE + "rolebindings"]
    if change == "stale":
        policy["metadata"]["generation"] = 2
    if change == "policy":
        policy["spec"]["failurePolicy"] = "Ignore"
    if change == "binding":
        data[audit.POLICY + "ybindings/" + control[0]]["spec"]["validationActions"] = ["Audit"]
    if change == "missing":
        bindings["items"].pop()
    if change == "extra":
        extra = deepcopy(bindings["items"][0])
        extra["metadata"]["namespace"] = "unrelated"
        bindings["items"].append(extra)
    if change == "partial":
        bindings["metadata"]["continue"] = "cursor"
    if change == "rules":
        data[audit.BASE + "clusterroles/" + control[3]]["rules"][0]["verbs"] = ["*"]

    def check():
        audit.check_guard(data.__getitem__, control)
        audit.check_bindings(data.__getitem__, control, REQUEST["namespaces"])

    if change == "none":
        check()
    else:
        with pytest.raises(PreparationError):
            check()


def test_only_server_dry_run_per_namespace():
    def request(method, path, body, query):
        if method == "GET":
            return {
                "kind": "Namespace",
                "metadata": {"name": path.split("/")[-1]},
                "status": {"phase": "Active"},
            }
        assert method == "POST" and query == {"dryRun": "All", "fieldValidation": "Strict"}
        assert path.endswith("/configmaps") and body["kind"] == "ConfigMap"
        return body

    with patch.object(probe, "identity"), patch.object(probe, "EksValidationTransport") as transport:
        transport.return_value.request.side_effect = request
        probe.admission(Mock(), REQUEST, REGION)
        assert transport.return_value.request.call_count == 4


@pytest.mark.parametrize("fail", ["none", "access", "wide", "unexpected"])
def test_registry_permission_boundary(fail):
    ecr = Mock()
    permitted = {"failures": [{"failureCode": "ImageNotFound"}]}
    denied = ClientError({"Error": {"Code": "AccessDeniedException"}}, "BatchGetImage")
    ecr.batch_get_image.side_effect = [
        denied if fail == "access" else permitted,
        {"wide": permitted, "unexpected": RuntimeError()}.get(fail, denied),
    ]
    session = Mock()
    session.client.return_value = ecr
    if fail == "none":
        probe.registry(session, REQUEST, REGION)
        assert ecr.batch_get_image.call_count == 2
    else:
        with pytest.raises((ClientError, RuntimeError, ValueError)):
            probe.registry(session, REQUEST, REGION)


@pytest.mark.parametrize(
    "action,resource",
    [
        ("ecr:BatchGetImage", "team/worker"),
        ("ecr:*", "team/worker"),
        ("ecr:BatchGetImage", "team/*"),
        ("*", "*"),
    ],
)
def test_exact_iam(action, resource):
    iam = Mock()
    iam.list_role_policies.return_value = dict(IsTruncated=False, PolicyNames=["scope"])
    iam.list_attached_role_policies.return_value = dict(IsTruncated=False, AttachedPolicies=[])
    arn = f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/" + resource
    iam.get_role_policy.return_value = dict(
        PolicyDocument=dict(Statement=[dict(Effect="Allow", Action=action, Resource=arn)])
    )
    if action == "ecr:BatchGetImage" and resource == "team/worker":
        audit.check_registry_policy(iam, "worker", [REPO], ACCOUNT, REGION)
    else:
        with pytest.raises(PreparationError):
            audit.check_registry_policy(iam, "worker", [REPO], ACCOUNT, REGION)


@pytest.mark.parametrize("field", ["target", "cluster", "role", "kind"])
def test_worker_rejects_changed_identity(field):
    with patch.object(probe, "transaction") as tx, patch.object(probe, "admission") as run:
        db = tx.return_value.__enter__.return_value
        db.execute.return_value.fetchone.side_effect = [
            {"request": dict(REQUEST, **{field: "wrong"})},
            {"ok": True},
        ]
        with pytest.raises(PreparationError):
            probe.answer(Mock(), "admission", TARGET, CLUSTER, REGION, ROLE)
        run.assert_not_called()
        assert db.execute.call_args.args[1] == [REQUEST["challenge"], False]


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("MIGRATION_READINESS_PROBES", raising=False)
    with patch.object(probe, "Thread") as thread:
        probe.start_probe(Mock(), "admission", TARGET, CLUSTER, REGION, ROLE)
        thread.assert_not_called()
    for name in ("validation", "staging-preflight"):
        assert (
            "ReadinessProbes:\n    Type: String\n    Default: 'false'"
            in (INFRA / (name + "-worker-service.yaml")).read_text()
        )
    role, _ = list(yaml.safe_load_all((INFRA / "readiness-inspector-rbac.yaml").read_text()))
    assert all(set(r["verbs"]) <= {"get", "list"} and "secrets" not in r["resources"] for r in role["rules"])
    template = (INFRA / "readiness-inspector-service.yaml").read_text()
    yaml.compose(template)
    assert "Default: 0" in template and "AssignPublicIp: DISABLED" in template
    assert "iam:PassRole" not in template and "ecs:RunTask" not in template


@pytest.mark.parametrize("passed", [False, True])
def test_inspection_failure_cannot_renew(passed, capsys):
    with (
        patch.object(operator, "transaction") as tx,
        patch.object(operator, "inspect") as inspect,
        patch.object(operator.boto3, "Session"),
    ):
        db = tx.return_value.__enter__.return_value
        db.execute.return_value.fetchone.return_value = {"accepted": passed}
        if not passed:
            inspect.side_effect = RuntimeError("sensitive")
        operator.review(dict(REQUEST, state="INSPECT"), REGION, "inspector")
        db.execute.assert_called_once()
        assert db.execute.call_args.args[1] == [REQUEST["challenge"], passed]
        output = capsys.readouterr().out
        assert "sensitive" not in output and "VERIFIED" not in output
        assert ("AWAITING_HEARTBEAT" in output) == passed
