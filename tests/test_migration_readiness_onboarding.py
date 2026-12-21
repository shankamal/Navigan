"""Offline EKS reconciliation and opt-in PostgreSQL contract checks."""

from copy import deepcopy
import os
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
import psycopg
import pytest

from navigan.modules.migration_management import readiness_install as aws
from navigan.modules.migration_management import readiness_onboarding as runner
from navigan.modules.migration_management.validation_preparation import PreparationError
from test_migration_readiness_renewal import manifests

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "infrastructure/modules/migration-management"
REGION = "ap-south-1"
ACCOUNT = "111111111111"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/"
TARGET = "CLU-" + "1" * 32
CLUSTER = f"arn:aws:eks:{REGION}:{ACCOUNT}:cluster/demo"
REPO = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/test/service"
CONFIG = dict(
    AWS_REGION=REGION,
    InstallerRoleArn=ROLE + "install",
    OnboardingMode="APPLY",
    ClusterArn="ecs",
    ExecutionRoleArn=ROLE + "ecs",
    StackRoleArn=ROLE + "cf",
    SubnetIds="subnet",
    SecurityGroupIds="sg",
    DatabaseProxyHost="proxy",
    DatabaseName="test",
    SecretsKmsKeyArn="kms",
    WorkerImage="image",
)


@pytest.fixture
def plan(monkeypatch):
    monkeypatch.setattr(aws, "FILES", FILES)
    p = dict(
        target=TARGET,
        cluster=CLUSTER,
        installer_role=ROLE + "install",
        inspector_role=ROLE + "inspect",
        namespaces=["orders"],
        repositories=[REPO],
        policy_key="a" * 64,
    )
    for k in aws.KINDS:
        p[k] = dict(
            status="NEW",
            owned=True,
            role=None,
            secret=f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:{k}",
        )
    return p


@pytest.mark.parametrize("kind", aws.KINDS)
def test_installer_equivalent_to_bootstrap(kind):
    assert [o for _, o in aws.controls(kind, ["orders"])] == manifests(kind, "orders")


@pytest.mark.parametrize(
    "change",
    [
        {"namespaces": ["default"]},
        {"namespaces": ["kube-system"]},
        {"namespaces": ["orders", "orders"]},
        {"repositories": [REPO + "/*"]},
        {"repositories": [REPO.replace(REGION, "us-east-1")]},
        {"target": "invalid"},
        {"installer_role": ROLE + "other"},
        {"inspector_role": ROLE + "install"},
        {"cluster": CLUSTER.replace(ACCOUNT, "222222222222")},
    ],
)
def test_exact_scope(plan, change):
    with pytest.raises(PreparationError):
        aws.verify_scope(plan | change, REGION, ROLE + "install")


def test_plan_is_discovery_only(plan):
    with (
        patch.object(runner, "query", return_value=[{"plan": plan}]) as query,
        patch.object(runner, "install") as install,
    ):
        assert runner.reconcile(TARGET, CONFIG | {"OnboardingMode": "PLAN"}) == "WOULD_ENROLL"
        assert query.call_args.args[1] == [TARGET, False]
        install.assert_not_called()


def test_policy_drift_before_register(plan):
    with (
        patch.object(
            runner, "query", side_effect=[[{"plan": plan}], [{"plan": plan | {"policy_key": "new"}}]]
        ) as q,
        patch.object(runner, "install", return_value=["a", "p"]),
        patch.object(runner.boto3, "Session"),
    ):
        with pytest.raises(PreparationError, match="ONBOARDING_CHANGED"):
            runner.reconcile(TARGET, CONFIG)
        assert q.call_count == 2


def test_scan_continues_and_sanitizes():
    with (
        patch.object(runner, "query", return_value=[{"target": "one"}, {"target": "two"}]),
        patch.object(runner, "reconcile", side_effect=[Exception("secret"), "PROVISIONING"]),
        patch.object(runner, "report") as report,
    ):
        runner.scan(CONFIG, Mock(is_set=lambda: False))
        assert [x.args[-1] for x in report.call_args_list] == ["CHECK_FAILED", "PROVISIONING", "POLL_OK"]


def cluster():
    data = {
        "/api/v1/namespaces/orders": {
            "metadata": {"name": "orders"},
            "kind": "Namespace",
            "status": {"phase": "Active"},
        }
    }

    def get(path, allow_missing=False):
        if path in (aws.BASE + "clusterrolebindings", aws.BASE + "rolebindings"):
            kind = "ClusterRoleBinding" if "clusterrole" in path else "RoleBinding"
            return {"metadata": {}, "items": [o for o in data.values() if o["kind"] == kind]}
        return data.get(path) if allow_missing else data[path]

    def create(path, obj):
        value = deepcopy(obj)
        if value["kind"] == "ValidatingAdmissionPolicy":
            value["metadata"]["generation"] = 1
            value["status"] = {"observedGeneration": 1, "typeChecking": {}}
        key = path + "/" + value["metadata"]["name"]
        assert key not in data
        data[key] = value

    return data, get, create


def test_controls_and_missing_only_repair(plan):
    data, get, create = cluster()
    aws.install_controls(get, create, plan["namespaces"])
    aws.check_existing_access(get, plan["namespaces"])
    assert len(data) == 15
    key = aws.BASE + "namespaces/orders/rolebindings/navigan-staging-preflight"
    del data[key]
    calls = Mock(side_effect=create)
    aws.install_controls(get, calls, plan["namespaces"])
    aws.install_controls(get, calls, plan["namespaces"])
    assert key in data and calls.call_count == 1
    data[key]["subjects"][0]["name"] = "other"
    with pytest.raises(PreparationError):
        aws.check_existing_access(get, plan["namespaces"])
    with pytest.raises(PreparationError):
        aws.install_controls(get, calls, plan["namespaces"])
    assert calls.call_count == 1


