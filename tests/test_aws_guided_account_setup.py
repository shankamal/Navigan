import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "infrastructure/bootstrap/aws-account-setup-v1.0.0"
spec = importlib.util.spec_from_file_location("guided_setup", SOURCE / "prepare-account.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)
ACCOUNT = "123456789012"
CUSTOMER = "CUS-001"
REGION = "ap-south-1"
EXTERNAL = "never-print-this-private-external-id"
ROLE_ARNS = ["arn:aws:iam::999999999999:role/Status", "arn:aws:iam::999999999999:role/Cluster"]


def resource(type_, name, action="no-op", after=None, before=None, index=None):
    address = f"{type_}.{name}"
    if index is not None:
        address += f"[{json.dumps(index)}]"
    return {
        "mode": "managed",
        "type": type_,
        "name": name,
        "address": address,
        "index": index,
        "change": {
            "actions": [action] if isinstance(action, str) else action,
            "after": after or {},
            "before": before or {},
        },
    }


def plan(kind="base", extras=(), action="no-op"):
    v = {"customer_account_id": ACCOUNT, "region": REGION, "customer_id": CUSTOMER, "external_id": EXTERNAL}
    if kind == "base":
        v["navigan_connector_roles"] = dict(zip(("automatic", "manual"), ROLE_ARNS))
    else:
        v["navigan_runtime_role_arns"] = ROLE_ARNS[::-1]
    return {
        "complete": True,
        "applyable": True,
        "variables": {k: {"value": val} for k, val in v.items()},
        "resource_changes": [resource(t, n, action) for t, n in sorted(setup.REQUIRED[kind])] + list(extras),
    }


def test_exact_source_only_zip_contains_both_versions():
    target = ROOT / "frontend/public/downloads/navigan-aws-account-setup-v1.0.0.zip"
    downloads = target.parent
    with ZipFile(target) as bundle:
        expected = {"README.md", "prepare-account.py"}
        for prefix, filename in (
            ("base", "navigan-aws-customer-bootstrap-v1.1.7.zip"),
            ("executor", "navigan-aws-fargate-installer-v1.0.0.zip"),
        ):
            with ZipFile(downloads / filename) as original:
                for name in original.namelist():
                    expected.add(f"{prefix}/{name}")
                    assert bundle.read(f"{prefix}/{name}") == original.read(name)
        assert set(bundle.namelist()) == expected
        for name in ("README.md", "prepare-account.py"):
            assert bundle.read(name) == (SOURCE / name).read_bytes()


@pytest.mark.parametrize("kind", ["base", "executor"])
def test_no_op_reuses_state(kind):
    assert setup.review_plan(plan(kind), kind, ACCOUNT, REGION, CUSTOMER) == []


@pytest.mark.parametrize("action", [["delete"], ["delete", "create"], ["create", "delete"], ["forget"]])
def test_reject_destructive_action(action):
    p = plan()
    p["resource_changes"][0]["change"]["actions"] = action
    with pytest.raises(setup.ReviewError, match="Destructive"):
        setup.review_plan(p, "base", ACCOUNT, REGION, CUSTOMER)


@pytest.mark.parametrize(
    "key,value", [("customer_account_id", "111111111111"), ("region", "us-east-1"), ("customer_id", "OTHER")]
)
def test_wrong_scope(key, value):
    p = plan()
    p["variables"][key]["value"] = value
    with pytest.raises(setup.ReviewError, match="does not match"):
        setup.review_plan(p, "base", ACCOUNT, REGION, CUSTOMER)


def test_unrelated_state_and_import_cannot_be_silently_adopted():
    p = plan(extras=[resource("aws_eks_cluster", "other")])
    with pytest.raises(setup.ReviewError, match="outside"):
        setup.review_plan(p, "base", ACCOUNT, REGION, CUSTOMER)
    p = plan()
    p["resource_changes"][0]["change"]["importing"] = {"id": "some-role"}
    with pytest.raises(setup.ReviewError, match="outside"):
        setup.review_plan(p, "base", ACCOUNT, REGION, CUSTOMER)


def test_customer_tag_and_disappeared_resource():
    p = plan()
    p["resource_changes"][0]["change"]["before"] = {"tags": {"NaviganCustomerId": "OTHER"}}
    with pytest.raises(setup.ReviewError, match="different Navigan customer"):
        setup.review_plan(p, "base", ACCOUNT, REGION, CUSTOMER)
    p = plan()
    p["resource_drift"] = [resource("aws_iam_role", "navigan", "delete")]
    with pytest.raises(setup.ReviewError, match="disappeared"):
        setup.review_plan(p, "base", ACCOUNT, REGION, CUSTOMER)


def test_same_runtime_binding_and_private_value():
    b, e = plan(), plan("executor")
    setup.check_binding(b, e)
    e["variables"]["external_id"]["value"] = "other-private-value"
    with pytest.raises(setup.ReviewError, match="same existing provisioning") as exc:
        setup.check_binding(b, e)
    assert EXTERNAL not in str(exc.value) and "other-private-value" not in str(exc.value)
    e = plan("executor")
    e["variables"]["navigan_runtime_role_arns"]["value"] = [ROLE_ARNS[0]]
    with pytest.raises(setup.ReviewError, match="same two approved"):
        setup.check_binding(b, e)


def test_aggregate_live_conflicts_and_unavailable_reads():
    b = plan(
        extras=[
            resource("aws_iam_role", "eks_cluster", "create", {"name": "ExistingEks"}),
            resource("aws_kms_alias", "eks", "create", {"name": "alias/navigan"}),
        ]
    )
    e = plan(
        "executor",
        extras=[
            resource(
                "aws_security_group",
                "installer",
                "create",
                {"name": "NaviganFargateInstaller", "vpc_id": "vpc-one"},
                index="vpc-one",
            )
        ],
    )
    calls = []

    def aws(*cmd):
        calls.append(cmd[:2])
        if cmd[:2] == ("iam", "list-roles"):
            return {"Roles": [{"RoleName": "ExistingEks"}]}
        if cmd[:2] == ("kms", "list-aliases"):
            raise setup.ReviewError("AccessDenied confidential context")
        return {
            "SecurityGroups": [
                {
                    "GroupName": "ExistingInstaller",
                    "Tags": [{"Key": "Purpose", "Value": "PrivateClusterGitOpsBootstrap"}],
                }
            ]
        }

    issues = setup.conflicts([b, e], aws)
    assert len(issues) == 3
    assert "outside" in issues[0] and "unable to verify" in issues[1] and "reuse" in issues[2]
    assert "confidential" not in str(issues)
    assert calls == [("iam", "list-roles"), ("kms", "list-aliases"), ("ec2", "describe-security-groups")]


def test_new_iam_policy_uses_planned_role_without_policy_read():
    b = plan(
        extras=[
            resource("aws_iam_role", "eks_cluster", "create", {"name": "NewEks"}),
            resource(
                "aws_iam_role_policy_attachment",
                "eks_cluster",
                "create",
                {"role": "NewEks", "policy_arn": "policy"},
            ),
        ]
    )

    def aws(*cmd):
        assert cmd == ("iam", "list-roles")
        return {"Roles": []}

    assert setup.conflicts([b], aws) == []


def test_active_executor_task_and_existing_log_group_detected():
    e = plan("executor")
    for r in e["resource_changes"]:
        if r["type"] in {"aws_ecs_cluster", "aws_ecs_task_definition", "aws_cloudwatch_log_group"}:
            r["change"] = {
                "actions": ["create"],
                "after": {"name": "NaviganBootstrap", "family": "NaviganPlatformBootstrap"},
            }

    def aws(*cmd):
        return {
            ("ecs", "describe-clusters"): {"clusters": [{"status": "ACTIVE"}], "failures": []},
            ("ecs", "list-task-definitions"): {
                "taskDefinitionArns": [
                    "arn:aws:ecs:region:account:task-definition/NaviganPlatformBootstrap:1"
                ]
            },
            ("logs", "describe-log-groups"): {"logGroups": [{"logGroupName": "NaviganBootstrap"}]},
        }[cmd[:2]]

    assert len(setup.conflicts([e], aws)) == 3


def test_state_separation_same_remote_state_and_different_local_paths(tmp_path):
    a, b = tmp_path / "base", tmp_path / "executor"
    for d in (a, b):
        d.mkdir()
    assert setup.state_identity(a) != setup.state_identity(b)
    for d in (a, b):
        metadata = d / ".terraform"
        metadata.mkdir()
        (metadata / "terraform.tfstate").write_text(
            json.dumps({"backend": {"type": "s3", "config": {"bucket": "test", "key": "same"}}})
        )
    assert setup.state_identity(a) == setup.state_identity(b)


def test_verified_non_root_and_credentials_bridge(monkeypatch):
    with pytest.raises(setup.ReviewError, match="non-root"):
        setup.caller(lambda *_: {"Account": ACCOUNT, "Arn": f"arn:aws:iam::{ACCOUNT}:root"}, ACCOUNT)
    setup.caller(
        lambda *_: {"Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/Admin/session"}, ACCOUNT
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "wrong-env")
    env = setup.safe_env("authorized", REGION)
    assert "AWS_ACCESS_KEY_ID" not in env

    def aws(*cmd):
        assert cmd == ("configure", "export-credentials", "--format", "process")
        return {"AccessKeyId": "temporary", "SecretAccessKey": "private", "SessionToken": "session"}

    child = setup.terraform_env(aws, env)
    assert child["AWS_ACCESS_KEY_ID"] == "temporary" and "AWS_ACCESS_KEY_ID" not in env


def test_one_review_both_plans_and_redacted_report(tmp_path, monkeypatch):
    base, executor, output = [tmp_path / name for name in ("base", "executor", "review")]
    for d in (base, executor, output):
        d.mkdir()
    calls = []

    def build(kind, directory, destination, aws, env):
        calls.append(kind)
        (destination / f"{kind}.tfplan").write_bytes(kind.encode())
        return plan(kind)

    monkeypatch.setattr(setup, "build_plan", build)

    def aws(*cmd):
        pytest.fail(f"No resource create: unexpected AWS call {cmd}")

    report = setup.preview(
        SimpleNamespace(
            account=ACCOUNT, customer=CUSTOMER, region=REGION, base_dir=base, executor_dir=executor
        ),
        aws,
        {},
        output,
    )
    assert calls == ["base", "executor"]
    assert report["status"] == "REVIEW_REQUIRED" and not report["findings"]
    assert all(len(r["planSha256"]) == 64 for r in report["modules"].values())
    assert EXTERNAL not in (output / "review.json").read_text()


def test_preview_continues_independent_plan_after_first_failure(tmp_path, monkeypatch):
    calls = []

    def build(kind, *_args):
        calls.append(kind)
        raise setup.ReviewError(f"{kind} unavailable")

    monkeypatch.setattr(setup, "build_plan", build)
    report = setup.preview(
        SimpleNamespace(
            account=ACCOUNT, customer=CUSTOMER, region=REGION, base_dir=tmp_path, executor_dir=tmp_path
        ),
        None,
        {},
        tmp_path,
    )
    assert calls == ["base", "executor"] and len(report["findings"]) == 2
    assert report["status"] == "BLOCKED"


def test_only_init_validate_plan_show_never_apply_or_import(tmp_path, monkeypatch):
    calls = []

    def run(command, cwd, env, timeout, label, private_log=None):
        calls.append(command)
        return json.dumps(plan()).encode() if command[1:3] == ["show", "-json"] else b""

    monkeypatch.setattr(setup, "run", run)
    setup.build_plan(
        "base", tmp_path, tmp_path, lambda *_: {"AccessKeyId": "temporary", "SecretAccessKey": "secret"}, {}
    )
    assert [cmd[1] for cmd in calls] == ["init", "validate", "plan", "show"]
    assert all(
        "-upgrade" not in cmd and "-migrate-state" not in cmd and "-reconfigure" not in cmd for cmd in calls
    )


REGISTRY = "999999999999"
IMAGE = f"{REGISTRY}.dkr.ecr.{REGION}.amazonaws.com/connector@sha256:" + "a" * 64
NODE = f"arn:aws:iam::{ACCOUNT}:role/ApprovedNode"


@pytest.mark.parametrize("case,expected", [
    ("exact", "OBSERVED"), ("absent", "UNKNOWN"), ("wrong_role", "UNKNOWN"),
    ("deny", "UNKNOWN"), ("wrong_digest", "UNKNOWN"), ("wrong_account", "UNKNOWN"),
    ("denied_read", "UNKNOWN"), ("conditional", "UNKNOWN"),
    ("exact_condition", "OBSERVED"), ("extra_condition", "UNKNOWN"), ("other_condition", "UNKNOWN"),
])
def test_registry_review_exact_owner_digest_and_consumer_role(case, expected):
    calls = []

    def aws(*command):
        calls.append(command[:2])
        if command[:2] == ("sts", "get-caller-identity"):
            account = ACCOUNT if case == "wrong_account" else REGISTRY
            return {"Account": account, "Arn": f"arn:aws:iam::{account}:user/Reviewer"}
        if command[:2] == ("ecr", "describe-images"):
            return {"imageDetails": [{"imageDigest": "sha256:" + ("b" if case == "wrong_digest" else "a") * 64}]}
        if command[:2] == ("ecr", "get-repository-policy"):
            if case == "denied_read":
                raise setup.ReviewError("private detail")
            if case == "absent":
                return {"repositoryPolicyMissing": True}
            statements = [{
                "Effect": "Allow", "Principal": {"AWS": NODE if case != "wrong_role" else NODE + "Other"},
                "Action": list(setup.PULL_ACTIONS),
            }]
            if case == "deny":
                statements.append({"Effect": "Deny", "Action": "*"})
            if case == "conditional":
                statements[0]["Condition"] = {"StringEquals": {"aws:SourceVpc": "vpc-other"}}
            if case in {"exact_condition", "extra_condition", "other_condition"}:
                statements[0]["Principal"] = {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}
                statements[0]["Condition"] = {
                    "ArnEquals": {"aws:PrincipalArn": NODE + ("Other" if case == "other_condition" else "")}
                }
                if case == "extra_condition":
                    statements[0]["Condition"]["StringEquals"] = {"aws:SourceVpc": "vpc-other"}
            return {"policyText": json.dumps({"Statement": statements})}
        pytest.fail("Unexpected write or unrelated call")

    report = setup.registry_review(IMAGE, NODE, lambda region: aws)
    assert report["status"] == expected and report["runtimePull"] == "NOT_VERIFIED"
    assert "private detail" not in json.dumps(report)
    if case in {"absent", "wrong_role", "conditional"}:
        assert report["proposedStatement"]["Principal"] == {"AWS": NODE}
        assert set(report["proposedStatement"]["Action"]) == set(setup.PULL_ACTIONS)
    if case == "exact_condition":
        assert "proposedStatement" not in report
    if case == "wrong_account":
        assert calls == [("sts", "get-caller-identity")]


def test_registry_plan_multiple_roles_requires_actual_selection():
    p = plan()
    p["variables"]["eks_node_role_arns"] = {"value": [NODE, NODE + "Two"]}
    args = SimpleNamespace(account=ACCOUNT, region=REGION, connector_image=IMAGE)
    assert setup.registry_dependencies(args, {"base": p}, None)["connector"]["status"] == "UNKNOWN"
    args.node_role = NODE
    assert setup.registry_dependencies(args, {"base": p}, None)["connector"]["consumerRole"] == NODE
    args.node_role = NODE + "Unapproved"
    assert "consumerRole" not in setup.registry_dependencies(args, {"base": p}, None)["connector"]


def test_execution_identity_grant_exact_repository_and_authorization_token():
    policy = {"Statement": [
        {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
        {"Effect": "Allow", "Action": list(setup.PULL_ACTIONS),
         "Resource": f"arn:aws:ecr:{REGION}:{REGISTRY}:repository/connector"},
    ]}
    p = plan("executor")
    execution = next(r for r in p["resource_changes"] if r["type"] == "aws_iam_role_policy" and r["name"] == "execution")
    execution["change"]["after"]["policy"] = json.dumps(policy)
    assert setup.planned_execution_pull(p, IMAGE)
    assert not setup.planned_execution_pull(p, IMAGE.replace("/connector@", "/other@"))
    policy["Statement"].pop(0)
    execution["change"]["after"]["policy"] = json.dumps(policy)
    assert not setup.planned_execution_pull(p, IMAGE)


def test_existing_node_pull_policy_is_observed_not_effective():
    p = plan()
    p["variables"]["eks_node_role_arns"] = {"value": [NODE]}
    args = SimpleNamespace(account=ACCOUNT, region=REGION, connector_image=IMAGE)
    def customer_aws(*command):
        assert command == ("iam", "list-attached-role-policies", "--role-name", "ApprovedNode")
        return {"AttachedPolicies": [{"PolicyArn": "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryPullOnly"}]}
    report = setup.registry_dependencies(args, {"base": p}, None, customer_aws)["connector"]
    assert report["identityPolicyEvidence"] == "ATTACHED_PULL_POLICY_OBSERVED"
    assert report["runtimePull"] == "NOT_VERIFIED"
