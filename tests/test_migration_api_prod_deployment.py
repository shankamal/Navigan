"""Scope, rollback and packaging checks for the production migration API release."""
import base64
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prod_api", ROOT / "scripts/deploy-migration-api-prod.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def config():
    return {"Role": f"arn:aws:iam::{release.ACCOUNT}:role/ProdApiRole"}


def reference():
    return {"AuthorizerId": "production-jwt", "AuthorizationScopes": ["navigan/api"], "Target": "integrations/prod"}


def workspace():
    return {"WorkspaceBucketName": "production-workspace", "WorkspaceKmsKeyArn": "production-key"}


def original():
    return {"Parameters": {"DatabaseName": {"Type": "String"}}, "Resources": {
        "MigrationFunction": {"Type": "AWS::Lambda::Function", "Properties": {"Code": {"S3Bucket": "old"},
            "Role": "original-role-reference", "Runtime": "python3.12", "Layers": ["original-ca-layer"],
            "VpcConfig": {"SubnetIds": ["production-private"]}, "Environment": {"Variables": {"DB_NAME": "navigan"}}}},
        "MigrationConnectorFunction": {"Type": "AWS::Lambda::Function", "Properties": {"Code": {"S3Bucket": "connector-original"}}},
        "MigrationFunctionRole": {"Type": "AWS::IAM::Role", "Properties": {"AssumeRolePolicyDocument": {"existing": "trust"}}},
        "MigrationIntegration": {"Type": "AWS::ApiGatewayV2::Integration", "Properties": {"IntegrationUri": "original"}},
        "ExistingRoute": {"Type": "AWS::ApiGatewayV2::Route", "Properties": {"RouteKey": "GET /api/v1/migrations/{migrationId}"}},
    }, "Outputs": {"existing": {"Value": "unchanged"}}}


def build(template=None, routes=None, env=None):
    return release.child_template(template or original(), config(), "production-api", reference(), routes or [],
        env or {"DB_NAME": "navigan", "OIDC_EXISTING": "preserve", "DB_SECRET_ARN": "existing-reference"},
        workspace(), {"S3Bucket": "production-workspace", "S3Key": "immutable", "S3ObjectVersion": "version"},
        {"Version": "2012-10-17", "Statement": []})


def test_child_preserves_connector_role_trust_network_runtime_and_existing_routes():
    before = original()
    snapshot = copy.deepcopy(before)
    after = build(before)
    assert before == snapshot
    for logical in ("MigrationConnectorFunction", "MigrationFunctionRole", "MigrationIntegration", "ExistingRoute"):
        assert after["Resources"][logical] == before["Resources"][logical]
    fn = after["Resources"]["MigrationFunction"]["Properties"]
    for key in ("VpcConfig", "Layers", "Runtime", "Role"):
        assert fn[key] == before["Resources"]["MigrationFunction"]["Properties"][key]
    assert fn["Environment"]["Variables"]["DB_SECRET_ARN"] == "existing-reference"
    assert fn["Environment"]["Variables"]["MIGRATION_WORKSPACE_BUCKET"] == "production-workspace"
    assert fn["Environment"]["Variables"]["MIGRATION_SOURCE_FIRST_ENABLED"] == "true"
    assert "MIGRATION_RECOVERY_BUCKET" not in fn["Environment"]["Variables"]
    assert release.POLICY in after["Resources"]["MigrationFunction"]["DependsOn"]
    assert after["Parameters"] == before["Parameters"] and after["Outputs"] == before["Outputs"]


@pytest.mark.parametrize("admission_enabled", [False, True])
def test_every_new_route_inherits_production_jwt_scopes_and_integration(admission_enabled):
    after = build(env={"DB_NAME": "navigan", "MIGRATION_EKS_ADMISSION_ENABLED": str(admission_enabled).lower()})
    assert len(release.ROUTE_IDS) == len(release.ROUTES) + len(release.VALIDATION_ROUTES)
    for route, logical in release.ROUTE_IDS.items():
        if route in release.VALIDATION_ROUTES and not admission_enabled:
            assert logical not in after["Resources"]
            continue
        props = after["Resources"][logical]["Properties"]
        assert props == {"ApiId": "production-api", "RouteKey": route, "AuthorizationType": "JWT", **reference()}
    policy = after["Resources"][release.POLICY]["Properties"]
    assert policy["Roles"] == ["ProdApiRole"]
    permission = after["Resources"][release.PERMISSION]["Properties"]
    assert permission["SourceAccount"] == release.ACCOUNT
    assert permission["SourceArn"].endswith("production-api/v1/*/api/v1/source-clusters*")


@pytest.mark.parametrize("field,value", [("AuthorizationType", "NONE"), ("AuthorizerId", "other-jwt"),
    ("AuthorizationScopes", []), ("Target", "integrations/other")])
def test_existing_artifact_route_with_different_security_or_target_is_rejected(field, value):
    route = {"RouteKey": release.ROUTES[0], "AuthorizationType": "JWT", **reference(), field: value}
    with pytest.raises(RuntimeError, match="protection/integration"):
        build(routes=[route])


def test_existing_matching_route_is_not_duplicated():
    route = {"RouteKey": release.ROUTES[0], "AuthorizationType": "JWT", **reference()}
    assert release.ROUTE_IDS[release.ROUTES[0]] not in build(routes=[route])["Resources"]


def test_adds_missing_validation_actions_using_the_deployed_plan_id_variable():
    keys = release.VALIDATION_ROUTES
    routes = [{"RouteKey": key.replace("{validationPlanId}", "{planId}"),
               "AuthorizationType": "JWT", **reference()}
              for key in (keys[0], keys[1], keys[2], keys[6])]
    resources = build(routes=routes, env={"DB_NAME": "navigan", "MIGRATION_EKS_ADMISSION_ENABLED": "true"})[
        "Resources"]
    for key in (keys[0], keys[1], keys[2], keys[6]):
        assert release.ROUTE_IDS[key] not in resources
    for key in keys[3:6]:
        assert resources[release.ROUTE_IDS[key]]["Properties"]["RouteKey"] == key.replace(
            "{validationPlanId}", "{planId}")


def test_dev_database_cannot_be_promoted_as_prod():
    with pytest.raises(RuntimeError, match="database identity"):
        build(env={"DB_NAME": "navigan_dev"})


