from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock
from zipfile import ZipFile
import json

import pytest
from botocore.exceptions import ClientError

from navigan.modules.cluster_management import bootstrap_access as access, handler
from navigan.modules.cluster_management.connector_installation import ConnectorInstaller
from navigan.modules.cluster_management.repository import Repository
from navigan.modules.cluster_management.service import Service
from navigan.modules.environment_management.bootstrap_access import connector_inventory
from navigan.shared.access import EffectiveAccess, Scope
from navigan.shared.errors import ApiError
from test_cluster import row, repository, platform_request, LOCAL_FUNCTION, PLATFORM_FUNCTION

AUTO = "arn:aws:iam::111111111111:role/Stack/Status"
MANUAL = "arn:aws:iam::111111111111:role/Stack/Cluster"
ACCOUNT = "123456789012"
CREDS = dict(AccessKeyId="private-key", SecretAccessKey="private-secret", SessionToken="private-token")


def test_package_exact_source_without_local_state():
    source = Path("infrastructure/bootstrap/aws-customer-v1.1.7")
    downloads = Path("frontend/public/downloads")
    versioned = downloads / "navigan-aws-customer-bootstrap-v1.1.7.zip"
    assert versioned.read_bytes() == (downloads / "navigan-aws-customer-bootstrap.zip").read_bytes()
    with ZipFile(versioned) as archive:
        assert sorted(archive.namelist()) == [
            "BOOTSTRAP-VERSION.txt", "CUSTOMER-INSTRUCTIONS.md", "README.md", "connector.tf",
            "main.tf", "terraform.tfvars.example", "variables.tf", "versions.tf",
        ]
        for name in archive.namelist():
            assert archive.read(name) == (source / name).read_bytes()
    policy = (source / "main.tf").read_text()
    assert 'variable = "sts:RoleSessionName"' in policy
    assert "var.discovery_external_id != var.external_id" in policy
    assert "length(distinct(local.provisioning_callers)) == 4" in policy
    # RE2 rejects counted repetitions above 1000. Keep the STS limit separate.
    assert "try(length(var.external_id) >= 2 && length(var.external_id) <= 1224, false) &&" in policy
    assert 'can(regex("^[A-Za-z0-9_+=,.@:/-]+$", var.external_id))' in policy
    assert "var.customer_account_id == data.aws_caller_identity.current.account_id" in policy
    assert "RestrictConnectorSessions" in policy and "RestrictStatusSessions" in policy
    assert "aws_security_group" not in policy and "aws_eks_cluster" not in policy


@pytest.mark.parametrize("principals,expected", [
    ([AUTO, MANUAL], ("LISTED", "LISTED")), ([AUTO], ("LISTED", "NOT_LISTED")),
    ([MANUAL], ("NOT_LISTED", "LISTED")), (["*"], ("NOT_LISTED", "NOT_LISTED")),
])
def test_inventory(monkeypatch, principals, expected):
    monkeypatch.setenv("NAVIGAN_STATUS_ROLE_ARN", AUTO)
    monkeypatch.setenv("NAVIGAN_CLUSTER_ROLE_ARN", MANUAL)
    iam = MagicMock()
    role = {"Arn": f"arn:aws:iam::{ACCOUNT}:role/NaviganProvisioningRole",
            "Tags": [{"Key": "NaviganCustomerId", "Value": "customer"}],
            "AssumeRolePolicyDocument": {"Statement": [
                {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": principals},
                 "Condition": {"StringEquals": {"sts:ExternalId": "private-external"}}},
                {"Effect": "Deny", "Action": "sts:AssumeRole", "Principal": {"AWS": [AUTO, MANUAL]}}]}}
    iam.get_role.return_value = {"Role": role}
    report = connector_inventory(iam, ACCOUNT, "customer")
    assert (report["automatic"], report["manual"]) == expected
    assert "private" not in str(report)
    assert connector_inventory(iam, ACCOUNT, "other")["manual"] == "UNVERIFIED"
    iam.get_role.side_effect = RuntimeError("private")
    assert connector_inventory(iam, ACCOUNT, "customer")["automatic"] == "UNVERIFIED"
    monkeypatch.setenv("NAVIGAN_CLUSTER_ROLE_ARN", AUTO)
    assert "roles" not in connector_inventory(iam, ACCOUNT, "customer")


