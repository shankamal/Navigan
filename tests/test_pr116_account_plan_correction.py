"""Account plan evidence, free-plan consent and safe never-applied recovery."""
import copy
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from navigan.modules.cluster_management import initial_correction as correction
from navigan.modules.cluster_management.models import UpdateCluster
from navigan.modules.cluster_management.provisioning import Provisioner
from navigan.modules.environment_management.cloud_connections import CloudConnections
from navigan.shared.aws_account_plan import eligibility, read_account_plan
from navigan.shared.errors import ApiError
from test_cloud_connections import pending_adoption, ADOPT_BODY, ACCOUNT, CUSTOMER

TYPES = ["c7i-flex.large", "m7i.large", "t4g.small", "t3.micro"]
ROLE = f"arn:aws:iam::{ACCOUNT}:role/NaviganProvisioningRole"
BASE = {
    "account": {"accountId": ACCOUNT},
    "location": {"region": "ap-south-1"},
    "network": {"vpc": {"vpcId": "vpc-1"}, "nodeSubnets": ["subnet-a", "subnet-b"]},
    "extensions": {"provisioningContract": {
        "instanceTypes": TYPES, "provisioningRoles": [{"roleArn": ROLE}],
        "provisioningSecrets": [],
    }},
}


def test_plan_evidence_is_account_bound_and_omits_credits():
    session = MagicMock()
    session.client.return_value.get_account_plan_state.return_value = {
        "accountId": ACCOUNT, "accountPlanType": "FREE", "accountPlanStatus": "ACTIVE",
        "accountPlanRemainingCredits": {"amount": 100},
        "accountPlanExpirationDate": datetime(2027, 1, 1, tzinfo=timezone.utc),
    }
    observed = read_account_plan(session, ACCOUNT)
    assert observed["type"] == "FREE" and observed["expiresAt"].startswith("2027-01-01")
    assert "accountPlanRemainingCredits" not in observed
    assert read_account_plan(session, "222222222222")["type"] == "UNVERIFIED"


def test_free_adoption_requires_consent_before_secret_or_registration(monkeypatch):
    service, repo, aws, _ = pending_adoption(monkeypatch)
    aws.Session.return_value.client.return_value.get_account_plan_state.return_value = {
        "accountId": ACCOUNT, "accountPlanType": "FREE", "accountPlanStatus": "ACTIVE"
    }
    with pytest.raises(ApiError) as error:
        service.create(ADOPT_BODY)
    assert error.value.code == "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED"
    assert error.value.details["accountPlan"]["type"] == "FREE"
    aws.client.return_value.create_secret.assert_not_called()
    assert not any(c.args[0].startswith("UPDATE ") for c in repo.db.execute.call_args_list)
    service, repo, aws, _ = pending_adoption(monkeypatch)
    repo.principal.user_id = "engineer"
    aws.Session.return_value.client.return_value.get_account_plan_state.return_value = {
        "accountId": ACCOUNT, "accountPlanType": "FREE", "accountPlanStatus": "ACTIVE"
    }
    result = service.create({**ADOPT_BODY, "acknowledgeFreePlan": True})
    assert result["accountPlan"]["acknowledgedBy"] == "engineer"
    assert result["accountPlan"]["acknowledgedAt"]
    aws.client.return_value.create_secret.assert_called_once()


def _capacity():
    session = MagicMock()
    ec2 = session.client.return_value
    ec2.describe_subnets.return_value = {"Subnets": [
        {"SubnetId": "subnet-a", "VpcId": "vpc-1", "AvailabilityZone": "ap-south-1a"},
        {"SubnetId": "subnet-b", "VpcId": "vpc-1", "AvailabilityZone": "ap-south-1b"},
    ]}
    records = [{"InstanceType": t, "FreeTierEligible": t != "m7i.large",
                "ProcessorInfo": {"SupportedArchitectures": ["arm64" if t == "t4g.small" else "x86_64"]}}
               for t in TYPES]
    ec2.describe_instance_types.return_value = {"InstanceTypes": records}
    ec2.get_paginator.side_effect = lambda action: MagicMock(**{"paginate.return_value": [
        {"InstanceTypes": records} if action == "describe_instance_types" else
        {"InstanceTypeOfferings": [
            {"InstanceType": t, "Location": zone} for t in TYPES for zone in ("ap-south-1a", "ap-south-1b")
        ]}
    ]})
    return session, ec2


@pytest.mark.parametrize(("plan", "expected"), [
    ({"type": "FREE", "status": "ACTIVE"}, ["c7i-flex.large"]),
    ({"type": "PAID", "status": "ACTIVE"}, ["c7i-flex.large", "m7i.large"]),
    ({"type": "UNVERIFIED", "status": "UNVERIFIED"}, ["c7i-flex.large"]),
    ({"type": "FREE", "status": "EXPIRED"}, []),
])
def test_eligibility_intersects_catalogue_architecture_plan_and_zones(plan, expected):
    session, _ = _capacity()
    assert eligibility(session, BASE, plan)["eligibleInstanceTypes"] == expected


