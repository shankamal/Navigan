"""Environment-2.0 planning tests. No AWS sessions, provisioning or Terraform apply."""

from copy import deepcopy
import json
from navigan.modules.environment_management.bootstrap_apply_authorization import apply_template
from dataclasses import replace
from itertools import combinations
from unittest.mock import patch

import pytest
import test_governed_bootstrap_executor as fixtures

from navigan.modules.environment_management.bootstrap_authorization import plan_authorization_template
from navigan.modules.environment_management.bootstrap_contract import (
    DEDICATED_ACTIONS,
    BootstrapContractError,
    dedicated_names,
    digest,
    validate_fresh_scope,
)
from navigan.modules.environment_management.bootstrap_control import check_dedicated_inventory
from navigan.modules.environment_management.bootstrap_spec import (
    AWS,
    certify_resource_projection,
    resource_facts,
    spec,
)
from navigan.modules.environment_management.models import CreateBootstrapRemediation

worker = fixtures.worker
KINDS = tuple(DEDICATED_ACTIONS)
SUBSETS = [subset for n in range(1, 4) for subset in combinations(KINDS, n)]


def scoped(missing=KINDS):
    fixture = fixtures.ExecutorTests()
    fixture.setUp()
    request = fixture.request
    name = "Treadstone-DMO-DEV3"
    names = dedicated_names(fixture.customer, fixture.account, request["region"], name)
    request.update(
        dedicatedEnvironment=name,
        dedicatedConnectionId=fixture.connection["connection_id"],
        missingResources=list(missing),
        requestedActions=[DEDICATED_ACTIONS[k] for k in missing],
        desiredResources={k: names[k] for k in missing},
    )
    fixture.document = spec(request, {}, None, None, worker.PROVIDER_VERSION)
    fixture.binding = replace(
        fixture.binding, terraform_version="1.16.2", expected_spec_sha256=digest(fixture.document)
    )
    fixture.inventory = {
        "account": {"accountId": fixture.account},
        "roleArn": request["discoveryRoleArn"],
        "iamRoles": [
            {"roleName": names[k], "roleType": k.split("_")[1], "eligibility": "READY"}
            for k in KINDS[:2]
            if k not in missing
        ],
        "regions": [
            {
                "region": request["region"],
                "kmsKeys": []
                if "KMS_KEY" in missing
                else [{"aliasName": names["KMS_KEY"], "eligibility": "READY"}],
            }
        ],
    }
    return fixture


def projected(document):
    projected_changes = []
    refs = []
    for kind, definitions in document["resource"].items():
        for label, values in definitions.items():
            addr = f"{kind}.{label}"
            after = {k: v for k, v in values.items() if k != "depends_on"}
            unknown = {"id": True}
            if kind == "aws_kms_key":
                after["timeouts"] = None
                if "policy" not in values:
                    refs.append({"address": addr, "expressions": {}})
                    unknown["policy"] = True
            if kind == "aws_kms_alias":
                target = after.pop("target_key_id")
                unknown["target_key_id"] = True
                refs.append(
                    {
                        "address": addr,
                        "expressions": {
                            "target_key_id": {
                                "constant_value": target,
                                "references": ["aws_kms_key.environment.key_id", "aws_kms_key.environment"],
                            }
                        },
                    }
                )
            projected_changes.append(
                {
                    "address": addr,
                    "type": kind,
                    "mode": "managed",
                    "provider_name": AWS,
                    "change": {
                        "actions": ["create"],
                        "before": None,
                        "after": after,
                        "after_unknown": unknown,
                    },
                }
            )
    return {
        "terraform_version": "1.16.2",
        "format_version": "1.2",
        "complete": True,
        "applyable": True,
        "errored": False,
        "resource_changes": projected_changes,
        "configuration": {"root_module": {"resources": refs}},
    }


def test_full_environment_scope_and_frontend_agreement():
    names = dedicated_names("CUS-test-123", "123456789012", "ap-south-1", "Payments")
    assert names["KMS_KEY"] == "alias/navigan-test-123-eks-payments-74cf2916d599145d"
    data = [
        dedicated_names("CUS-" + "x" * 32, "123456789012", "ap-south-1", value)
        for value in (
            "Treadstone-DMO-DEV2",
            "Treadstone-DMO-DEV3",
            "Treadstone-DMO-DEV4",
            "Treadstone DMO DEV3",
            "a" * 150,
            "b" + "a" * 149,
            "环境",
        )
    ]
    for kind in KINDS:
        assert len({item[kind] for item in data}) == len(data)
        assert max(len(item[kind]) for item in data) <= 64