def target(legacy=False):
    cluster = row("PLAN_READY")
    cluster.update(provider_execution_id="project:plan", plan_sha256="b"*64)
    repo = repository("PLATFORM_ARCHITECT", cluster, missing_cluster=not legacy)
    if not legacy:
        cluster["configuration"]["blueprintName"] = "environment-default"
        cluster["external_id_secret_arn"] = platform_request(repo)["externalIdSecretArn"]
    repo.pinned_environment_snapshot.return_value = repo.active_environment_snapshot.return_value
    repo.pinned_environment_snapshot.return_value[0].update(status="ACTIVE", customer_status="ACTIVE")
    return repo, cluster, LOCAL_FUNCTION if legacy else PLATFORM_FUNCTION


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("which", ["automatic", "manual", "status", "success", "secret", "timeout"])
def test_distinct_installer_roles_and_session_names(monkeypatch, legacy, which):
    repo, cluster, fn = target(legacy)
    sts, secrets = MagicMock(), MagicMock()
    secrets.get_secret_value.return_value = {"SecretString": "private-external"}
    denied = ClientError({"Error": {"Code": "AccessDenied", "Message": "private"}}, "AssumeRole")
    if which == "secret":
        secrets.get_secret_value.side_effect = denied
    ok = {"Credentials": CREDS}
    sts.assume_role.side_effect = [
        denied if which == "automatic" else ok, denied if which == "manual" else ok,
        TimeoutError() if which == "timeout" else denied if which == "status" else ok,
    ]
    monkeypatch.setattr(access, "ConnectorInstaller", lambda: ConnectorInstaller(sts, secrets))
    cluster["workflow"]["bootstrapAccess"] = access.automatic_evidence(
        repo, cluster, fn, cluster["plan_sha256"], cluster["provider_execution_id"])
    report = access.review(repo, cluster, fn)
    assert "private" not in json.dumps(report)
    assert "private" not in json.dumps(cluster["workflow"])
    if which == "secret":
        assert set(report[key] for key in ("manual", "status", "automaticAtPlan")) == {"UNVERIFIED"}
        sts.assume_role.assert_not_called()
    else:
        assert report["automaticAtPlan"] == ("DENIED" if which == "automatic" else "VERIFIED")
        assert report["manual"] == ("DENIED" if which == "manual" else "VERIFIED")
        assert report["status"] == {"timeout": "UNVERIFIED", "status": "DENIED"}.get(which, "VERIFIED")
        assert [call.kwargs["RoleSessionName"] for call in sts.assume_role.call_args_list] == [
            "NaviganConnector-CLU-test", "NaviganConnector-CLU-test", "NaviganStatus-CLU-test"]
    repo.request_connector_install.assert_not_called()


@pytest.mark.parametrize("bad", ["customer", "role", "secret", "platform", "inactive", "region"])
def test_wrong_binding_never_reads_a_secret(monkeypatch, bad):
    repo, cluster, fn = target()
    environment, snapshot = repo.pinned_environment_snapshot.return_value
    if bad == "customer":
        cluster["customer_id"] = "other"
    if bad == "role":
        cluster["provisioning_role_arn"] = cluster["provisioning_role_arn"].replace(ACCOUNT, "222222222222")
    if bad == "secret":
        cluster["external_id_secret_arn"] = cluster["external_id_secret_arn"][:-1] + "X"
    if bad == "platform":
        fn = LOCAL_FUNCTION
    if bad == "inactive":
        environment["customer_status"] = "SUSPENDED"
    if bad == "region":
        snapshot["configuration"]["location"] = {}
    constructors = MagicMock()
    monkeypatch.setattr(access, "ConnectorInstaller", constructors)
    assert access.review(repo, cluster, fn)["manual"] == "UNVERIFIED"
    constructors.assert_not_called()