def test_parent_only_changes_migration_template_url():
    before = {"Parameters": {"preserve": {}}, "Resources": {
        "MigrationManagement": {"Type": "AWS::CloudFormation::Stack", "Properties": {"TemplateURL": "old", "Parameters": {"preserve": "value"}}},
        "Customers": {"Type": "AWS::CloudFormation::Stack", "Properties": {"TemplateURL": "customer-original"}},
        "Authentication": {"Type": "AWS::Cognito::UserPool", "Properties": {"existing": "auth"}},
    }}
    expected = copy.deepcopy(before)
    expected["Resources"]["MigrationManagement"]["Properties"]["TemplateURL"] = "new-versioned-url"
    assert release.parent_template(before, "new-versioned-url") == expected
    assert before["Resources"]["MigrationManagement"]["Properties"]["TemplateURL"] == "old"


@pytest.mark.parametrize("template", ["unparsed: yaml", {"Resources": {"Function": {"Type": "AWS::Serverless::Function"}}}, {}])
def test_unprocessed_or_invalid_templates_are_rejected(template):
    with pytest.raises(RuntimeError):
        release.body(template)


def test_processed_json_is_supported():
    assert release.body(json.dumps(original())) == original()


def resource(logical, kind, action="Modify", **extra):
    return {"ResourceChange": {"LogicalResourceId": logical, "ResourceType": kind, "Action": action, "Replacement": "False", **extra}}


class ChangeSets:
    def __init__(self, root=None, child=None):
        self.root = root if root is not None else [resource("MigrationManagement", "AWS::CloudFormation::Stack", ChangeSetId="nested")]
        self.child = child if child is not None else [resource("MigrationFunction", "AWS::Lambda::Function")]

    def describe_change_set(self, ChangeSetName, **kwargs):
        if ChangeSetName == "root":
            return {"Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE", "StackName": release.PARENT, "Changes": self.root}
        assert ChangeSetName == "nested"
        return {"StackId": f"arn:aws:cloudformation:{release.REGION}:{release.ACCOUNT}:stack/{release.PARENT}-MigrationManagement-example/id", "Changes": self.child}


def test_hierarchy_accepts_only_scoped_migration_update():
    root, child = release.inspect_plan(ChangeSets(), "root")
    assert len(root) == len(child) == 1


@pytest.mark.parametrize("changes", [[], [resource("CustomerManagement", "AWS::CloudFormation::Stack", ChangeSetId="nested")],
    [resource("MigrationManagement", "AWS::CloudFormation::Stack", Replacement="True", ChangeSetId="nested")],
    [resource("MigrationManagement", "AWS::CloudFormation::Stack")],
    [resource("MigrationManagement", "AWS::CloudFormation::Stack", ChangeSetId="nested"), resource("Identity", "AWS::Cognito::UserPool")]])
def test_hierarchy_rejects_unrelated_parent_changes(changes):
    with pytest.raises(RuntimeError):
        release.inspect_plan(ChangeSets(root=changes), "root")


@pytest.mark.parametrize("changes", [[], [resource("MigrationConnectorFunction", "AWS::Lambda::Function")],
    [resource("MigrationFunctionRole", "AWS::IAM::Role")], [resource("MigrationFunction", "AWS::Lambda::Function", action="Remove")],
    [resource("MigrationFunction", "AWS::Lambda::Function", action="Add")],
    [resource("MigrationFunction", "AWS::Lambda::Function", Replacement="Conditional")],
    [resource("MigrationFunction", "AWS::Lambda::Function", ChangeSetId="unexpected-nesting")]])
def test_hierarchy_rejects_connector_trust_deletion_replacement_or_empty_changes(changes):
    with pytest.raises(RuntimeError):
        release.inspect_plan(ChangeSets(child=changes), "root")


def test_package_preserves_original_dependencies_and_replaces_only_authorized_modules(monkeypatch, tmp_path):
    source = tmp_path / "checkout"
    modules = source / "src" / release.PREFIX
    modules.mkdir(parents=True)
    for name in ("handler.py", "service.py", "repository.py", "artifact_workspace.py", "workspace_export.py", "workspace_worker.py", "image_worker.py"):
        (modules / name).write_text("RELEASE = 'new'\n")
    github = source / "src/navigan/modules/cluster_management/github_app.py"
    github.parent.mkdir(parents=True)
    github.write_text("RELEASE = 'new'\n")
    archive = tmp_path / "original.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for name in ("handler.py", "service.py", "repository.py"):
            package.writestr(release.PREFIX + name, b"old")
        package.writestr("psycopg/dependency.py", b"unchanged")
        package.writestr("navigan/modules/customer_management/service.py", b"unchanged customer")
        package.writestr(release.PREFIX + "__pycache__/handler.cpython-312.pyc", b"old bytecode")
        package.writestr("navigan/modules/cluster_management/__pycache__/github_app.cpython-312.pyc", b"old GitHub bytecode")
    def download(command):
        assert command[-1] == "PyYAML==6.0.2" and "312" in command and "manylinux2014_x86_64" in command
        with zipfile.ZipFile(tmp_path / "wheels/PyYAML-test.whl", "w") as wheel:
            wheel.writestr("yaml/__init__.py", b"pinned YAML")
    monkeypatch.setattr(release.subprocess, "check_call", download)
    target = release.package_api(archive, tmp_path, source)
    with zipfile.ZipFile(target) as package:
        assert package.read("psycopg/dependency.py") == b"unchanged"
        assert package.read("navigan/modules/customer_management/service.py") == b"unchanged customer"
        assert package.read(release.PREFIX + "handler.py") == b"RELEASE = 'new'\n"
        assert package.read("yaml/__init__.py") == b"pinned YAML"
        assert not any(n.endswith(".pyc") for n in package.namelist())


def test_versioned_upload_enforces_prod_owner_and_kms():
    calls = []
    client = SimpleNamespace(put_object=lambda **kw: calls.append(kw) or {"VersionId": "exact/version+"})
    session = SimpleNamespace(client=lambda name: client)
    code, url = release.upload(session, workspace(), None, "migration-api.zip", b"artifact")
    assert calls[0]["ExpectedBucketOwner"] == release.ACCOUNT
    assert calls[0]["ServerSideEncryption"] == "aws:kms"
    assert calls[0]["SSEKMSKeyId"] == "production-key"
    assert hashlib.sha256(b"artifact").hexdigest() in code["S3Key"]
    assert code["S3ObjectVersion"] == "exact/version+" and "versionId=exact%2Fversion%2B" in url


def test_unversioned_upload_is_not_accepted():
    session = SimpleNamespace(client=lambda name: SimpleNamespace(put_object=lambda **kw: {}))
    with pytest.raises(RuntimeError, match="versioned"):
        release.upload(session, workspace(), None, "migration-api.zip", b"artifact")