@pytest.mark.parametrize("missing", SUBSETS)
def test_each_subset_read_only_scope_and_fresh_worker_plan(missing):
    f = scoped(missing)
    check_dedicated_inventory(f.request, f.inventory)
    template = plan_authorization_template(
        f.binding,
        f.request,
        f.connection,
        platform_plan_principal="arn:aws:iam::900000000000:role/Planner",
        external_id="z" * 64,
        existing_kms_key_arn="",
        now=f.now,
        expires_at=f.expiry,
        historical_ownership=False,
        approved_lineage_exists=False,
        mandatory_names_present=False,
    )
    statements = template["Resources"]["PlanningRole"]["Properties"]["Policies"][0]["PolicyDocument"][
        "Statement"
    ]
    allowed = [s for s in statements if s["Effect"] == "Allow"]
    assert ("kms:ListAliases" in str(allowed)) == ("KMS_KEY" in missing)
    assert not any(
        action in str(allowed) for action in ["kms:Create", "iam:Create", "iam:PassRole", "secretsmanager:"]
    )
    assert "NaviganProvisioningRole" not in str(f.document)
    addresses = {x["address"] for x in resource_facts(f.document)}
    assert ("aws_iam_role.cluster" in addresses) == ("EKS_CLUSTER_ROLE" in missing)
    assert ("aws_iam_role.node" in addresses) == ("EKS_NODE_ROLE" in missing)
    assert ("aws_kms_key.environment" in addresses) == ("KMS_KEY" in missing)
    assert ("aws_kms_alias.environment" in addresses) == ("KMS_KEY" in missing)
    assert len(addresses) == sum(
        {"EKS_CLUSTER_ROLE": 2, "EKS_NODE_ROLE": 4, "KMS_KEY": 2}[k] for k in missing
    )
    f.module.decode.return_value = projected(f.document)
    f.session.client.side_effect = lambda name, **kw: {"iam": f.iam, "kms": f.kms_client}[name]
    f.kms_client.get_paginator.return_value.paginate.return_value = [{"Aliases": []}]
    with (
        patch.object(worker, "verify_plan_grant", return_value=f.grant),
        patch.object(worker, "get_policy_record", side_effect=lambda _, arn: f.managed[arn]),
    ):
        result = worker.execute_plan(
            f.binding,
            f.request,
            template,
            principals={},
            external_id=None,
            kms_key_arn="",
            platform=f.session,
            customer=f.session,
            artifacts=f.artifacts,
            attempt_id=f.attempt,
            expiry=f.expiry,
            executable="fixture",
            lockfile="unused",
            now=lambda: f.now,
            module_class=f.module_class,
        )
    assert result["resources"] == resource_facts(f.document)
    f.module.create_plan.assert_called_once_with()
    f.module.execute.assert_not_called()
    f.artifacts.require_fresh_state.assert_called_once_with(f.binding)
    f.artifacts.get.assert_not_called()
    f.artifacts.put.assert_called_once_with(worker.plan_artifact_key(f.binding, f.attempt), f.raw)
    with pytest.raises(BootstrapContractError, match="DEDICATED_PLAN_ONLY"):
        f.apply()


def test_no_dedicated_replacements_or_partial_inventory():
    f = scoped(("KMS_KEY",))
    for inv in [
        scoped().inventory,
        scoped(("EKS_NODE_ROLE",)).inventory,
        scoped(("EKS_CLUSTER_ROLE",)).inventory,
    ]:
        with pytest.raises(BootstrapContractError):
            check_dedicated_inventory(f.request, inv)
    f.inventory["iamRoles"][0]["eligibility"] = "BLOCKED"
    with pytest.raises(BootstrapContractError, match="DEDICATED_NAME_CONFLICT"):
        check_dedicated_inventory(f.request, f.inventory)
    f.inventory["iamRoles"][0]["eligibility"] = "READY"
    f.inventory["regions"][0]["kmsKeys"] = [
        {"aliasName": f.request["desiredResources"]["KMS_KEY"], "eligibility": "READY"}
    ]
    with pytest.raises(BootstrapContractError):
        check_dedicated_inventory(f.request, f.inventory)