@pytest.mark.parametrize("problem", ["missing", "automatic", "manual", "status", "buildId",
                                    "planSha256", "environmentVersion"])
def test_certification_alone_cannot_start_apply(monkeypatch, plan_evidence, problem):
    repo, cluster, fn = target()
    plan_evidence(cluster)
    installer = MagicMock()
    installer.session.return_value = CREDS
    monkeypatch.setattr(access, "ConnectorInstaller", lambda: installer)
    proof = access.automatic_evidence(repo, cluster, fn, cluster["plan_sha256"], cluster["provider_execution_id"])
    assert proof["automatic"] == "VERIFIED"
    if problem != "missing":
        cluster["workflow"]["bootstrapAccess"] = proof
        if problem in {"manual", "status"}:
            denied = ApiError(409, "CONNECTOR_ROLE_ACCESS_DENIED", "private")
            installer.session.side_effect = [denied, CREDS] if problem == "manual" else [CREDS, denied]
        else:
            proof[problem] = "invalid"
    runner = MagicMock()
    with pytest.raises(ApiError) as error:
        Service(repo, "test", runner).change("CLU-test", "apply", {"version": 1}, function_arn=fn)
    assert error.value.code in {"AUTOMATIC_BOOTSTRAP_UNVERIFIED", "BOOTSTRAP_ACCESS_DENIED"}
    runner.start.assert_not_called()


@pytest.mark.parametrize("state", ["ACTIVE", "BOOTSTRAP_FAILED", "BOOTSTRAPPING"])
def test_no_reenrollment_or_git_on_denial(state):
    repo, cluster, fn = target()
    cluster["status"] = state
    installer, app = MagicMock(), MagicMock()
    installer.session.side_effect = ApiError(409, "CONNECTOR_ROLE_ACCESS_DENIED", "private")
    with pytest.raises(ApiError):
        Repository.request_connector_install(repo, "CLU-test", "token", "reason", "ref", installer, app,
                                             function_arn=fn)
    repo.db.execute.assert_not_called()
    app.commit_files.assert_not_called()
    installer.start.assert_not_called()


@pytest.mark.parametrize("permission,customer,code", [(True,"CUS-test",200), (False,"CUS-test",403),
                                                      (True,"another",403)])
def test_route_authorization_and_cache(monkeypatch, permission, customer, code):
    repo, cluster, fn = target()
    evaluator = MagicMock()
    evaluator.evaluate.return_value = EffectiveAccess(
        "user", "User", 1, frozenset({"cluster.access.manage"} if permission else set()),
        (Scope("CUSTOMER", customer),))
    monkeypatch.setattr(handler, "AccessEvaluator", lambda _: evaluator)
    monkeypatch.setattr(handler, "transaction", lambda: nullcontext(None))
    monkeypatch.setattr(handler, "Repository", lambda *_: repo)
    check = MagicMock(return_value={"version":1, "manual":"DENIED"})
    monkeypatch.setattr(handler, "review_bootstrap_access", check)
    event = {"rawPath":"/api/v1/clusters/CLU-test/bootstrap-access",
             "requestContext":{"http":{"method":"GET"},"authorizer":{"jwt":{"claims":{
                 "sub":"user","roles":["PLATFORM_ARCHITECT"],"customer_ids":[customer]}}}}}
    response = handler.lambda_handler(event, MagicMock(invoked_function_arn=fn))
    assert response["statusCode"] == code
    assert response["headers"]["Cache-Control"] == "no-store"
    assert check.call_count == (code == 200)