@pytest.mark.parametrize("allowlist", ['["*"]', '{}', '[123]'])
def test_registry_policy_rejects_wildcards_or_invalid_allowlist(allowlist):
    with pytest.raises(RuntimeError, match="allowlist"):
        release.policy_document(None, {"SOURCE_REGISTRY_ALLOWED_ROLE_ARNS": allowlist})


def test_deployment_policy_does_not_change_trust_or_source_node_permissions():
    doc = release.policy_document(None, {})
    actions = {a for statement in doc["Statement"] for a in statement["Action"]}
    assert actions == {"sts:AssumeRole", "secretsmanager:CreateSecret", "secretsmanager:PutSecretValue", "secretsmanager:GetSecretValue"}
    assert "ssm:SendCommand" not in actions


def test_execute_rejects_changed_api_before_cloud_mutation(tmp_path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"format": 1, "account": release.ACCOUNT, "region": release.REGION,
        "changeSet": f"arn:aws:cloudformation:{release.REGION}:{release.ACCOUNT}:changeSet/prod/id",
        "parentStamp": "before", "function": "prod", "revision": "old", "originalCodeSha256": "old"}))
    cfn = SimpleNamespace(describe_stacks=lambda **kw: {"Stacks": [{"StackStatus": "UPDATE_COMPLETE", "LastUpdatedTime": "before"}]},
                          execute_change_set=lambda **kw: pytest.fail("Executed a stale release"))
    clients = {"sts": SimpleNamespace(get_caller_identity=lambda: {"Account": release.ACCOUNT}), "cloudformation": cfn,
        "lambda": SimpleNamespace(get_function_configuration=lambda **kw: {"FunctionArn": f"arn:aws:lambda:{release.REGION}:{release.ACCOUNT}:function:{release.PARENT}-api", "RevisionId": "changed", "CodeSha256": "changed"})}
    with pytest.raises(RuntimeError, match="changed since preparation"):
        release.execute(SimpleNamespace(client=lambda name: clients[name]), path)


def test_default_readiness_does_not_upload_or_create_change_sets(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["release"])
    monkeypatch.setattr(release, "check_checkout", lambda: None)
    monkeypatch.setattr(release.storage, "preflight", lambda s: {"role": "ProdApiRole"})
    monkeypatch.setattr(release.storage, "verify_storage", lambda *a: workspace())
    monkeypatch.setattr(release, "runtime", lambda *a: ({}, config(), "production-api", reference(), [],
        {"DB_NAME": "navigan"}, {}, original()))
    paginator = SimpleNamespace(paginate=lambda **kw: [{"PolicyNames": []}])
    fake = SimpleNamespace(client=lambda name: SimpleNamespace(get_paginator=lambda operation: paginator))
    monkeypatch.setattr(release.boto3, "Session", lambda **kw: fake)
    monkeypatch.setattr(release, "upload", lambda *a: pytest.fail("Uploaded during read-only readiness"))
    assert release.main() == 0