def test_legacy_and_guard_drift(plan):
    data, get, create = cluster()
    data["/api/v1/namespaces/kube-system/configmaps/aws-auth"] = {
        "data": {"mapRoles": "navigan-staging-preflight"}
    }
    with pytest.raises(PreparationError, match="LEGACY"):
        aws.check_existing_access(get, plan["namespaces"])
    path, obj = next(aws.controls("admission", []))
    create(path, obj)
    data[path + "/" + obj["metadata"]["name"]]["spec"]["failurePolicy"] = "Ignore"
    with pytest.raises(PreparationError, match="POLICY_DRIFT"):
        aws.install_controls(get, create, ["orders"])
    assert not any(aws.BASE in k for k in data)


def sar(path, obj):
    assert path.endswith("/subjectaccessreviews")
    attr = obj["spec"]["resourceAttributes"]
    return {
        "allowed": attr["verb"] == "get"
        and (
            attr.get("name") == "orders"
            or (attr.get("namespace") == "orders" and attr["resource"] != "secrets")
        )
    }


@pytest.mark.parametrize(
    "response", [{"allowed": True}, {"allowed": False}, {"allowed": False, "evaluationError": "unknown"}]
)
def test_preflight_extra_permission_or_missing_grant(response):
    with pytest.raises(PreparationError):
        aws.verify_preflight_permissions(lambda *_: response, ["orders"])
    aws.verify_preflight_permissions(sar, ["orders"])


def test_pagination_and_extra_access():
    eks = Mock()
    eks.get_paginator.return_value.paginate.return_value = [
        {"accessEntries": []},
        {"accessEntries": ["unknown"]},
    ]
    eks.describe_access_entry.return_value = {"accessEntry": {"kubernetesGroups": [aws.INSPECTOR]}}
    with pytest.raises(PreparationError):
        aws.access_entries(eks, "test", {})


def test_first_install_then_verify_and_reconcile(plan):
    data, get, create = cluster()
    cf, eks = Mock(), Mock()
    session = Mock()
    session.client.side_effect = lambda name, **kwargs: {"eks": eks, "cloudformation": cf}[name]
    assigned = {}
    eks.get_paginator.return_value.paginate.side_effect = lambda **kw: [{"accessEntries": list(assigned)}]
    eks.describe_access_entry.side_effect = lambda **kw: {"accessEntry": assigned[kw["principalArn"]]}
    eks.list_associated_access_policies.return_value = {"associatedAccessPolicies": []}

    def entry(**kw):
        assigned[kw["principalArn"]] = kw

    eks.create_access_entry.side_effect = entry
    stacks = {}

    def describe(StackName):
        if StackName not in stacks:
            raise ClientError(
                {"Error": {"Code": "ValidationError", "Message": "Stack does not exist"}}, "DescribeStacks"
            )
        return {"Stacks": [stacks[StackName]]}

    def add(**kw):
        name = kw["StackName"]
        kind = name[-1]
        role = ROLE + "ng-" + TARGET + "-" + kind + "-worker"
        key = "ValidatorRoleArn" if kind == "a" else "StagingPreflightRoleArn"
        params = {p["ParameterKey"]: p["ParameterValue"] for p in kw["Parameters"]}
        assert params["ReadinessProbes"] == "true" and params["TargetId"] == TARGET
        assert "ng-${TargetId}-" + kind + "-worker" in kw["TemplateBody"]
        if kind == "p":
            assert (
                params["ApprovedRepositoryArns"] == f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/test/service"
            )
            assert params["VerificationEnabled"] == "true"
        else:
            assert params["UseScopedValidatorRegistry"] == "true"
        stacks[name] = kw | dict(
            StackStatus="CREATE_COMPLETE", Outputs=[{"OutputKey": key, "OutputValue": role}]
        )

    cf.describe_stacks.side_effect = describe
    cf.create_stack.side_effect = add
    cf.get_template.side_effect = lambda StackName, **kw: stacks[StackName]

    def post(endpoint, tls, token, path, obj):
        if obj["kind"] == "SubjectAccessReview":
            return sar(path, obj)
        return create(path, obj)

    with (
        patch.object(aws, "identity"),
        patch.object(aws, "private_get", return_value=get),
        patch.object(aws, "post_control", side_effect=post),
        patch.object(aws, "resolve_private_eks_target", return_value=("endpoint", None)),
    ):
        assert aws.install(session, plan, CONFIG, Mock()) is None
        assert len(stacks) == 2 and not assigned
        assert aws.install(session, plan, CONFIG, Mock()) is None
        assert len(assigned) == 3
        roles = aws.install(session, plan, CONFIG, Mock())
        assert roles == [ROLE + "ng-" + TARGET + "-" + x + "-worker" for x in ("a", "p")]
        for kind, role in zip(aws.KINDS, roles):
            plan[kind].update(role=role, status="ENABLED")
        assert aws.install(session, plan, CONFIG, Mock()) == roles
        assert cf.create_stack.call_count == 2 and eks.create_access_entry.call_count == 3
        assert all(call.args[0] in {"eks", "cloudformation"} for call in session.client.call_args_list)
        next(iter(stacks.values()))["RoleARN"] = "foreign"
        with pytest.raises(PreparationError, match="STACK_CONFLICT"):
            aws.install(session, plan, CONFIG, Mock())


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Disposable PostgreSQL required")
def test_scoped_onboarding_database():
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        try:
            for name in ("roles.sql", "readiness_roles.sql", "onboarding_roles.sql"):
                db.execute((ROOT / "database/bootstrap" / name).read_text())
            db.execute((ROOT / "tests/sql/readiness_onboarding.sql").read_text())
        finally:
            db.rollback()