@pytest.mark.parametrize("state", ["ACTIVE", "BOOTSTRAP_FAILED", "BOOTSTRAPPING"])
def test_approved_start_uses_verified_credentials_once_per_path(monkeypatch, state):
    repo, cluster, fn = target()
    cluster["status"] = state
    cluster["workflow"]["platformBootstrap"] = {"installerStatus": "SUCCEEDED", "executionId": "old"}
    installer, app = MagicMock(), MagicMock()
    installer.session.return_value = CREDS
    installer.start.return_value = {"executionId": "new", "status": "RUNNING", "secretArn": "reference"}
    repo.db.execute.return_value.fetchone.return_value = None
    repo.system_repository_access.return_value = {
        "repository_url": "https://example.org/test", "repository_name": "test",
        "installation_id": "mock", "organization_login": "team",
    }
    app.commit_files.return_value = {"branch": "main", "revision": "revision"}
    app.repository_token.return_value = {"token": "private-repo-token", "expiresAt": "2030-01-01T00:00:00Z"}
    monkeypatch.setattr("navigan.modules.cluster_management.repository.render_system_repository",
                        MagicMock(return_value={}))
    outcome = Repository.request_connector_install(repo, "CLU-test", "token", "reason", "ref", installer,
                                                    app, function_arn=fn)
    assert outcome["executionId"] == "new"
    assert installer.session.call_count == (1 if state == "BOOTSTRAPPING" else 2)
    assert installer.start.call_count == app.commit_files.call_count == 1
    assert installer.start.call_args.kwargs["prepared"] is CREDS
    assert "private" not in str(repo.db.execute.call_args_list)
    assert "installerStatus" not in str(repo.db.execute.call_args_list)


def test_new_cluster_registers_initial_build_for_callback():
    repo, cluster, _ = target()
    cluster["status"] = "APPROVED"
    cluster["terraform_module_version"] = "1.1.0"
    runner = MagicMock()
    runner.start.return_value = "project:fresh", "executions/fresh"
    Service(repo, "correlation", runner)._start_initial_plan(cluster, {})
    execution = cluster["workflow"]["currentExecution"]
    assert (execution["mode"], execution["buildId"]) == ("plan", "project:fresh")
    assert "bootstrapAccess" not in cluster["workflow"]


def test_installer_tag_scope_matches_runtime_and_customer_schema():
    from fnmatch import fnmatchcase
    import re

    module = Path("infrastructure/bootstrap/aws-customer-v1.1.7")
    body = (module / "main.tf").read_text().split(
        'data "aws_iam_policy_document" "provisioning" {', 1
    )[1]
    statements = body.split("\n  statement {")[1:]
    connector, poller, guard = statements[:3]

    def actions(block, key):
        bracket = re.search(rf"\b{key}\s*=\s*\[([^\]]*)\]", block)
        return set(re.findall(r'"([^"]+)"', bracket[1]))

    assert actions(connector, "not_actions") == {
        "eks:DescribeCluster", "eks:DescribeAccessEntry", "eks:CreateAccessEntry",
        "eks:TagResource", "eks:ListAssociatedAccessPolicies", "eks:AssociateAccessPolicy",
        "ec2:DescribeSecurityGroups", "ec2:AuthorizeSecurityGroupIngress",
        "secretsmanager:CreateSecret", "secretsmanager:TagResource", "secretsmanager:DeleteSecret",
        "codebuild:StartBuild", "codebuild:BatchGetBuilds", "kms:GenerateDataKey",
    }
    assert actions(poller, "not_actions") == {"codebuild:BatchGetBuilds"}
    for block, session in [(connector, "Connector"), (poller, "Status"), (guard, "Connector")]:
        assert re.search(r'effect\s*=\s*"Deny"', block)
        assert 'variable = "aws:userid"' in block and 'test     = "StringLike"' in block
        assert actions(block, "values") == {f"*:Navigan{session}-*"}
    assert actions(guard, "actions") == {"eks:TagResource"}
    template, = actions(guard, "not_resources")
    assert "eks:TagResource" in actions(statements[5], "actions")
    for partition, region, account in [("aws", "ap-south-1", ACCOUNT), ("aws", "us-west-2", "222222222222")]:
        pattern = (template.replace("${data.aws_partition.current.partition}", partition)
                   .replace("${var.region}", region).replace("${var.customer_account_id}", account))
        prefix = f"arn:{partition}:eks:{region}:{account}:"
        entry = f"{prefix}access-entry/one/role/{account}/NaviganClusterInstallerRole/uuid"
        assert fnmatchcase(entry, pattern)
        assert fnmatchcase(entry.replace("/one/", "/two/"), pattern)
        for wrong in (prefix + "cluster/one", prefix + "nodegroup/one/ng/id",
                      entry.replace("ClusterInstallerRole", "OtherRole"),
                      entry.replace("/role/", "/user/"), entry.replace(region, "eu-central-1"),
                      entry.replace(account, "999999999999", 1),
                      entry.replace(f"/{account}/", "/999999999999/")):
            assert not fnmatchcase(wrong, pattern)

    eks = MagicMock()
    eks.exceptions.ResourceNotFoundException = KeyError
    eks.describe_access_entry.side_effect = KeyError()
    arn = f"arn:aws:iam::{ACCOUNT}:role/NaviganClusterInstallerRole"
    ConnectorInstaller._ensure_cluster_access(eks, "sample", arn, "aws", "CLU-test")
    eks.create_access_entry.assert_called_once_with(
        clusterName="sample", principalArn=arn, type="STANDARD",
        tags={"ManagedBy": "Navigan", "NaviganClusterId": "CLU-test"},
    )