def test_eligibility_rejects_unapproved_and_missing_az():
    session, ec2 = _capacity()
    with pytest.raises(ApiError) as error:
        eligibility(session, BASE, {"type": "FREE", "status": "ACTIVE"}, selected=["not.approved"])
    assert error.value.code == "INSTANCE_TYPE_NOT_APPROVED"
    ec2.get_paginator.side_effect = None
    ec2.get_paginator.return_value.paginate.return_value = [{"InstanceTypeOfferings": [
        {"InstanceType": "c7i-flex.large", "Location": "ap-south-1a"}
    ]}]
    ec2.describe_instance_types.return_value["InstanceTypes"] = [ec2.describe_instance_types.return_value["InstanceTypes"][0]]
    proof = eligibility(session, BASE, {"type": "FREE", "status": "ACTIVE"}, selected=["c7i-flex.large"])
    assert proof["eligibleInstanceTypes"] == []


def _correction_case():
    service = MagicMock()
    service.principal.user_id = "engineer"
    row = {
        "cluster_id": "CLU-example", "cluster_name": "eks-test", "version": 9, "customer_id": CUSTOMER,
        "environment_id": "ENV-example", "environment_approved_version": 3, "platform": "EKS", "outputs": {},
        "status": "FAILED", "provider_execution_id": "project:old",
        "provisioning_role_arn": ROLE, "external_id_secret_arn": "fixture-reference",
        "configuration": {"blueprintName": "environment-default", "nodeGroups": [{
            "name": "system", "purpose": "SYSTEM", "instanceTypes": ["m7i.large"],
            "capacityType": "ON_DEMAND", "minSize": 2, "desiredSize": 2, "maxSize": 3,
        }]}, "workflow": {"lastExecution": {"buildId": "project:old", "mode": "plan", "status": "FAILED"},
                          "approved": {"by": "architect"}, "certification": {"status": "FAILED"}},
    }
    service.repo.only_initial_planning.return_value = True
    service.repo.active_environment_snapshot.return_value = (
        {"customer_id": CUSTOMER, "approved_version": 3}, {"configuration": copy.deepcopy(BASE)})
    service.repo.pinned_environment_snapshot.return_value = (
        {"customer_id": CUSTOMER}, {"configuration": copy.deepcopy(BASE)})
    body = {"version": 9, "correctionInstanceType": "c7i-flex.large",
            "environmentApprovedVersion": 3, "changeReason": "Free plan eligible capacity"}
    return service, row, body


def _mock_correction(monkeypatch):
    session = MagicMock()
    session.client.return_value.describe_cluster.side_effect = ClientError(
        {"Error": {"Code": "ResourceNotFoundException"}}, "DescribeCluster")
    monkeypatch.setattr(correction, "capacity_session", lambda *_: session)
    monkeypatch.setattr(correction, "check_initial_capacity", lambda *_: {
        "accountPlan": {"type": "FREE", "status": "ACTIVE"}})
    return session


@pytest.mark.parametrize("repin", [False, True])
def test_correction_retains_request_and_requires_new_approval(monkeypatch, repin):
    service, row, body = _correction_case()
    _mock_correction(monkeypatch)
    if repin:
        body["environmentApprovedVersion"] = 4
        environment, snapshot = service.repo.active_environment_snapshot.return_value
        environment["approved_version"] = 4
        snapshot["configuration"]["extensions"]["provisioningContract"]["instanceTypes"].append("m7i-flex.large")
    original = copy.deepcopy(row)
    correction.correct_initial_request(service, row, body, "fixture", MagicMock())
    result = service.repo.save.call_args.args[0]
    assert row == original
    assert result["cluster_id"] == row["cluster_id"]
    assert result["version"] == 10 and result["status"] == "DRAFT"
    assert result["provider_execution_id"] is None and result["plan_sha256"] is None
    assert "approved" not in result["workflow"] and "certification" not in result["workflow"]
    assert result["workflow"]["initialCorrection"]["failedBuildId"] == "project:old"
    assert result["environment_approved_version"] == (4 if repin else 3)
    assert result["configuration"]["nodeGroups"][0]["instanceTypes"] == ["c7i-flex.large"]
    service.provisioner.prove_initial_plan_finished.assert_called_once()
    assert service.repo.record.call_args.args[2] == "ClusterInitialRequestCorrected"


@pytest.mark.parametrize("block", ["applied", "busy", "outputs", "changed_baseline", "existing_cluster"])
def test_correction_rejects_unsafe_requests(monkeypatch, block):
    service, row, body = _correction_case()
    session = _mock_correction(monkeypatch)
    if block == "applied":
        service.repo.only_initial_planning.return_value = False
    elif block == "busy":
        row["workflow"]["currentExecution"] = {"mode": "plan"}
    elif block == "outputs":
        row["outputs"] = {"clusterArn": "existing"}
    elif block == "changed_baseline":
        service.repo.active_environment_snapshot.return_value[1]["configuration"]["network"]["vpc"]["vpcId"] = "vpc-other"
    else:
        session.client.return_value.describe_cluster.side_effect = None
    with pytest.raises(ApiError):
        correction.correct_initial_request(service, row, body, "fixture", MagicMock())
    service.repo.save.assert_not_called()


