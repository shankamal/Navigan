"""Authenticated handler, real PostgreSQL ledger and synthetic AWS adapters."""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from unittest.mock import Mock
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
import psycopg
import pytest
from psycopg.rows import dict_row

from navigan.modules.environment_management import bootstrap_control as control, cloud_offboarding
from navigan.modules.environment_management.bootstrap_contract import (
    DEDICATED_ACTIONS,
    PlanCertificate,
    dedicated_names,
    digest,
)
from navigan.modules.environment_management.bootstrap_spec import ECR_PULL_ONLY, spec, resource_facts
from test_environment_integration import parent, call
from test_governed_bootstrap_db_integration import create_scope

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Disposable PostgreSQL required"),
]


@pytest.mark.parametrize("execution", [
    "preview", "apply", "reject", "failure", "expired", "unsupported", "conflict", "mismatch", "wrong_scope",
])
def test_two_environments_one_account_with_old_approval_and_fresh_plan(monkeypatch, execution):
    owner = "900000000000"
    account = str(uuid.uuid4().int % 10**12).zfill(12)
    customer = parent("AWS")["customerId"]
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        original, conn = create_scope(db, customer, account)
    connection = conn["connection_id"]
    role = f"arn:aws:iam::{account}:role/NaviganDiscoveryRole"
    region = "ap-south-1"
    artifacts = Mock(s3=None)
    tokens = {}

    def create_secret(account_id, lineage, purpose, *, token):
        assert account_id == account and purpose not in tokens
        tokens[purpose] = token
        return {"arn": purpose, "version": "test-version"}, token

    artifacts.new_secret.side_effect = create_secret
    artifacts.read_secret.side_effect = lambda ref: tokens[ref["arn"]]
    artifacts.write.return_value = ("v1", "a" * 64)
    monkeypatch.setattr(control, "PlatformArtifacts", lambda *args: artifacts)
    release = {
        "owner": owner,
        "moduleSha256": "a" * 64,
        "principals": {},
        "bucket": "private",
        "kms": f"arn:aws:kms:{region}:{owner}:key/test",
    }
    for phase in ["PLAN", "APPLY"]:
        release[phase] = {
            "projectArn": f"arn:aws:codebuild:{region}:{owner}:project/bootstrap-{phase.lower()}",
            "workerRoleArn": f"arn:aws:iam::{owner}:role/bootstrap-{phase.lower()}",
            "imageUri": f"{owner}.dkr.ecr.{region}.amazonaws.com/navigan/bootstrap@sha256:" + "a" * 64,
            "buildspecSha256": "a" * 64,
        }
    monkeypatch.setattr(control, "frozen_release", lambda: release)
    inventory = {
        "account": {"accountId": account},
        "roleArn": role,
        "regions": [{"region": region, "kmsKeys": []}],
        "iamRoles": [],
        "fetchedAt": "2027-01-01T00:00:00Z",
    }
    monkeypatch.setattr(control.GovernedBootstrap, "inventory", Mock(return_value=inventory))
    dispatches = []

    def start(build, dispatch):
        dispatches.append(dispatch)
        return {
            "buildArn": dispatch.project_arn.replace(":project/", ":build/") + ":" + str(uuid.uuid4()),
            "dispatchSha256": dispatch.identity,
        }

    monkeypatch.setattr(control, "start", start)

    def request(name):
        return {
            "customerId": customer,
            "accountId": account,
            "region": region,
            "discoveryRoleArn": role,
            "dedicatedEnvironment": name,
            "dedicatedConnectionId": connection,
            "confirmed": True,
            "desiredResources": dedicated_names(customer, account, region, name),
            "missingResources": list(DEDICATED_ACTIONS),
            "requestedActions": list(DEDICATED_ACTIONS.values()),
        }

    base = "/bootstrap-remediations"
    body = request("Treadstone-DMO-DEV3")
    if execution != "preview":
        body["dedicatedApply"] = True
    status, first, _ = call("POST", base, body, key="dedicated-" + account)
    assert status == 201, first
    assert call("POST", base, body, key="dedicated-" + account)[1]["requestId"] == first["requestId"]
    assert call("POST", base, body)[0] == 409
    second = call("POST", base, request("Treadstone-DMO-DEV4"))[1]
    assert len({original["requestId"], first["requestId"], second["requestId"]}) == 3
    assert first["desiredResources"] != second["desiredResources"]

    def post(req, action, version, **args):
        return call(
            "POST", base + "/" + req["requestId"] + "/execution", dict(action=action, version=version, **args)
        )

    for req in [first, second]:
        assert post(req, "initializeDedicated", 1)[0] == 409
        path = base + "/" + req["requestId"] + "/approve"
        assert call("POST", path, {"version": 1}, role="PLATFORM_ARCHITECT")[0] == 403
        assert call("POST", path, {"version": 1}, role="PLATFORM_ARCHITECT", actor="pa")[0] == 200
        assert post(req, "initialize", 2, kmsKeyArn="anything")[0] == 409
        result = post(req, "initializeDedicated", 2)
        assert result[0] == 200, result[1]
        assert result[1]["status"] == "AWAITING_PLAN_AUTHORIZATION"
        assert "planningWindow" not in result[1]
        assert post(req, "start", 1)[0] == 409
    artifacts.new_secret.assert_not_called()
    assert not dispatches
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        rows = db.execute(
            "SELECT DISTINCT lineage_id FROM environment_management.bootstrap_execution_runs "
            "WHERE account_id=%s",
            [account],
        ).fetchall()
        assert len(rows) == 2
        with pytest.raises(psycopg.Error), db.transaction():
            db.execute(
                "UPDATE environment_management.bootstrap_remediation_requests SET dedicated_environment=NULL "
                "WHERE request_id=%s",
                [first["requestId"]],
            )
    if execution == "expired":
        # Issue a genuine, now elapsed grant in the disposable ledger. Never edit
        # an immutable authorization to simulate expiry.
        with monkeypatch.context() as m:
            init = control.GovernedBootstrap.__init__
            earlier = control.NOW() - timedelta(hours=2)

            def earlier_clock(self, *args, **kwargs):
                kwargs["clock"] = lambda: earlier
                init(self, *args, **kwargs)

            m.setattr(control.GovernedBootstrap, "__init__", earlier_clock)
            assert post(first, "authorization", 1)[0] == 200
        path = base + "/" + first["requestId"] + "/execution"
        view = call("GET", path)[1]
        assert datetime.fromisoformat(view["planningWindow"]["expiresAt"]) < control.NOW()
        assert post(first, "authorization", 1)[0] == 409
        assert call("POST", base, body, actor="another-engineer")[0] == 409
        status, replacement, _ = call("POST", base, body)
        assert status == 201, replacement
        assert replacement["requestId"] != first["requestId"] and replacement["status"] == "REQUESTED"
        assert post(replacement, "initializeDedicated", 1)[0] == 409
        with psycopg.connect(os.environ["DATABASE_URL"]) as db:
            assert db.execute(
                "SELECT details->>'reason' FROM environment_management.bootstrap_remediation_history "
                "WHERE request_id=%s AND status='DEDICATED_PLAN_SUPERSEDED'", [first["requestId"]]
            ).fetchall() == [("GRANT_EXPIRED",)]
        artifacts.new_secret.assert_called_once()
        assert not dispatches
        return
    if execution == "preview":
        # A signer failure leaves the existing grant intact. Retry the same
        # authorization with a local SDK signer and the exact stored bytes.
        s3 = artifacts.s3 = Mock()
        stored = {"VersionId": "version-1", "ServerSideEncryption": "aws:kms", "SSEKMSKeyId": release["kms"]}
        s3.put_object.return_value = stored
        s3.generate_presigned_url.side_effect = RuntimeError("synthetic failure")
        initial = post(first, "authorization", 1)
        assert initial[0] == 200 and initial[1]["launchStatus"] == "SIGNING_FAILED"
        assert "launchUrl" not in initial[1] and "expiresInSeconds" not in initial[1]
        uploaded = s3.put_object.call_args.kwargs
        s3.put_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        s3.get_object.return_value = dict(stored, Metadata=uploaded["Metadata"], Body=BytesIO(uploaded["Body"]),
                                          ContentLength=len(uploaded["Body"]))
        session = boto3.Session(aws_access_key_id="A"*20, aws_secret_access_key="b"*40,
                                aws_session_token="c"*900, region_name=region)
        s3.generate_presigned_url.side_effect = session.client("s3", region_name=region, config=Config(
            signature_version="s3v4", s3={"addressing_style": "virtual"})).generate_presigned_url
    auth = post(first, "authorization", 1)
    assert auth[0] == 200, auth[1]
    assert auth[1]["phase"] == "PLAN"
    window = auth[1]["planningWindow"]
    path = base + "/" + first["requestId"] + "/execution"
    assert datetime.fromisoformat(window["expiresAt"]) - datetime.fromisoformat(window["startBefore"]) == timedelta(minutes=10)
    view = call("GET", path)[1]
    assert view["planningWindow"] == window
    assert "template" not in view and "launchUrl" not in view
    if execution == "preview":
        assert auth[1]["launchStatus"] == "EXTENDED_URL" and auth[1]["expiresInSeconds"] == 600
        assert "launchUrl" in auth[1] and "launchStatus" not in view
        for field in ("templateSha256", "stackName", "planningWindow", "template"):
            assert auth[1][field] == initial[1][field]
        assert not dispatches
    else:
        assert post(first, "authorization", 1)[1] == auth[1]
    artifacts.new_secret.assert_called_once()
    # Simulate reaching the dispatch boundary without editing the actual ledger.
    with monkeypatch.context() as m:
        init = control.GovernedBootstrap.__init__

        def late_clock(self, *args, **kwargs):
            kwargs["clock"] = lambda: datetime.fromisoformat(window["startBefore"])
            init(self, *args, **kwargs)

        m.setattr(control.GovernedBootstrap, "__init__", late_clock)
        assert post(first, "authorization", 1)[0] == 409
        assert post(first, "confirm", 1, templateSha256=auth[1]["templateSha256"], confirmed=True)[0] == 409
        assert call("GET", path)[1]["status"] == "AWAITING_PLAN_AUTHORIZATION"
        artifacts.new_secret.assert_called_once()
        assert not dispatches
    assert (
        post(first, "confirm", 1, templateSha256=auth[1]["templateSha256"], confirmed=True)[1]["status"]
        == "READY_TO_PLAN"
    )
    assert not dispatches
    assert call("GET", path)[1]["planningWindow"] == window
    inventory["regions"][0]["kmsKeys"] = [
        {"aliasName": body["desiredResources"]["KMS_KEY"], "eligibility": "READY"}
    ]
    assert post(first, "start", 2)[0] == 409
    assert not dispatches
    inventory["regions"][0]["kmsKeys"] = []
    started = post(first, "start", 2)
    assert started[0] == 200, started[1]
    assert started[1]["status"] == "PLAN_RUNNING"
    assert post(first, "start", 2)[0] == 409
    assert len(dispatches) == 1
    d = dispatches[0]
    assert d.phase == "PLAN"
    payload = artifacts.write.call_args.args[1]
    assert not payload["provisioningSecret"] and not payload["existingKmsKeyArn"]
    assert payload["request"]["dedicatedEnvironment"] == body["dedicatedEnvironment"]

    def observe(build, dispatch, arn):
        proof = {"buildArn": arn, "dispatchSha256": d.identity, "complete": True, "status": "SUCCEEDED"}
        document = spec(payload["request"], {}, None, None, control.PROVIDER_VERSION)
        facts = resource_facts(document)
        records = {
            item["policy_arn"]: {
                "version": "v1",
                "document": {
                    "Version": "2012-10-17",
                    "Statement": [{"Effect": "Allow", "Action": "ec2:DescribeInstances", "Resource": "*"}],
                },
            }
            for item in document["resource"]["aws_iam_role_policy_attachment"].values()
        }
        records[ECR_PULL_ONLY] = {
            "version": "v2",
            "document": {"Version": "2012-10-17", "Statement": [
                {"Effect": "Allow", "Action": ["ecr:GetAuthorizationToken", "ecr:BatchGetImage",
                                               "ecr:GetDownloadUrlForLayer", "ecr:BatchImportUpstreamImage"],
                 "Resource": "*"},
                {"Effect": "Allow", "Action": ["signin:CreateBearerToken"],
                 "Resource": "*" if execution == "unsupported" else "arn:aws:signin:*:*:service-principal/ecr.amazonaws.com"},
            ]},
        }
        expires = (datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=40)).isoformat()
        cert = PlanCertificate(
            d.binding.identity, "b" * 64, "c" * 64, "plan-v1", len(facts), expires, digest(records)
        )
        evidence = {
            "certificate": asdict(cert),
            "certificateSha256": cert.identity,
            "resources": facts,
            "managedPolicyRecords": records,
            "grant": {
                "bindingSha256": d.binding.identity,
                "roleArn": d.binding.role_arn("PLAN"),
                "roleId": "AROA" + uuid.uuid4().hex[:16].upper(),
                "policySha256": "c" * 64,
                "expiresAt": payload["grantExpiresAt"],
            },
        }
        result = {
            **proof,
            "attemptId": d.attempt_id,
            "phase": "PLAN",
            "bindingSha256": d.binding.identity,
            "schemaVersion": 1,
            "outcome": "PLAN_READY",
            "evidence": evidence,
        }
        artifacts.read.return_value = (result, "result-v1", "f" * 64)
        return proof

    monkeypatch.setattr(control, "observe", observe)
    done = post(first, "refresh", 4)
    assert done[0] == 200, done[1]
    assert done[1]["status"] == "PLAN_READY"
    assert len(done[1]["certificate"]["resources"]) == 8
    if execution != "preview":
        assert done[1]["dedicatedApply"] is True
        assert post(first, "authorization", 5)[0] == 409
        path = base + "/" + first["requestId"] + "/execution"
        decision = {
            "action": "decide",
            "version": 5,
            "approved": execution != "reject",
            "reason": "reviewed",
            "certificateSha256": done[1]["certificate"]["sha256"],
        }

        def review(body=decision, actor="pa"):
            return call("POST", path, body, role="PLATFORM_ARCHITECT", actor=actor)

        assert review(actor="maker")[0] == 409
        assert review({**decision, "certificateSha256": "0" * 64})[0] == 409
        approved = review()
        assert approved[0] == 200, approved
        if execution == "reject":
            assert approved[1]["status"] == "REJECTED"
            assert post(first, "authorization", 6)[0] == 409
            return
        assert approved[1]["status"] == "AWAITING_APPLY_AUTHORIZATION"
        assert post(first, "start", 6)[0] == 409
        assert call("POST", path, {"action": "authorization", "version": 6}, actor="pa")[0] == 409
        if execution == "conflict":
            artifacts.new_secret.side_effect = ClientError(
                {"Error": {"Code": "ResourceExistsException", "Message": "sensitive metadata"}}, "CreateSecret")
        if execution == "mismatch":
            artifacts.read_secret.side_effect = lambda ref: "0" * 64
        if execution == "wrong_scope":
            original_template = control.apply_template

            def wrong_scope(*args, **kwargs):
                template = original_template(*args, **kwargs)
                template["Resources"]["UnexpectedRole"] = {"Type": "AWS::IAM::Role"}
                return template

            monkeypatch.setattr(control, "apply_template", wrong_scope)
        grant = post(first, "authorization", 6)
        errors = {
            "unsupported": "UNSUPPORTED_NODE_POLICY_ACTION",
            "conflict": "BOOTSTRAP_AUTHORIZATION_CONFLICT",
            "mismatch": "BOOTSTRAP_SECRET_MISMATCH",
            "wrong_scope": "GRANT_RESOURCE_SCOPE_MISMATCH",
        }
        if execution in errors:
            assert grant[0] == 409
            assert grant[1]["error"]["code"] == errors[execution]
            assert "Keep the draft" in grant[1]["error"]["message"]
            assert "sensitive metadata" not in str(grant[1])
            assert artifacts.new_secret.call_count == (2 if execution in {"conflict", "mismatch"} else 1)
            assert ("apply-authorization" in tokens) == (execution == "mismatch")
            assert all(token not in str(grant[1]) for token in tokens.values())
            assert len(dispatches) == 1
            with psycopg.connect(os.environ["DATABASE_URL"]) as db:
                assert not db.execute(
                    "SELECT 1 FROM environment_management.bootstrap_execution_authorizations "
                    "WHERE request_id=%s AND phase='APPLY'", [first["requestId"]]).fetchone()
            assert call("GET", path)[1]["status"] == "AWAITING_APPLY_AUTHORIZATION"
            return
        assert grant[0] == 200, grant
        assert post(first, "authorization", 6)[1] == grant[1]
        assert artifacts.new_secret.call_count == 2
        template = json.loads(grant[1]["template"])
        assert tokens["apply-authorization"] in grant[1]["template"]
        assert tokens["plan-authorization"] not in grant[1]["template"]
        assert set(template["Resources"]) == {"ApplyRole", "NodeBoundary"}
        boundary = template["Resources"]["NodeBoundary"]["Properties"]["PolicyDocument"]
        assert "signin:" not in str(boundary) and "ecr:BatchGetImage" in str(boundary)
        assert boundary["Statement"][-1]["Effect"] == "Deny"
        assert "signin:CreateBearerToken" not in boundary["Statement"][-1]["NotAction"]
        assert grant[1]["phase"] == "APPLY"
        assert "ProvisioningBoundary" not in grant[1]["template"]
        with monkeypatch.context() as m:
            cutoff = datetime.fromisoformat(done[1]["certificate"]["expiresAt"]) - control.DISPATCH_MARGIN

            def at_cutoff(self, *args, **kwargs):
                init(self, *args, clock=lambda: cutoff, **kwargs)

            m.setattr(control.GovernedBootstrap, "__init__", at_cutoff)
            assert post(first, "authorization", 6)[1]["error"]["code"] == "BOOTSTRAP_GRANT_EXPIRED"
            late = post(first, "confirm", 6, templateSha256=grant[1]["templateSha256"], confirmed=True)
            assert late[0] == 409 and late[1]["error"]["code"] == "BOOTSTRAP_GRANT_EXPIRED"
            assert len(dispatches) == 1 and artifacts.new_secret.call_count == 2
        assert post(first, "confirm", 6, templateSha256=auth[1]["templateSha256"], confirmed=True)[0] == 409
        assert (
            post(first, "confirm", 6, templateSha256=grant[1]["templateSha256"], confirmed=True)[1]["status"]
            == "READY_TO_APPLY"
        )
        applied = post(first, "start", 7)
        assert applied[0] == 200 and applied[1]["status"] == "APPLY_RUNNING", applied
        assert post(first, "start", 7)[0] == 409
        assert len(dispatches) == 2 and dispatches[1].phase == "APPLY"
        staged = artifacts.write.call_args.args[1]
        # The worker rebuilds the same authorization from the unmodified certified snapshot.
        assert "signin:CreateBearerToken" in str(staged["managedPolicyRecords"][ECR_PULL_ONLY])
        rebuilt = control.apply_template(
            d.binding, spec(staged["request"], {}, None, None, control.PROVIDER_VERSION),
            staged["managedPolicyRecords"], dispatches[1].worker_role_arn, tokens["apply-authorization"],
            datetime.fromisoformat(staged["grantIssuedAt"]), datetime.fromisoformat(staged["grantExpiresAt"]),
            dedicated=True,
        )
        assert digest(rebuilt) == staged["grantTemplateSha256"] == grant[1]["templateSha256"]
        assert staged["planAttemptId"] == d.attempt_id and staged["certificate"]["plan_sha256"] == "b" * 64
        assert not staged["provisioningSecret"]
        key_arn = f"arn:aws:kms:{region}:{account}:key/{uuid.uuid4()}"

        def finish(build, dispatch, arn):
            proof = {
                "buildArn": arn,
                "dispatchSha256": dispatch.identity,
                "complete": True,
                "status": "FAILED" if execution == "failure" else "SUCCEEDED",
            }
            evidence = {
                "certificateSha256": decision["certificateSha256"],
                "outcome": "VERIFY_REQUIRED",
                "roles": [],
                "stateKey": d.binding.state_key,
                "stateEvidence": {"sha256": "d" * 64, "keyArn": key_arn},
                "grant": {
                    "bindingSha256": d.binding.identity,
                    "roleArn": d.binding.role_arn("APPLY"),
                    "roleId": "AROA" + uuid.uuid4().hex[:16].upper(),
                    "policySha256": "d" * 64,
                    "expiresAt": staged["grantExpiresAt"],
                },
            }
            artifacts.read.return_value = (
                {
                    **proof,
                    "attemptId": dispatch.attempt_id,
                    "phase": "APPLY",
                    "bindingSha256": d.binding.identity,
                    "schemaVersion": 1,
                    "outcome": "VERIFY_REQUIRED",
                    "evidence": evidence,
                },
                "result-v2",
                "e" * 64,
            )
            return proof

        monkeypatch.setattr(control, "observe", finish)
        result = post(first, "refresh", 9)
        assert result[0] == 200, result
        if execution == "failure":
            assert result[1]["status"] == "RECONCILIATION_REQUIRED"
            assert post(first, "start", 10)[0] == 409
            return
        assert result[1]["status"] == "VERIFY_REQUIRED"
        assert post(first, "verify", 10)[0] == 409
        inventory["iamRoles"] = [
            {
                "roleName": body["desiredResources"]["EKS_" + label + "_ROLE"],
                "roleType": label,
                "eligibility": "READY",
            }
            for label in ("CLUSTER", "NODE")
        ]
        inventory["regions"][0]["kmsKeys"] = [
            {"aliasName": body["desiredResources"]["KMS_KEY"], "eligibility": "READY", "keyArn": "wrong"}
        ]
        assert post(first, "verify", 10)[0] == 409
        inventory["regions"][0]["kmsKeys"][0]["keyArn"] = key_arn
        verified = post(first, "verify", 10)
        assert verified[0] == 200 and verified[1]["status"] == "COMPLETED", verified
        assert call("GET", base + "/" + first["requestId"])[1]["status"] == "COMPLETED"
        assert call("GET", base + "/" + original["requestId"])[1]["status"] == "APPROVED"
        assert len(dispatches) == 2
        return
    assert (
        call(
            "POST",
            base + "/" + first["requestId"] + "/execution",
            {
                "action": "decide",
                "version": 5,
                "approved": True,
                "reason": "test",
                "certificateSha256": done[1]["certificate"]["sha256"],
            },
            role="PLATFORM_ARCHITECT",
            actor="pa",
        )[0]
        == 409
    )
    assert post(first, "start", 5)[0] == 409
    assert call("GET", base + "/" + original["requestId"])[1]["status"] == "APPROVED"
    assert call("GET", base + "/" + first["requestId"])[1]["status"] == "COMPLETED"
    new = call("POST", base, body)
    assert new[0] == 201 and new[1]["requestId"] != first["requestId"]
    assert len(dispatches) == 1

    # A new customer key makes the second request stale before dispatch.
    revised = request("Treadstone-DMO-DEV4")
    key = revised["desiredResources"].pop("KMS_KEY")
    revised["missingResources"].remove("KMS_KEY")
    revised["requestedActions"].remove("CREATE_KMS_KEY")
    inventory["regions"][0]["kmsKeys"] = [{"aliasName": key, "eligibility": "READY"}]
    assert call("POST", base, revised, actor="other-engineer")[0] == 409
    assert call("GET", base + "/" + second["requestId"])[1]["status"] == "APPROVED"
    updated = call("POST", base, revised)
    assert updated[0] == 201 and updated[1]["status"] == "REQUESTED"
    assert updated[1]["requestId"] != second["requestId"]
    assert call("GET", base + "/" + second["requestId"])[1]["status"] == "FAILED"
    assert post(second, "authorization", 1)[0] == 409
    assert call("GET", base + "/" + new[1]["requestId"])[1]["status"] == "REQUESTED"
    assert len(dispatches) == 1

    # Discard these simulated status changes. Only closed dedicated failures
    # can be ignored when evaluating the account offboarding checklist.
    with (
        psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db,
        db.transaction(force_rollback=True),
    ):
        row = db.execute(
            "SELECT * FROM environment_management.cloud_connections WHERE connection_id=%s", [connection]
        ).fetchone()
        service = Mock(db=db)

        def blocked():
            return (
                "Resolve outstanding account setup/remediation requests."
                in cloud_offboarding.inventory(service, row)[0]["blockers"]
            )

        assert blocked()
        db.execute(
            "UPDATE environment_management.bootstrap_remediation_requests SET status='FAILED' WHERE account_id=%s AND status<>'COMPLETED'",
            [account],
        )
        assert blocked()
        db.execute(
            "UPDATE environment_management.bootstrap_remediation_requests SET status='COMPLETED' WHERE request_id=%s",
            [original["requestId"]],
        )
        assert not blocked()