def test_connector_key_scope_matches_create_secret_and_build_role():
    from fnmatch import fnmatchcase
    import ast
    import re

    body = Path("infrastructure/bootstrap/aws-customer-v1.1.7/main.tf").read_text().split(
        'data "aws_iam_policy_document" "provisioning" {', 1
    )[1]
    blocks = body.split("\n  statement {")[1:]
    rules = blocks[3:5]
    assert len(rules) == 2
    for rule in rules:
        assert re.search(r'effect\s*=\s*"Deny"', rule)
        assert re.search(r'actions\s*=\s*\["kms:GenerateDataKey"\]', rule)
        assert re.search(r'resources\s*=\s*\["\*"\]', rule)
        assert rule.count('condition {') == 2
        assert 'variable = "aws:userid"' in rule and '"*:NaviganConnector-*"' in rule
    assert 'test     = "StringNotEquals"' in rules[0] and 'variable = "kms:ViaService"' in rules[0]
    assert 'test     = "StringNotLike"' in rules[1] and 'variable = "kms:EncryptionContext:SecretARN"' in rules[1]
    assert 'kms:Decrypt' not in body and 'kms:GenerateDataKey*' not in body
    for region, account in [("ap-south-1", ACCOUNT), ("us-east-2", "222222222222")]:
        service, pattern = [
            re.findall(r'values\s*=\s*\["([^"]+)"\]', rule)[-1]
            .replace("${data.aws_partition.current.partition}", "aws")
            .replace("${data.aws_partition.current.dns_suffix}", "amazonaws.com")
            .replace("${var.region}", region).replace("${var.customer_account_id}", account)
            for rule in rules
        ]
        assert service == f"secretsmanager.{region}.amazonaws.com"
        secret = f"arn:aws:secretsmanager:{region}:{account}:secret:navigan/connectors/CLU-123/KCC-abc-abcdef"
        assert fnmatchcase(secret, pattern)
        assert fnmatchcase(secret.replace("123/KCC", "other/KCC"), pattern)
        for bad in (secret.replace(region, "eu-west-2"), secret.replace(account, "999999999999"),
                    secret.replace("connectors", "provisioning"), secret.replace("KCC-", "other-"), ""):
            assert not fnmatchcase(bad, pattern)
    mod = ast.parse(Path("src/navigan/modules/cluster_management/connector_installation.py").read_text())
    calls = {node.func.attr: node for node in ast.walk(mod)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert calls["create_secret"].lineno < calls["start_build"].lineno
    assert {kw.arg for kw in calls["create_secret"].keywords} == {"Name", "Description", "SecretString", "Tags"}
    installer = Path("infrastructure/bootstrap/aws-connector-installer-v1.0.0")
    build = (installer / "buildspec.yml").read_text()
    assert "aws secretsmanager get-secret-value" in build and "aws secretsmanager delete-secret" in build
    control = (installer / "main.tf").read_text()
    for action in ("CreateSecret", "TagResource", "DeleteSecret", "GetSecretValue"):
        assert f'"secretsmanager:{action}"' in control
