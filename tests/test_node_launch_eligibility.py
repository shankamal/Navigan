"""Offline checks against planned instance types, including partial EKS recovery."""

from unittest.mock import Mock

import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError

from test_system_node_plan import functions


ACCOUNT = "123456789012"


def group(*types, name="system", actions=("create",), mode="managed"):
    return {
        "type": "aws_eks_node_group",
        "mode": mode,
        "address": f'aws_eks_node_group.this["{name}"]',
        "change": {"actions": list(actions), "after": {"instance_types": list(types)}},
    }


@pytest.fixture
def runner():
    namespace = functions()
    namespace.update(ClientError=ClientError, BotoCoreError=BotoCoreError, Config=Config, boto3=Mock())
    return namespace


@pytest.fixture
def clients():
    ec2 = Mock()
    ec2.describe_instance_types.return_value = {
        "InstanceTypes": [{"InstanceType": "t3.medium", "FreeTierEligible": False}]
    }
    account = Mock(
        return_value={"accountId": ACCOUNT, "accountPlanType": "FREE", "accountPlanStatus": "ACTIVE"}
    )
    return {"ec2": ec2, "eks": Mock(), "get_account_plan": account}


def check(runner, clients, *resources, mode="plan", app=False):
    request = {"mode": mode, "environment": {"configuration": {"account": {"accountId": ACCOUNT}}}}
    if app:
        request["applicationGroup"] = {"name": "apps"}
    runner["check_plan_targets"]({"resource_changes": list(resources)}, request, clients)


@pytest.mark.parametrize("mode", ["plan", "apply"])
@pytest.mark.parametrize("app", [True, False])
def test_free_account_stops_new_system_or_application_pool(runner, clients, mode, app):
    with pytest.raises(ValueError, match="Free Tier.*t3.medium"):
        check(runner, clients, group("t3.medium", name="apps" if app else "system"), mode=mode, app=app)


def test_check_all_choices_and_refresh_paid_plan_before_apply(runner, clients):
    clients["ec2"].describe_instance_types.return_value["InstanceTypes"].append(
        {"InstanceType": "m7i-flex.large", "FreeTierEligible": True}
    )
    plan = clients["get_account_plan"].return_value
    plan["accountPlanType"] = "PAID"
    resources = [group("m7i-flex.large"), group("m7i-flex.large", "t3.medium", name="apps")]
    check(runner, clients, *resources)
    clients["ec2"].describe_instance_types.assert_called_once_with(
        InstanceTypes=["m7i-flex.large", "t3.medium"]
    )
    plan["accountPlanType"] = "FREE"
    with pytest.raises(ValueError, match="Free Tier.*t3.medium"):
        check(runner, clients, *resources, mode="apply")
    assert clients["get_account_plan"].call_count == 2


def test_eligible_application_pool_ignores_existing_system_type(runner, clients):
    clients["ec2"].describe_instance_types.return_value = {
        "InstanceTypes": [{"InstanceType": "c7i-flex.large", "FreeTierEligible": True}]
    }
    check(
        runner, clients, group("t3.medium", actions=["no-op"]), group("c7i-flex.large", name="apps"), app=True
    )
    clients["ec2"].describe_instance_types.assert_called_once_with(InstanceTypes=["c7i-flex.large"])
    clients["get_account_plan"].assert_not_called()


@pytest.mark.parametrize("mode", ["plan", "apply", "storage-plan", "storage-apply"])
def test_no_launch_checks_for_existing_or_adopted_groups(runner, clients, mode):
    check(
        runner,
        clients,
        group(mode="data", actions=["read"]),
        group(actions=["no-op"]),
        group(actions=["update"]),
        group(actions=["delete"]),
        mode=mode,
    )
    clients["ec2"].describe_instance_types.assert_not_called()
    clients["get_account_plan"].assert_not_called()


@pytest.mark.parametrize(
    "types,unknown",
    [
        ([], False),
        ([None], False),
        ([""], False),
        ("t3.medium", False),
        (["t3.medium"], True),
        (["t3.medium"], [True]),
    ],
)
def test_unknown_launch_types_cannot_pass(runner, clients, types, unknown):
    res = group()
    res["change"]["after"]["instance_types"] = types
    res["change"]["after_unknown"] = {"instance_types": unknown}
    with pytest.raises(ValueError, match="instance types"):
        check(runner, clients, res)
    clients["ec2"].describe_instance_types.assert_not_called()