def test_plan_and_state_guard(monkeypatch):
    monkeypatch.setenv("TERRAFORM_ARTIFACT_BUCKET", "fixture-bucket")
    monkeypatch.setenv("TERRAFORM_CODEBUILD_PROJECT", "project")
    monkeypatch.setenv("TERRAFORM_STATE_KMS_KEY_ARN", "fixture-kms")
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    s3, build = MagicMock(), MagicMock()
    provisioner = Provisioner(s3=s3, codebuild=build)
    row = {"terraform_state_key": "customers/c/environments/e/clusters/eks/terraform.tfstate",
           "provider_execution_id": "project:old"}
    build.batch_get_builds.return_value = {"builds": [
        {"id": "project:old", "projectName": "project", "buildStatus": "FAILED", "buildComplete": True}]}
    s3.list_objects_v2.return_value = {"KeyCount": 0}
    provisioner.prove_initial_plan_finished(row)
    s3.list_objects_v2.return_value = {"Contents": [{"Key": row["terraform_state_key"] + ".tflock"}]}
    with pytest.raises(ApiError):
        provisioner.prove_initial_plan_finished(row)
    build.batch_get_builds.return_value["builds"][0]["buildComplete"] = False
    with pytest.raises(ApiError):
        provisioner.prove_initial_plan_finished(row)


def test_correction_requires_reason_and_version_and_no_unrelated_edit():
    with pytest.raises(ValueError):
        UpdateCluster(version=1, correctionInstanceType="c7i-flex.large")
    with pytest.raises(ValueError):
        UpdateCluster(version=1, correctionInstanceType="c7i-flex.large",
                      environmentApprovedVersion=3, changeReason="correct", clusterName="renamed")


def test_versioned_customer_archive_grants_only_narrow_account_plan_read():
    from pathlib import Path
    from zipfile import ZipFile
    root = Path(__file__).resolve().parents[1]
    downloads = root / "frontend/public/downloads"
    with ZipFile(downloads / "navigan-aws-customer-bootstrap-v1.1.7.zip") as old, \
         ZipFile(downloads / "navigan-aws-customer-bootstrap-v1.1.8.zip") as new, \
         ZipFile(downloads / "navigan-aws-account-setup-v1.0.1.zip") as guided:
        assert set(old.namelist()) == set(new.namelist())
        old_tf = old.read("main.tf").decode()
        new_tf = new.read("main.tf").decode()
        grant = '''  statement {
    sid       = "ReadAccountPlanForNodeEligibility"
    actions   = ["freetier:GetAccountPlanState"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["us-east-1"]
    }
  }
'''
        assert new_tf.count(grant) == 2
        assert new_tf.replace(grant, "") == old_tf
        for name in new.namelist():
            assert guided.read("base/" + name) == new.read(name)
        assert new.read("BOOTSTRAP-VERSION.txt").strip() == b"1.1.8"


def test_legacy_plan_read_respects_pinned_role_and_secret_scope(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    repo, aws = MagicMock(), MagicMock()
    service = CloudConnections(repo, aws=aws)
    aws.client.return_value.get_caller_identity.return_value = {"Account": ACCOUNT}
    aws.Session.return_value.client.return_value.get_caller_identity.return_value = {
        "Account": ACCOUNT,
        "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/NaviganProvisioningRole/NaviganAccountPlan-{CUSTOMER}"[:512],
    }
    config = {"clusters": [{"name": "default", "provisioning": {
        "roleArn": ROLE,
        "externalIdSecretArn": f"arn:aws:secretsmanager:ap-south-1:{ACCOUNT}:secret:navigan/provisioning/legacy-Abc123",
    }}]}
    assert service._approved_plan_session(CUSTOMER, ACCOUNT, config) is aws.Session.return_value
    aws.client.return_value.get_secret_value.reset_mock()
    config["clusters"][0]["provisioning"]["externalIdSecretArn"] = (
        f"arn:aws:secretsmanager:ap-south-1:{ACCOUNT}:secret:navigan/provisioning/OTHER/{ACCOUNT}/external-id-Abc123"
    )
    assert service._approved_plan_session(CUSTOMER, ACCOUNT, config) is None
    aws.client.return_value.get_secret_value.assert_not_called()


def test_submit_rejects_unsupported_capacity_before_request_mutation(monkeypatch):
    from navigan.modules.cluster_management import service as module

    fixture, row, _ = _correction_case()
    row["status"] = "DRAFT"
    row["workflow"] = {}
    fixture.repo.get.return_value = row
    original = copy.deepcopy(row)

    def reject(*args):
        raise ApiError(422, "INSTANCE_TYPE_NOT_ELIGIBLE", "Not eligible")

    monkeypatch.setattr(module, "check_initial_capacity", reject)
    service = module.Service(fixture.repo, "test")
    with pytest.raises(ApiError) as error:
        service.change(row["cluster_id"], "submit", {"version": row["version"]})
    assert error.value.code == "INSTANCE_TYPE_NOT_ELIGIBLE"
    assert row == original
    fixture.repo.save.assert_not_called()