def test_no_unrequested_or_cross_environment_resources():
    f = scoped()
    fields = CreateBootstrapRemediation.model_fields
    valid = {**{k: v for k, v in f.request.items() if k in fields}, "confirmed": True}
    CreateBootstrapRemediation.model_validate(valid)
    for changes in (
        {"dedicatedEnvironment": "Treadstone-DMO-DEV2"},
        {"region": "us-west-2"},
        {"dedicatedConnectionId": None},
        {"customerId": "CUS-other"},
        {"desiredResources": {**valid["desiredResources"], "EKS_NODE_ROLE": "arbitrary"}},
        {
            "missingResources": ["PROVISIONING_ROLE"],
            "requestedActions": ["CREATE_PROVISIONING_ROLE"],
            "desiredResources": {"PROVISIONING_ROLE": "NaviganProvisioningRole"},
        },
        {"missingResources": [], "requestedActions": [], "desiredResources": {}},
        {"confirmed": False},
    ):
        with pytest.raises(ValueError):
            CreateBootstrapRemediation.model_validate({**valid, **changes})
    with pytest.raises(BootstrapContractError):
        validate_fresh_scope(
            f.request,
            {**f.connection, "connection_id": "CAC-" + "f" * 32},
            historical_ownership=False,
            approved_lineage_exists=False,
            mandatory_names_present=False,
        )


@pytest.mark.parametrize("value", [{"create": "1h"}, {}, "override"])
def test_dedicated_key_rejects_timeout_overrides(value):
    doc = scoped(("KMS_KEY",)).document
    plan = projected(doc)
    plan["resource_changes"][0]["change"]["after"]["timeouts"] = value
    with pytest.raises(BootstrapContractError, match="UNAPPROVED_KMS_TIMEOUTS"):
        certify_resource_projection(plan, doc, "1.16.2")


@pytest.mark.parametrize(
    "change", ["alias", "key", "literal", "mixed", "omitted", "rotation", "extra", "replace", "policy"]
)
def test_certification_rejects_substitution(change):
    doc = scoped(("KMS_KEY",)).document
    plan = projected(doc)
    key, alias = plan["resource_changes"]
    target = plan["configuration"]["root_module"]["resources"][0]["expressions"]["target_key_id"]
    if change == "alias":
        alias["change"]["after"]["target_key_id"] = "existing-key"
    elif change == "key":
        target["references"] = ["aws_kms_key.other.key_id", "aws_kms_key.other"]
    elif change == "literal":
        target["constant_value"] = "existing-key"
    elif change == "mixed":
        target["constant_value"] += "-suffix"
    elif change == "omitted":
        target.pop("constant_value")
    elif change == "rotation":
        key["change"]["after"]["enable_key_rotation"] = False
    elif change == "extra":
        plan["resource_changes"].append(deepcopy(alias))
    elif change == "replace":
        key["change"]["actions"] = ["delete", "create"]
    elif change == "policy":
        key["change"]["after"]["policy"] = "{}"
    with pytest.raises(BootstrapContractError):
        certify_resource_projection(plan, doc, "1.16.2")


def test_worker_refuses_alias_that_appeared_after_approval():
    f = scoped(("KMS_KEY",))
    f.session.client.side_effect = lambda name, **kw: {"iam": f.iam, "kms": f.kms_client}[name]
    f.kms_client.get_paginator.return_value.paginate.return_value = [
        {"Aliases": []},
        {"Aliases": [{"AliasName": f.request["desiredResources"]["KMS_KEY"]}]},
    ]
    with (
        patch.object(worker, "verify_plan_grant", return_value=f.grant),
        pytest.raises(BootstrapContractError, match="DEDICATED_ALIAS_ALREADY_EXISTS"),
    ):
        worker.execute_plan(
            f.binding,
            f.request,
            {},
            principals={},
            external_id=None,
            kms_key_arn="",
            platform=f.session,
            customer=f.session,
            artifacts=f.artifacts,
            attempt_id=f.attempt,
            expiry=f.expiry,
            executable="fixture",
            lockfile="unused",
            now=lambda: f.now,
            module_class=f.module_class,
        )
    f.module.create_plan.assert_not_called()


