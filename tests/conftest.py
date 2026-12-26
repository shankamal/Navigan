"""Offline Terraform plan, build and S3 evidence shared by cluster workflows."""

import hashlib
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def plan_evidence(monkeypatch):
    from navigan.modules.cluster_management import certification, plan_policy

    image = "123456789012.dkr.ecr.ap-south-1.amazonaws.com/test@sha256:" + "c" * 64
    monkeypatch.setenv("TERRAFORM_RUNNER_IMAGE", image)
    monkeypatch.setenv("TERRAFORM_CODEBUILD_PROJECT", "project")
    monkeypatch.setenv("TERRAFORM_ARTIFACT_BUCKET", "artifacts")

    def fixture(row, *, storage=False, name="general"):
        digest = hashlib.sha256(b"saved plan").hexdigest()
        prefix = f"executions/{row['customer_id']}/{row['cluster_id']}/run-1"
        row.update(
            plan_sha256=digest,
            provider_execution_id="project:build",
            execution_artifact_prefix=prefix,
            plan_artifact_key=prefix + "/terraform.tfplan",
        )
        facts = {"complete": True}
        if not storage:
            facts.update(
                group=name,
                platformServices=True,
                systemPurpose=True,
                systemOnly=True,
                onDemand=True,
                minimum=2,
                desired=2,
            )
        kind = "storage" if storage else "managed"
        group = None if storage else name
        application_group = row.get("application_group")
        if application_group:
            facts["applicationOnly"] = True
        result = {
            "success": True,
            "mode": "storage-plan" if storage else "plan",
            "planSha256": digest,
            "certification": {
                "status": "PASSED",
                "terraformValidated": True,
                "securityChecksPassed": True,
                "clusterId": row["cluster_id"],
                "buildId": "project:build",
                "executionId": "run-1",
                "planSha256": digest,
                "policyVersion": "navigan.eks.v2",
                "terraformModuleVersion": "1.1.0" if storage else row["terraform_module_version"],
                "scope": kind,
                "systemGroup": group,
                "applicationGroup": application_group,
                "facts": facts,
                "checks": plan_policy.evaluate(kind, group, facts, True, application_group),
            },
            "securityScan": {"status": "PASSED", "blockingFindings": 0, "findings": []},
            "validation": {"valid": True, "errorCount": 0, "warningCount": 1},
        }
        build = {
            "id": "project:build",
            "projectName": "project",
            "buildStatus": "SUCCEEDED",
            "environment": {"image": image},
        }
        s3 = MagicMock()
        s3.get_object.return_value["Body"].iter_chunks.return_value = [b"saved ", b"plan"]
        proof = certification.verify_result(row, result, s3, storage=storage, build=build)
        assert proof["status"] == "PASSED"
        row.setdefault("workflow", {})["certification"] = proof
        return result, build, s3

    return fixture


@pytest.fixture
def installer_sessions(monkeypatch):
    """Mock only the pinned environment and AWS sessions in provider replay tests."""
    from navigan.modules.cluster_management import bootstrap_access

    monkeypatch.setattr(bootstrap_access, "binding", MagicMock(return_value={}))
    installer = MagicMock()
    installer.session.return_value = dict(AccessKeyId="mock", SecretAccessKey="mock", SessionToken="mock")
    monkeypatch.setattr(bootstrap_access, "ConnectorInstaller", lambda: installer)
    return installer