@pytest.mark.parametrize(
    "records",
    [
        [],
        [{"InstanceType": "t3.medium"}],
        [{"InstanceType": "another", "FreeTierEligible": True}],
        [{"InstanceType": "t3.medium", "FreeTierEligible": "false"}],
        [{"InstanceType": "t3.medium", "FreeTierEligible": True}] * 2,
    ],
)
def test_incomplete_or_untrusted_metadata_blocks(runner, clients, records):
    clients["ec2"].describe_instance_types.return_value = {"InstanceTypes": records}
    with pytest.raises(ValueError, match="eligibility"):
        check(runner, clients, group("t3.medium"))


@pytest.mark.parametrize(
    "fields",
    [
        {"accountId": "999999999999"},
        {"accountPlanStatus": "EXPIRED"},
        {"accountPlanStatus": "NOT_STARTED"},
        {"accountPlanType": None},
    ],
)
def test_mismatched_or_unavailable_account_plan_blocks(runner, clients, fields):
    clients["get_account_plan"].return_value.update({"accountPlanType": "PAID", **fields})
    with pytest.raises(ValueError, match="account plan"):
        check(runner, clients, group("t3.medium"))


@pytest.mark.parametrize("service", ["ec2", "freetier"])
def test_aws_failures_do_not_leak_detail(runner, clients, service):
    if service == "ec2":
        clients["ec2"].describe_instance_types.side_effect = EndpointConnectionError(endpoint_url="PRIVATE")
    else:
        clients["get_account_plan"].side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "PRIVATE"}}, "GetAccountPlanState"
        )
    with pytest.raises(ValueError) as error:
        check(runner, clients, group("t3.medium"))
    assert "PRIVATE" not in str(error.value)
    assert error.value.__suppress_context__


def test_plan_lookup_uses_verified_customer_credentials_only_when_needed(runner):
    factory = runner["boto3"].client
    factory.return_value.assume_role.return_value = {
        "Credentials": {"AccessKeyId": "temp", "SecretAccessKey": "test", "SessionToken": "session"}
    }
    target = runner["assumed_clients"](
        {"customerId": "customer", "clusterId": "cluster", "provisioningRoleArn": "role"},
        {"location": {"region": "ap-south-1"}},
        "external",
    )
    assert all(call.args != ("freetier",) for call in factory.call_args_list)
    target["get_account_plan"]()
    factory.assert_called_with(
        "freetier",
        region_name="us-east-1",
        aws_access_key_id="temp",
        aws_secret_access_key="test",
        aws_session_token="session",
        config=factory.call_args_list[1].kwargs["config"],
    )
    factory.return_value.get_account_plan_state.assert_called_once_with()


def test_region_catalog_checks_all_batches(runner, clients):
    def describe(InstanceTypes):
        return {
            "InstanceTypes": [
                {"InstanceType": name, "FreeTierEligible": name != "x100.large"} for name in InstanceTypes
            ]
        }

    clients["ec2"].describe_instance_types.side_effect = describe
    resources = [group(f"x{i:03d}.large", name=f"apps-{i}") for i in range(101)]
    with pytest.raises(ValueError, match="Free Tier.*x100.large"):
        check(runner, clients, *resources)
    assert clients["ec2"].describe_instance_types.call_count == 2


def test_replacement_cannot_escape_type_check_or_destructive_policy(runner, clients):
    replace = group("t3.medium", actions=["delete", "create"])
    with pytest.raises(ValueError, match="Free Tier.*t3.medium"):
        check(runner, clients, replace)
    clients["get_account_plan"].return_value["accountPlanType"] = "PAID"
    check(runner, clients, replace)
    result = runner["security_scan"](
        {"resource_changes": [replace]},
        {
            "mode": "plan",
            "configuration": {"endpointAccess": "PRIVATE", "nodeGroups": []},
        },
    )
    assert any(finding["rule"] == "NO_DESTRUCTIVE_CHANGES" for finding in result["findings"])