def executable(missing):
    f = scoped(missing)
    f.request["dedicatedApply"] = True
    f.document = spec(f.request, {}, None, None, worker.PROVIDER_VERSION)
    f.binding = replace(f.binding, expected_spec_sha256=digest(f.document))
    f.plan = projected(f.document)
    f.module.decode.return_value = f.plan
    resources = f.document["resource"]
    f.managed = {
        p["policy_arn"]: f.managed[p["policy_arn"]]
        for p in resources.get("aws_iam_role_policy_attachment", {}).values()
    }
    f.certificate = replace(
        f.certificate,
        binding_sha256=f.binding.identity,
        plan_json_sha256=digest(f.plan),
        resource_count=len(f.plan["resource_changes"]),
        managed_policy_sha256=digest(f.managed),
    )
    f.session.client.side_effect = lambda name, **kw: {"iam": f.iam, "kms": f.kms_client}[name]
    f.kms_client.get_paginator.return_value.paginate.return_value = [{"Aliases": []}]
    f.artifacts.verify_state.return_value = {"sha256": "a" * 64, "version": "state-version", "keyArn": f.kms}
    if "KMS_KEY" in missing:
        f.kms_client.describe_key.return_value["KeyMetadata"]["MultiRegion"] = False
        tags = resources["aws_kms_key"]["environment"]["tags"]
        f.kms_client.list_resource_tags.return_value = {
            "Tags": [{"TagKey": k, "TagValue": v} for k, v in tags.items()]
        }
        f.kms_client.get_key_rotation_status.return_value = {
            "KeyRotationEnabled": True,
            "RotationPeriodInDays": 365,
        }
        f.kms_client.get_key_policy.return_value = {
            "Policy": json.dumps(
                {
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": {"AWS": "arn:aws:iam::" + f.account + ":root"},
                            "Action": "kms:*",
                            "Resource": "*",
                        }
                    ]
                }
            )
        }
    return f


@pytest.mark.parametrize("missing", SUBSETS)
def test_apply_binds_only_certified_dedicated_subset(missing):
    f = executable(missing)
    template = apply_template(
        f.binding,
        f.document,
        f.managed,
        "arn:aws:iam::900000000000:role/ApplyWorker",
        "y" * 64,
        f.now,
        f.expiry,
        dedicated=True,
    )
    resources = template["Resources"]
    assert set(resources) == ({"ApplyRole", "NodeBoundary"} if "EKS_NODE_ROLE" in missing else {"ApplyRole"})
    grant = resources["ApplyRole"]["Properties"]["Policies"][0]["PolicyDocument"]
    for denied in [
        "iam:PassRole",
        "iam:PutRolePolicy",
        "kms:PutKeyPolicy",
        "kms:Decrypt",
        "kms:UpdateAlias",
        "kms:ScheduleKeyDeletion",
        "secretsmanager:",
        "NaviganProvisioningRole",
        "iam:DeleteRole",
    ]:
        assert denied not in str(grant)
    assert ("kms:CreateKey" in str(grant)) == ("KMS_KEY" in missing)
    if "KMS_KEY" in missing:
        tags = f.document["resource"]["aws_kms_key"]["environment"]["tags"]
        expected = {"aws:ResourceTag/" + k: v for k, v in tags.items()}
        rotate = next(g for g in grant["Statement"] if "kms:EnableKeyRotation" in g.get("Action", []))
        tag = next(g for g in grant["Statement"] if g.get("Action") == "kms:TagResource")
        assert rotate["Condition"]["StringEquals"] == expected
        assert tag["Condition"]["Null"] == {k: "true" for k in expected}
    assert f.binding.request_id in str(grant)
    result = f.apply(external_id=None, kms_key_arn=None)
    assert result["outcome"] == "VERIFY_REQUIRED"
    f.module.execute.assert_called_once_with(f.raw)
    f.module.create_plan.assert_not_called()


def test_dedicated_key_binding_drift_before_and_after_execution():
    f = executable(("KMS_KEY",))
    alias = f.request["desiredResources"]["KMS_KEY"]
    f.kms_client.get_paginator.return_value.paginate.side_effect = [
        [{"Aliases": []}],
        [{"Aliases": [{"AliasName": alias}]}],
    ]
    with pytest.raises(BootstrapContractError, match="DEDICATED_ALIAS_ALREADY_EXISTS"):
        f.apply(external_id=None, kms_key_arn=None)
    f.module.execute.assert_not_called()
    f = executable(("KMS_KEY",))
    f.kms_client.get_key_rotation_status.return_value = {"KeyRotationEnabled": False}
    with pytest.raises(BootstrapContractError, match="CREATED_KEY_MISMATCH"):
        f.apply(external_id=None, kms_key_arn=None)
    f.module.execute.assert_called_once_with(f.raw)
    f.plan["configuration"]["root_module"]["resources"][0]["expressions"]["policy"] = {
        "constant_value": "bad"
    }
    with pytest.raises(BootstrapContractError, match="UNAPPROVED_KEY_POLICY"):
        certify_resource_projection(f.plan, f.document, f.binding.terraform_version)