def test_layout_activation_stops_before_uploads_if_collectors_are_not_ready(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setattr(sys,'argv',['release','--prepare','--workspace-layout-version','2'])
    monkeypatch.setattr(release,'check_checkout',lambda:None)
    monkeypatch.setattr(release.storage,'preflight',lambda s:{'role':'ProdApiRole'})
    monkeypatch.setattr(release.storage,'verify_storage',lambda *args:workspace())
    monkeypatch.setattr(release,'runtime',lambda *args:({},config(),'production-api',reference(),[],{'DB_NAME':'navigan'},{},original()))
    fake=object();monkeypatch.setattr(release.boto3,'Session',lambda **kwargs:fake)
    gate=Mock(side_effect=RuntimeError('Collectors must be upgraded first'));monkeypatch.setattr(release,'verify_layout_ready',gate)
    upload=Mock();monkeypatch.setattr(release,'upload',upload)
    with pytest.raises(RuntimeError,match='Collectors must be upgraded'):release.main()
    gate.assert_called_once_with(fake);upload.assert_not_called()


def dependency_templates():
    return {"Resources": {
        "MigrationIntegration": {"Type": "AWS::ApiGatewayV2::Integration", "Properties": {
            "IntegrationType": "AWS_PROXY", "IntegrationUri": {"Fn::GetAtt": ["MigrationFunction", "Arn"]}, "ApiId": "prod-api"}},
        "GetMigrationRoute": {"Type": "AWS::ApiGatewayV2::Route", "Properties": {
            "AuthorizationType": "JWT", "AuthorizerId": "prod-jwt", "AuthorizationScopes": ["navigan/api"],
            "Target": {"Fn::Join": ["/", ["integrations", {"Ref": "MigrationIntegration"}]]}}},
        "MigrationInvokePermission": {"Type": "AWS::Lambda::Permission", "Properties": {
            "Action": "lambda:InvokeFunction", "Principal": "apigateway.amazonaws.com",
            "FunctionName": {"Ref": "MigrationFunction"}, "SourceArn": "prod-migration-only"}},
    }}


@pytest.mark.parametrize("logical", ["MigrationIntegration", "GetMigrationRoute", "MigrationInvokePermission"])
def test_identical_api_dependencies_can_be_reevaluated(logical):
    before = dependency_templates()
    kind = before["Resources"][logical]["Type"]
    assert release.unchanged_api_dependency(resource(logical, kind)["ResourceChange"], before, copy.deepcopy(before))


@pytest.mark.parametrize("logical,field,value", [
    ("MigrationIntegration", "IntegrationUri", "different-lambda"),
    ("MigrationIntegration", "ApiId", "different-api"),
    ("GetMigrationRoute", "AuthorizationType", "NONE"),
    ("GetMigrationRoute", "AuthorizationScopes", []),
    ("GetMigrationRoute", "Target", "integrations/other"),
    ("MigrationInvokePermission", "Principal", "*"),
    ("MigrationInvokePermission", "SourceArn", "*"),
])
def test_dependency_exception_rejects_any_property_change(logical, field, value):
    before = dependency_templates()
    after = copy.deepcopy(before)
    after["Resources"][logical]["Properties"][field] = value
    assert not release.unchanged_api_dependency(resource(logical, before["Resources"][logical]["Type"])["ResourceChange"], before, after)


@pytest.mark.parametrize("change", [resource("MigrationIntegration", "AWS::ApiGatewayV2::Integration", Replacement="True"),
    resource("MigrationIntegration", "AWS::ApiGatewayV2::Integration", action="Remove"),
    resource("MigrationIntegration", "AWS::ApiGatewayV2::Integration", action="Add")])
def test_dependency_exception_never_allows_replacement_or_recreation(change):
    before = dependency_templates()
    assert not release.unchanged_api_dependency(change["ResourceChange"], before, before)


def test_unchanged_non_migration_route_is_still_rejected():
    before = dependency_templates()
    before["Resources"]["GetMigrationRoute"]["Properties"]["Target"] = {"Ref": "MigrationConnectorIntegration"}
    assert not release.unchanged_api_dependency(resource("GetMigrationRoute", "AWS::ApiGatewayV2::Route")["ResourceChange"], before, before)


def test_scope_inspection_proves_dependency_equality_from_both_aws_templates():
    class CFN(ChangeSets):
        def __init__(self):
            super().__init__(child=[resource("MigrationFunction", "AWS::Lambda::Function"),
                resource("MigrationIntegration", "AWS::ApiGatewayV2::Integration"),
                resource("GetMigrationRoute", "AWS::ApiGatewayV2::Route")])
            self.template_calls = []
        def get_template(self, **kwargs):
            self.template_calls.append(kwargs)
            return {"TemplateBody": dependency_templates()}
    cfn = CFN()
    release.inspect_plan(cfn, "root")
    assert len(cfn.template_calls) == 2
    assert "ChangeSetName" not in cfn.template_calls[0]
    assert cfn.template_calls[1]["ChangeSetName"] == "nested"


def test_scope_inspection_rejects_actual_integration_change():
    class CFN(ChangeSets):
        def get_template(self, **kwargs):
            template = dependency_templates()
            if kwargs.get("ChangeSetName"):
                template["Resources"]["MigrationIntegration"]["Properties"]["IntegrationUri"] = "changed"
            return {"TemplateBody": template}
    with pytest.raises(RuntimeError, match="dependency definition changed"):
        release.inspect_plan(CFN(child=[resource("MigrationIntegration", "AWS::ApiGatewayV2::Integration")]), "root")


@pytest.mark.parametrize("branch,api_only,same_revision,accepted", [
    ("feature/restore-white-ui-ebs-csi", True, True, True),
    ("feature/restore-white-ui-ebs-csi", True, False, False),
    ("feature/restore-white-ui-ebs-csi", False, True, False),
    ("unreviewed-branch", True, True, False),
    ("main", False, True, True),
])
def test_reviewed_migration_api_branch(
        monkeypatch, branch, api_only, same_revision, accepted):

    def git_output(command, **kwargs):
        if command[1:3] == ["branch", "--show-current"]:
            return branch
        if command[1:] == ["rev-parse", "HEAD"]:
            return "reviewed-commit"
        if command[1] == "rev-parse":
            return "reviewed-commit" if same_revision else "other-commit"
        if command[1] == "status":
            return ""
        pytest.fail(f"Unexpected command: {command}")

    monkeypatch.setattr(
        release.storage.subprocess, "check_output", git_output
    )

    if accepted:
        if api_only:
            release.check_checkout()
        else:
            release.storage.check_checkout()
    else:
        with pytest.raises(RuntimeError):
            if api_only:
                release.check_checkout()
            else:
                release.storage.check_checkout()


@pytest.mark.parametrize("pair,expected", list(release.REVIEWED_LAYOUT2_PACKAGES.items()))
@pytest.mark.parametrize("current_layout,target_layout,known,allowed", [
    ("2", "2", True, True),
    ("1", "2", True, False),
    ("2", "1", True, False),
    ("2", "2", False, False),
])
def test_reviewed_existing_layout_release(
        pair, expected, current_layout, target_layout, known, allowed):
    plan = {
        "workspaceLayoutVersion": target_layout,
        "originalCodeSha256": pair[0],
        "newCodeSha256": pair[1] if known else "unknown",
    }
    current = {"Environment": {"Variables": {
        "MIGRATION_WORKSPACE_LAYOUT_VERSION": current_layout
    }}}
    assert release.reviewed_collector_sha(plan, current) == (
        expected if allowed else None
    )


def collector_transition_plan(tmp_path):
    plan = {
        "format": 1, "account": release.ACCOUNT, "region": release.REGION,
        "changeSet": f"arn:aws:cloudformation:{release.REGION}:{release.ACCOUNT}:changeSet/prod/id",
        "parentStamp": "before", "function": release.PARENT + "-api", "revision": "old-api",
        "originalCodeSha256": "baseline-api", "newCodeSha256": "new-package",
        "workspaceLayoutVersion": "2", "workspaceBucket": "workspace",
        "collectorTransition": {
            "sourceRevision": "commit", "imageSourceSha": "a" * 64,
            "repositoryRevision": "old-worker", "repositoryCodeSha256": "baseline-worker",
            "repositorySchedule": "ENABLED",
        },
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    return path, plan


@pytest.mark.parametrize("failure", [None, "checkout", "schedule", "artifact", "gate"])
def test_collector_transition_checks_run_before_api_execution(monkeypatch, tmp_path, failure):
    path, plan = collector_transition_plan(tmp_path)
    layout = {"MIGRATION_WORKSPACE_LAYOUT_VERSION": "2", "DB_NAME": "navigan",
              "MIGRATION_SOURCE_FIRST_ENABLED": "true", "MIGRATION_WORKSPACE_BUCKET": "workspace"}
    current = {"FunctionArn": f"arn:aws:lambda:{release.REGION}:{release.ACCOUNT}:function:{plan['function']}",
               "RevisionId": "old-api", "CodeSha256": "baseline-api", "Environment": {"Variables": layout}}
    updated = {**current, "CodeSha256": "new-package", "LastUpdateStatus": "Successful"}
    cfn = Mock()
    cfn.describe_stacks.return_value = {"Stacks": [{"StackStatus": "UPDATE_COMPLETE", "LastUpdatedTime": "before"}]}
    clients = {"sts": SimpleNamespace(get_caller_identity=lambda: {"Account": release.ACCOUNT}),
               "cloudformation": cfn, "lambda": SimpleNamespace(get_function_configuration=Mock(side_effect=[current, updated]))}
    session = SimpleNamespace(client=clients.__getitem__)
    monkeypatch.setattr(release, "inspect_plan", lambda *args: (["root"], []))
    monkeypatch.setattr(release, "repository_schedule", lambda s: "DISABLED" if failure == "schedule" else "ENABLED")
    checks = {}
    for key, name in (("checkout", "verify_transition_checkout"), ("artifact", "verify_reviewed_artifact"), ("gate", "verify_layout_ready")):
        checks[key] = Mock(side_effect=RuntimeError(key) if failure == key else None)
        monkeypatch.setattr(release, name, checks[key])

    if failure:
        with pytest.raises(RuntimeError, match=failure):
            release.execute(session, path)
        cfn.execute_change_set.assert_not_called()
    else:
        release.execute(session, path)
        checks["artifact"].assert_called_once_with(session, cfn, plan, ["root"])
        checks["gate"].assert_called_once_with(session, expected_collector_sha="a" * 64, expected_lambda_packages={
            plan["function"]: ("old-api", "baseline-api"),
            release.PARENT + "-workspace-repositories": ("old-worker", "baseline-worker"),
        })
        cfn.execute_change_set.assert_called_once_with(ChangeSetName=plan["changeSet"])


@pytest.mark.parametrize("worker_sha,schedule,expected_error", [
    ("new-package", "ENABLED", None),
    ("baseline-worker", "ENABLED", "reviewed package"),
    ("new-package", "DISABLED", "schedule differs"),
])
def test_collector_transition_postcheck_requires_both_packages_and_preserved_schedule(
        monkeypatch, tmp_path, worker_sha, schedule, expected_error):
    path, plan = collector_transition_plan(tmp_path)
    monkeypatch.setattr(release, "verify_transition_checkout", Mock())
    monkeypatch.setattr(release, "verify_layout_ready", Mock())
    monkeypatch.setattr(release, "repository_schedule", lambda s: schedule)

    def configuration(FunctionName):
        return {"CodeSha256": "new-package" if FunctionName == plan["function"] else worker_sha,
                "LastUpdateStatus": "Successful", "Environment": {"Variables": {"MIGRATION_WORKSPACE_LAYOUT_VERSION": "2"}}}

    session = SimpleNamespace(client=lambda name: SimpleNamespace(get_function_configuration=configuration))
    if expected_error:
        with pytest.raises(RuntimeError, match=expected_error):
            release.verify_collector_transition(session, path)
    else:
        release.verify_collector_transition(session, path)


def test_scoped_validator_template_updates_only_code_and_keeps_dispatch_disabled():
    before = original()
    properties = before["Resources"]["MigrationFunction"]["Properties"]
    properties["Environment"]["Variables"][release.VALIDATOR_FLAGS[0]] = "false"
    code = {"S3Bucket": "prod", "S3Key": "candidate", "S3ObjectVersion": "version"}
    expected = copy.deepcopy(before)
    expected["Resources"]["MigrationFunction"]["Properties"]["Code"] = code
    assert release.scoped_validator_template(before, code) == expected
    assert properties["Code"] != code


@pytest.mark.parametrize("flag", (*release.VALIDATOR_FLAGS, "MIGRATION_EKS_ADMISSION_TARGET_ID"))
def test_scoped_validator_foundation_rejects_active_dispatch_or_fixed_target(flag):
    before = original()
    before["Resources"]["MigrationFunction"]["Properties"]["Environment"]["Variables"][flag] = "true"
    with pytest.raises(RuntimeError, match="requires disabled dispatch"):
        release.scoped_validator_template(before, {"S3Bucket": "candidate"})


def test_scoped_validator_packaging_preserves_unrelated_members(tmp_path):
    old = tmp_path / "prod.zip"
    modules = set(release.SCOPED_VALIDATOR_MODULES) - {"validation_registrations"}
    untouched = {
        release.PREFIX + "image_worker.py": b"existing collector",
        release.PREFIX + "__pycache__/image_worker.cpython-312.pyc": b"collector bytecode",
        "navigan/shared/handler.py": b"existing dependency",
    }
    with zipfile.ZipFile(old, "w") as archive:
        for name, content in untouched.items():
            archive.writestr(name, content)
        for module in modules:
            archive.writestr(release.PREFIX + module + ".py", b"old source")
            archive.writestr(release.PREFIX + "__pycache__/" + module + ".cpython-312.pyc", b"old bytecode")
    with zipfile.ZipFile(release.package_scoped_validator(old, tmp_path)) as package:
        names = set(untouched) | {release.PREFIX + module + ".py" for module in release.SCOPED_VALIDATOR_MODULES}
        assert set(package.namelist()) == names
        for name, content in untouched.items():
            assert package.read(name) == content
        for name in names - set(untouched):
            assert package.read(name) == (ROOT / "src" / name).read_bytes()


@pytest.mark.parametrize("failure", [None, "missing", "drift", "gap", "login"])
def test_scoped_validator_database_checks_ledger_and_role_prerequisites(failure):
    session = Mock()
    cluster = f"arn:aws:rds:{release.REGION}:{release.ACCOUNT}:cluster:aws-infra-platform-db"
    session.client.return_value.describe_db_clusters.return_value = {
        "DBClusters": [{"DBClusterArn": cluster, "HttpEndpointEnabled": True}],
    }
    names = release.SCOPED_VALIDATOR_MIGRATIONS
    checksums = {
        name: hashlib.sha256((ROOT / "database/migrations" / name).read_text().encode()).hexdigest()
        for name in names
    }
    ledger = {name: checksums[name] for name in names[:2]}
    roles = {release.SCOPED_VALIDATOR_ROLES[0]: failure == "login"}
    if failure == "missing":
        ledger.pop(names[0])
    elif failure == "drift":
        ledger[names[1]] = "changed"
    elif failure == "gap":
        ledger[names[3]] = checksums[names[3]]
    session.client.return_value.execute_statement.return_value = {
        "formattedRecords": json.dumps([{"database": "navigan", "ledger": json.dumps(ledger), "roles": roles}]),
    }
    if failure:
        expected = {"missing": "prerequisite", "drift": "checksum drift", "gap": "ledger has a gap", "login": "NOLOGIN"}
        with pytest.raises(RuntimeError, match=expected[failure]):
            release.scoped_validator_database(session, "secret-reference")
    else:
        plan = release.scoped_validator_database(session, "secret-reference")
        assert plan == {
            "database": "navigan", "migrations": checksums, "pending": list(names[2:]),
            "missingGroupRoles": [release.SCOPED_VALIDATOR_ROLES[1]],
        }
        request = session.client.return_value.execute_statement.call_args.kwargs
        assert request["database"] == "navigan"
        assert request["sql"].startswith("SELECT")
    session.client.return_value.begin_transaction.assert_not_called()


def test_scoped_validator_change_set_excludes_route_and_policy_updates():
    changes = [
        resource("MigrationFunction", "AWS::Lambda::Function"),
        resource(release.POLICY, "AWS::IAM::Policy"),
    ]
    with pytest.raises(RuntimeError, match="only the MigrationFunction code"):
        release.inspect_plan(ChangeSets(child=changes), "root", function_only=True)


@pytest.mark.parametrize("blocked", ["pending", "missingGroupRoles", None])
def test_scoped_validator_execution_requires_database_foundation(monkeypatch, tmp_path, blocked):
    path, plan = collector_transition_plan(tmp_path)
    plan.pop("collectorTransition")
    plan["originalCodeSha256"] = release.SCOPED_VALIDATOR_API_BASELINE
    baseline = {"migrations": {"036.sql": "reviewed"}, "pending": ["036.sql"], "missingGroupRoles": []}
    plan["scopedValidatorFoundation"] = {"sourceRevision": "commit", "database": baseline}
    path.write_text(json.dumps(plan))
    env = {"MIGRATION_WORKSPACE_LAYOUT_VERSION": "2", "DB_NAME": "navigan", "DB_SECRET_ARN": "ref",
           "MIGRATION_SOURCE_FIRST_ENABLED": "true", "MIGRATION_WORKSPACE_BUCKET": "workspace"}
    current = {"FunctionArn": f"arn:aws:lambda:{release.REGION}:{release.ACCOUNT}:function:{plan['function']}",
               "RevisionId": "old-api", "CodeSha256": release.SCOPED_VALIDATOR_API_BASELINE,
               "Environment": {"Variables": env}}
    updated = {**current, "CodeSha256": "new-package", "LastUpdateStatus": "Successful"}
    cfn = Mock()
    cfn.describe_stacks.return_value = {"Stacks": [{"StackStatus": "UPDATE_COMPLETE", "LastUpdatedTime": "before"}]}
    clients = {"sts": SimpleNamespace(get_caller_identity=lambda: {"Account": release.ACCOUNT}),
               "cloudformation": cfn, "lambda": SimpleNamespace(get_function_configuration=Mock(side_effect=[current, updated]))}
    session = SimpleNamespace(client=clients.__getitem__)
    monkeypatch.setattr(release, "inspect_plan", lambda *args, **kwargs: (["root"], []))
    monkeypatch.setattr(release, "check_checkout", Mock())
    monkeypatch.setattr(release, "checkout_revision", lambda: "commit")
    readback = {**baseline, "pending": [], "missingGroupRoles": []}
    if blocked:
        readback[blocked] = ["outstanding prerequisite"]
    monkeypatch.setattr(release, "scoped_validator_database", lambda *args: readback)
    verify_artifact = Mock()
    monkeypatch.setattr(release, "verify_reviewed_artifact", verify_artifact)
    monkeypatch.setattr(release, "verify_layout_ready", Mock())

    if blocked:
        with pytest.raises(RuntimeError, match="database plan"):
            release.execute(session, path)
        cfn.execute_change_set.assert_not_called()
    else:
        release.execute(session, path)
        verify_artifact.assert_called_once_with(session, cfn, plan, ["root"])
        cfn.execute_change_set.assert_called_once_with(ChangeSetName=plan["changeSet"])


def test_activation_template_changes_only_registry_dispatch_flags():
    before = original()
    config = before["Resources"]["MigrationFunction"]["Properties"]
    config["Environment"]["Variables"]["MIGRATION_RUNTIME_VALIDATION_ENABLED"] = "false"
    expected = copy.deepcopy(before)
    expected["Resources"]["MigrationFunction"]["Properties"]["Environment"]["Variables"].update(
        dict.fromkeys(release.VALIDATOR_FLAGS, "true")
    )
    assert release.scoped_activation_template(before) == expected
    assert config["Environment"]["Variables"]["MIGRATION_RUNTIME_VALIDATION_ENABLED"] == "false"


def test_activation_route_check_rejects_missing_and_unowned_routes():
    routes = [{"RouteKey": key, "AuthorizationType": "JWT", **reference()}
              for key in release.VALIDATION_ROUTES]
    release.verify_activation_routes(routes, reference())
    with pytest.raises(RuntimeError, match="validation route"):
        release.verify_activation_routes(routes[:-1], reference())
    routes[-1]["Target"] = "integrations/wrong"
    with pytest.raises(RuntimeError, match="validation route"):
        release.verify_activation_routes(routes, reference())


def test_activation_accepts_deployed_plan_id_variable_with_identical_protection():
    routes = [{"RouteKey": key.replace("{validationPlanId}", "{planId}"),
               "AuthorizationType": "JWT", **reference()} for key in release.VALIDATION_ROUTES]
    release.verify_activation_routes(routes, reference())
    with pytest.raises(RuntimeError, match="Ambiguous production validation route"):
        release.verify_activation_routes(
            [*routes, {**routes[2], "RouteKey": release.VALIDATION_ROUTES[2]}], reference())
    routes[-1]["AuthorizationScopes"] = ["unexpected"]
    with pytest.raises(RuntimeError, match="validation route"):
        release.verify_activation_routes(routes, reference())


@pytest.mark.parametrize("change", [None, "extra", "stale", "namespace", "target", "legacy"])
def test_activation_requires_one_ready_scoped_registration(change):
    target_id = "CLU-" + "a" * 32
    row = {"target_cluster_id": target_id, "adapter": "EKS", "revision": 4,
           "binding_digest": "b" * 64, "namespaces": "{retailflow}", "ready": True}
    rows = [row]
    client = Mock()
    if change == "extra":
        rows.append({**row, "target_cluster_id": "CLU-" + "c" * 32})
    elif change:
        fields = {"stale": ("ready", False), "namespace": ("namespaces", "{retailflow,other}"),
                  "target": ("target_cluster_id", "CLU-" + "c" * 32), "legacy": ("binding_digest", None)}
        key, value = fields[change]
        row[key] = value
    client.execute_statement.return_value = {"formattedRecords": json.dumps(rows)}
    session = SimpleNamespace(client=lambda service: client)
    if change:
        with pytest.raises(RuntimeError, match="(enabled registration|scoped heartbeat)"):
            release.activation_registration(session, "secret-reference", target_id, "retailflow")
    else:
        assert release.activation_registration(session, "secret-reference", target_id, "retailflow") == {
            "targetId": target_id, "namespace": "retailflow", "revision": 4, "bindingDigest": "b" * 64,
        }
    assert client.execute_statement.call_args.kwargs["database"] == "navigan"
    client.begin_transaction.assert_not_called()


def activation_fixture():
    baseline = {
        "format": 1, "account": release.ACCOUNT, "region": release.REGION, "workspaceLayoutVersion": "2",
        "function": release.PARENT + "-MigrationFunction",
        "originalCodeSha256": release.SCOPED_VALIDATOR_API_BASELINE, "newCodeSha256": "reviewed",
        "scopedValidatorFoundation": {"database": {"migrations": {"037.sql": "checksum"}}},
    }
    env = {"DB_NAME": "navigan", "MIGRATION_WORKSPACE_LAYOUT_VERSION": "2",
           "MIGRATION_TARGET_PREPARATION_ENABLED": "true", "DB_SECRET_ARN": "ref",
           "MIGRATION_SOURCE_FIRST_ENABLED": "true", "MIGRATION_WORKSPACE_BUCKET": "workspace"}
    current = {"FunctionName": baseline["function"], "RevisionId": "expected",
               "FunctionArn": f"arn:aws:lambda:{release.REGION}:{release.ACCOUNT}:function:{baseline['function']}",
               "CodeSha256": "reviewed", "Environment": {"Variables": env}}
    return baseline, current


def test_activation_rejects_a_different_package_or_active_legacy_target():
    baseline, current = activation_fixture()
    assert release.verify_activation_baseline(current, baseline) == current["Environment"]["Variables"]
    with pytest.raises(RuntimeError, match="reviewed scoped foundation"):
        release.verify_activation_baseline({**current, "CodeSha256": "unexpected"}, baseline)
    current["Environment"]["Variables"]["MIGRATION_EKS_ADMISSION_TARGET_ID"] = "CLU-" + "a" * 32
    with pytest.raises(RuntimeError, match="no fixed target"):
        release.verify_activation_baseline(current, baseline)


@pytest.mark.parametrize("registration_changed", [False, True])
def test_activation_execution_rechecks_readiness_before_mutation(monkeypatch, tmp_path, registration_changed):
    path, plan = collector_transition_plan(tmp_path)
    plan.pop("collectorTransition")
    baseline, current = activation_fixture()
    plan.update(function=current["FunctionName"], revision=current["RevisionId"],
                originalCodeSha256="reviewed", newCodeSha256="reviewed")
    database = {"migrations": {"037.sql": "checksum"}, "pending": [], "missingGroupRoles": []}
    registration = {"targetId": "CLU-" + "a" * 32, "namespace": "retailflow", "revision": 4}
    plan["scopedValidatorActivation"] = {
        "sourceRevision": "commit", "foundation": baseline, "database": database, "registration": registration,
    }
    path.write_text(json.dumps(plan))
    env = {**current["Environment"]["Variables"], **dict.fromkeys(release.VALIDATOR_FLAGS, "true")}
    next_config = {**current, "LastUpdateStatus": "Successful", "Environment": {"Variables": env}}
    cfn = Mock()
    cfn.describe_stacks.return_value = {"Stacks": [{"StackStatus": "UPDATE_COMPLETE", "LastUpdatedTime": "before"}]}
    clients = {"sts": SimpleNamespace(get_caller_identity=lambda: {"Account": release.ACCOUNT}),
               "cloudformation": cfn, "lambda": SimpleNamespace(get_function_configuration=Mock(side_effect=[current, next_config]))}
    session = SimpleNamespace(client=clients.__getitem__)
    monkeypatch.setattr(release, "inspect_plan", lambda *args, **kwargs: (["root"], []))
    monkeypatch.setattr(release, "check_checkout", Mock())
    monkeypatch.setattr(release, "checkout_revision", lambda: "commit")
    monkeypatch.setattr(release.storage, "preflight", lambda s: {"function": current["FunctionName"]})
    routes = [{"RouteKey": key, "AuthorizationType": "JWT", **reference()} for key in release.VALIDATION_ROUTES]
    monkeypatch.setattr(release, "runtime", lambda *args: ({}, current, "api", reference(), routes, {}, {}, {}))
    monkeypatch.setattr(release, "scoped_validator_database", lambda *args: database)
    monkeypatch.setattr(release, "activation_registration", lambda *args: {
        **registration, "revision": 5 if registration_changed else 4,
    })
    monkeypatch.setattr(release, "verify_reviewed_artifact", Mock())
    monkeypatch.setattr(release, "verify_layout_ready", Mock())

    if registration_changed:
        with pytest.raises(RuntimeError, match="Pilot registration changed"):
            release.execute(session, path)
        cfn.execute_change_set.assert_not_called()
    else:
        release.execute(session, path)
        cfn.execute_change_set.assert_called_once_with(ChangeSetName=plan["changeSet"])


def test_prepare_activation_uploads_templates_without_repackaging_code(monkeypatch, tmp_path):
    baseline, current = activation_fixture()
    foundation_path = tmp_path / "foundation.json"
    foundation_path.write_text(json.dumps(baseline))
    target_id = "CLU-" + "a" * 32
    monkeypatch.setattr(sys, "argv", ["release", "--scoped-validator-activation", str(foundation_path),
                                     "--pilot-target-id", target_id, "--pilot-namespace", "retailflow", "--prepare"])
    directory = tmp_path / "prepared"
    directory.mkdir()
    monkeypatch.setattr(release.tempfile, "mkdtemp", lambda **kwargs: str(directory))
    monkeypatch.setattr(release, "check_checkout", Mock())
    monkeypatch.setattr(release, "checkout_revision", lambda: "reviewed-source")
    monkeypatch.setattr(release.storage, "preflight", lambda s: {"function": current["FunctionName"]})
    monkeypatch.setattr(release.storage, "verify_storage", lambda *a: workspace())
    child = original()
    child["Resources"]["MigrationFunction"]["Properties"]["Environment"]["Variables"] = current["Environment"]["Variables"]
    parent = {"Resources": {"MigrationManagement": {
        "Type": "AWS::CloudFormation::Stack", "Properties": {"TemplateURL": "old"},
    }}}
    routes = [{"RouteKey": route, "AuthorizationType": "JWT", **reference()} for route in release.VALIDATION_ROUTES]
    monkeypatch.setattr(release, "runtime", lambda *args: (
        {"CreationTime": "before"}, current, "api", reference(), routes,
        current["Environment"]["Variables"], parent, child,
    ))
    database = {"migrations": {"037.sql": "checksum"}, "pending": [], "missingGroupRoles": []}
    monkeypatch.setattr(release, "scoped_validator_database", lambda *a: database)
    registration = {"targetId": target_id, "namespace": "retailflow", "revision": 1, "bindingDigest": "b" * 64}
    monkeypatch.setattr(release, "activation_registration", lambda *args: registration)
    monkeypatch.setattr(release, "verify_layout_ready", Mock())
    monkeypatch.setattr(release, "package_api", Mock(side_effect=AssertionError("Activation repackaged code")))
    cfn = Mock()
    cfn.create_change_set.return_value = {"Id": "activation-change-set"}
    monkeypatch.setattr(release.boto3, "Session", lambda **kwargs: SimpleNamespace(client=lambda name: cfn))
    monkeypatch.setattr(release, "inspect_plan", lambda client, change_set, *, function_only: (
        [resource("MigrationManagement", "AWS::CloudFormation::Stack")],
        [resource("MigrationFunction", "AWS::Lambda::Function")],
    ))
    uploads = {}

    def upload(session, bucket, directory, name, content):
        uploads[name] = json.loads(content)
        return {}, "https://templates/" + name

    monkeypatch.setattr(release, "upload", upload)
    assert release.main() == 0
    plan = json.loads((directory / "release-plan.json").read_text())
    assert set(uploads) == {"migration-template.json", "parent-template.json"}
    assert uploads["migration-template.json"] == release.scoped_activation_template(child)
    assert plan["originalCodeSha256"] == plan["newCodeSha256"] == "reviewed"
    assert plan["scopedValidatorActivation"]["registration"] == registration
    cfn.execute_change_set.assert_not_called()


def staging_fixture():
    before = original()
    env = {"DB_NAME": "navigan", "MIGRATION_WORKSPACE_LAYOUT_VERSION": "2",
           **dict.fromkeys(release.VALIDATOR_FLAGS, "true")}
    before["Resources"]["MigrationFunction"]["Properties"]["Environment"]["Variables"] = env.copy()
    config = {"Environment": {"Variables": env}}
    routes = [{"RouteKey": key.replace("{validationPlanId}", "{planId}"),
               "AuthorizationType": "JWT", **reference()} for key in release.VALIDATION_ROUTES]
    return before, config, routes


def test_staging_release_only_changes_code_flags_and_five_protected_routes():
    before, config, routes = staging_fixture()
    after = release.staging_template(before, config, "production-api", reference(), routes, {"S3Bucket": "new"})
    assert set(after["Resources"]) - set(before["Resources"]) == set(release.STAGING_ROUTE_IDS.values())
    for key, logical in release.STAGING_ROUTE_IDS.items():
        assert after["Resources"][logical]["Properties"] == {
            "ApiId": "production-api", "RouteKey": key.replace("{validationPlanId}", "{planId}"),
            "AuthorizationType": "JWT", **reference()}
        del after["Resources"][logical]
    props = after["Resources"]["MigrationFunction"]["Properties"]
    assert all(props["Environment"]["Variables"].pop(flag) == "true" for flag in release.STAGING_FLAGS)
    props["Code"] = before["Resources"]["MigrationFunction"]["Properties"]["Code"]
    assert after == before


@pytest.mark.parametrize("bad", ["validator", "route", "alias", "active"])
def test_staging_release_rejects_unsafe_current_configuration(bad):
    before, config, routes = staging_fixture()
    if bad in {"validator", "active"}:
        flag = release.VALIDATOR_FLAGS[0] if bad == "validator" else release.STAGING_FLAGS[1]
        value = "false" if bad == "validator" else "true"
        config["Environment"]["Variables"][flag] = value
        before["Resources"]["MigrationFunction"]["Properties"]["Environment"]["Variables"][flag] = value
    else:
        routes.append({"RouteKey": release.STAGING_ROUTES[0].replace("{validationPlanId}", "{planId}")
                       if bad == "route" else release.STAGING_ROUTES[0],
                       **reference(), "AuthorizationType": "NONE" if bad == "route" else "JWT"})
    with pytest.raises(RuntimeError):
        release.staging_template(before, config, "production-api", reference(), routes, {"S3Bucket": "new"})


def test_staging_zip_replaces_only_scoped_api_modules(tmp_path):
    modules = tmp_path / "src" / release.PREFIX
    modules.mkdir(parents=True)
    for module in release.STAGING_API_MODULES:
        (modules / (module + ".py")).write_text("NEW = True\n")
    baseline = tmp_path / "original.zip"
    with zipfile.ZipFile(baseline, "w") as archive:
        for module in ("handler", "validation_plans", "validation_preparation", "validation_contracts"):
            archive.writestr(release.PREFIX + module + ".py", "OLD = True\n")
        archive.writestr("unrelated/keep.py", "keep")
    result = release.package_staging_api(baseline, tmp_path, source=tmp_path)
    with zipfile.ZipFile(result) as archive:
        for module in release.STAGING_API_MODULES:
            assert archive.read(release.PREFIX + module + ".py") == b"NEW = True\n"
        assert archive.read(release.PREFIX + "validation_preparation.py") == b"OLD = True\n"
        assert archive.read("unrelated/keep.py") == b"keep"


def test_staging_routes_reuse_existing_invoke_permission_without_new_grants():
    session = Mock()
    statement = {"Effect": "Allow", "Principal": {"Service": "apigateway.amazonaws.com"},
                 "Action": "lambda:InvokeFunction", "Condition": {"ArnLike": {
                     "AWS:SourceArn": f"arn:aws:execute-api:{release.REGION}:{release.ACCOUNT}:production-api/v1/*/api/v1/migrations*"}}}
    session.client.return_value.get_policy.return_value = {"Policy": json.dumps({"Statement": [statement]})}
    release.verify_staging_invoke_permission(session, "function", "production-api")
    with pytest.raises(RuntimeError, match="MigrationInvokePermission"):
        release.verify_staging_invoke_permission(session, "function", "other-api")


@pytest.mark.parametrize("bad", [None, "checksum", "role", "grant"])
def test_staging_database_requires_exact_ledger_and_function_privileges(monkeypatch, bad):
    monkeypatch.setattr(release, "scoped_validator_database", lambda *args: {
        "pending": [], "missingGroupRoles": []})
    session = Mock()
    ledger = {name: hashlib.sha256((ROOT / "database/migrations" / name).read_bytes()).hexdigest()
              for name in release.STAGING_MIGRATIONS}
    roles = dict.fromkeys(release.STAGING_ROLES, False)
    if bad == "checksum":
        ledger[release.STAGING_MIGRATIONS[-1]] = "drift"
    if bad == "role":
        roles.pop(release.STAGING_ROLES[-1])
    session.client.return_value.execute_statement.return_value = {"formattedRecords": json.dumps([
        {"ledger": ledger, "roles": roles, "api_grants": bad != "grant"}])}
    if bad:
        with pytest.raises(RuntimeError):
            release.staging_database(session, "secret")
    else:
        assert release.staging_database(session, "secret")["migrations"] == ledger
