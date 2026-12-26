"""Offline Keystone DMO v4 replay. All cloud services and Terraform output are simulated."""

from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from navigan.modules.cluster_management import certification, plan_policy, status_handler
from navigan.modules.cluster_management.models import Action
from navigan.modules.cluster_management.service import Service
from navigan.shared.errors import ApiError
from provisioning.runner import node_recovery
from test_cluster import row, repository
from test_provisioning import configured
from test_system_node_plan import functions


CLUSTER = "keystone-dmo-eks"
NAME = CLUSTER + "-system-ng"
NODE = f'aws_eks_node_group.this["{NAME}"]'
LT = f'aws_launch_template.node["{NAME}"]'
BASE = {
    "aws_eks_cluster.this": CLUSTER,
    LT: "lt-02c9f6ca1885087a2",
    "aws_security_group.managed_nodes": "sg-0231e2fa484cad20a",
    "aws_vpc_security_group_egress_rule.managed_nodes_ipv4": "sgr-0ca453bd89ee0263b",
    "aws_vpc_security_group_ingress_rule.managed_nodes_self": "sgr-0964727b68d6f744b",
    "aws_vpc_security_group_ingress_rule.managed_nodes_from_control_plane_https": "sgr-0718575ffdf143a00",
    "aws_vpc_security_group_ingress_rule.control_plane_from_managed_nodes_https": "sgr-07dcdeb9d5ada5fb0",
    "aws_vpc_security_group_ingress_rule.managed_nodes_from_control_plane_kubelet": "sgr-005f01cbf381b68f6",
}
ACCOUNT = "732343865059"
CID = "CLU-c7cd53ce9b0945018153458c3c74ee2c"
PREFIX = f"arn:aws:eks:ap-south-1:{ACCOUNT}:"
ARN = PREFIX + f"nodegroup/{CLUSTER}/{NAME}/failed"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/NaviganEksNodeRole-DEMO-0012"
ASG = "eks-keystone-dmo-eks-system-ng-06d155a8-7ee6-bb0e-1ad8-8ed728e9061e"
SUBNETS = ["subnet-0a5834857532572f0", "subnet-0c2da50d752953a76"]
VPC = "vpc-035f7493ee63f010a"
TYPE = "c7i-flex.large"
OLD = "t3.medium"
BODY = {"version": 1, "comments": "Recover failed system workers", "recoveryInstanceType": TYPE}
SHA = hashlib.sha256(b"saved plan").hexdigest()
TAGS = {"ManagedBy": "Navigan", "NaviganClusterId": CID, "NaviganNodePurpose": "SYSTEM", "Environment": "DEV"}
CREATED = datetime(2026, 12, 25, 4, 11, tzinfo=timezone.utc)


@pytest.fixture
def api(monkeypatch):
    value = row("FAILED")
    value.update(
        cluster_id=CID,
        cluster_name=CLUSTER,
        environment_approved_version=4,
        terraform_module_version="1.1.0",
        plan_sha256="e" * 64,
        provider_execution_id="project:failed",
        provisioning_role_arn=f"arn:aws:iam::{ACCOUNT}:role/NaviganProvisioningRole",
        terraform_state_key=f"customers/CUS-test/environments/ENV-test/clusters/{CLUSTER}/terraform.tfstate",
        execution_artifact_prefix=f"executions/CUS-test/{CID}/" + "a" * 36,
    )
    value["configuration"].update(
        blueprintName="environment-default",
        kubernetesVersion="1.37",
        tags={},
        nodeGroups=[
            {
                "name": NAME,
                "purpose": "SYSTEM",
                "instanceTypes": [OLD],
                "managementMode": "MANAGED",
                "minSize": 2,
                "maxSize": 2,
                "desiredSize": 2,
                "capacityType": "ON_DEMAND",
            }
        ],
    )
    value["workflow"].update(
        approved={"by": "architect"},
        lastExecution={
            "buildId": "project:failed",
            "status": "FAILED",
            "mode": "apply",
            "completedAt": "2026-12-25T04:22:01+00:00",
        },
    )
    repo = repository("PLATFORM_ARCHITECT", value, "architect")
    repo.failed_initial_apply.return_value = {
        "failedBuildId": "project:failed",
        "failedPrefix": value["execution_artifact_prefix"],
        "failedPlanSha256": value["plan_sha256"],
        "startedAt": "2026-12-25T04:10:00+00:00",
        "failedAt": value["workflow"]["lastExecution"]["completedAt"],
    }
    repo.pinned_environment_snapshot.return_value = (
        {"customer_id": "CUS-test", "status": "ACTIVE", "customer_status": "ACTIVE"},
        {
            "configuration": {
                "account": {"accountId": ACCOUNT},
                "location": {"region": "ap-south-1"},
                "tags": {"Environment": "DEV"},
                "iam": {"nodeRole": {"roleArn": ROLE}},
                "network": {"vpc": {"vpcId": VPC}, "nodeSubnets": [{"subnetId": s} for s in SUBNETS]},
                "extensions": {
                    "provisioningContract": {"instanceTypes": [OLD, {"instanceType": TYPE}, "m7i-flex.large"]}
                },
            }
        },
    )
    provisioner, _, cb = configured(monkeypatch)
    cb.start_build.return_value = {"build": {"id": "project:build"}}
    return Service(repo, "correlation", provisioner)


def payload(api):
    return json.loads(api.provisioner.s3.put_object.call_args.kwargs["Body"])


def artifact(value):
    raw = json.dumps(value).encode()
    return dict(
        Body=BytesIO(raw),
        ContentLength=len(raw),
        ServerSideEncryption="aws:kms",
        Metadata={"sha256": hashlib.sha256(raw).hexdigest()},
    )


@pytest.fixture
def job(api, monkeypatch):
    old = deepcopy(api.repo.get.return_value)
    api.change(CID, "plan", BODY)
    req = payload(api)
    original = {
        **req,
        "mode": "apply",
        "artifactPrefix": old["execution_artifact_prefix"],
        "approvedPlanSha256": old["plan_sha256"],
    }
    original.pop("nodeGroupRecovery")
    states = {"version": 4, "serial": 9, "lineage": "original", "resources": []}
    plan = {"complete": True, "resource_changes": []}
    for address, identity in {**BASE, NODE: CLUSTER + ":" + NAME}.items():
        kind, resource_name = address.split("[")[0].split(".")
        attrs = {"id": identity}
        if address == "aws_eks_cluster.this":
            attrs.update(arn=PREFIX + "cluster/" + CLUSTER)
        if address == LT:
            attrs.update(latest_version=1)
        inst = {"attributes": attrs}
        if address in (LT, NODE):
            inst["index_key"] = NAME
        if address == NODE:
            inst["status"] = "tainted"
            attrs.update(
                arn=ARN,
                cluster_name=CLUSTER,
                node_group_name=NAME,
                instance_types=[OLD],
                node_role_arn=ROLE,
                subnet_ids=SUBNETS,
                capacity_type="ON_DEMAND",
                launch_template=[{"id": BASE[LT], "version": "1"}],
                taint=[{"key": "navigan.io/system-only", "effect": "NO_SCHEDULE", "value": "true"}],
                labels={
                    "navigan.io/managed-by": "navigan",
                    "navigan.io/platform-services": "true",
                    "navigan.io/node-purpose": "system",
                },
                tags=TAGS,
                scaling_config=[{"min_size": 2, "max_size": 2, "desired_size": 2}],
                update_config=[{"max_unavailable_percentage": 25}],
            )
        states["resources"].append(
            {"mode": "managed", "type": kind, "name": resource_name, "instances": [inst]}
        )
        delta = {"actions": ["no-op"], "before": deepcopy(attrs), "after": deepcopy(attrs)}
        item = {"address": address, "type": kind, "mode": "managed", "change": delta}
        if address == NODE:
            item["action_reason"] = "replace_because_tainted"
            delta.update(
                actions=["delete", "create"], after_unknown={"id": True, "launch_template": [{"name": True}]}
            )
            delta["after"].pop("arn")
            delta["after"].pop("id")
            delta["after"]["instance_types"] = [TYPE]
        plan["resource_changes"].append(item)
    clients = {k: MagicMock() for k in ("eks", "ec2", "autoscaling", "service-quotas")}
    eks = clients["eks"]
    eks.describe_cluster.return_value = {
        "cluster": {
            "status": "ACTIVE",
            "arn": PREFIX + "cluster/" + CLUSTER,
            "tags": TAGS,
            "version": "1.37",
            "resourcesVpcConfig": {
                "vpcId": VPC,
                "endpointPublicAccess": False,
                "endpointPrivateAccess": True,
            },
        }
    }
    eks.list_nodegroups.return_value = {"nodegroups": [NAME]}
    scale = {"minSize": 2, "desiredSize": 2, "maxSize": 2}
    group = dict(
        status="CREATE_FAILED",
        nodegroupName=NAME,
        nodegroupArn=ARN,
        clusterName=CLUSTER,
        createdAt=CREATED,
        instanceTypes=[OLD],
        nodeRole=ROLE,
        tags=dict(TAGS),
        labels=deepcopy(attrs["labels"]),
        taints=deepcopy(attrs["taint"]),
        capacityType="ON_DEMAND",
        launchTemplate={"id": BASE[LT], "version": "1"},
        subnets=SUBNETS,
        scalingConfig=scale,
        resources={"autoScalingGroups": [{"name": ASG}]},
        health={
            "issues": [
                {
                    "code": "AsgInstanceLaunchFailures",
                    "message": "The specified instance type is not eligible for Free Tier.",
                }
            ]
        },
    )
    eks.describe_nodegroup.return_value = {"nodegroup": group}
    asg = dict(
        AutoScalingGroupName=ASG,
        AutoScalingGroupARN="arn:asg:original",
        CreatedTime=CREATED,
        Instances=[],
        DesiredCapacity=2,
        MinSize=2,
        MaxSize=2,
        SuspendedProcesses=[],
    )
    clients["autoscaling"].describe_auto_scaling_groups.return_value = {"AutoScalingGroups": [asg]}
    ec2 = clients["ec2"]
    types = {
        t: dict(
            InstanceType=t,
            FreeTierEligible=t == TYPE,
            ProcessorInfo={"SupportedArchitectures": ["x86_64"]},
            VCpuInfo={"DefaultVCpus": 2},
            MemoryInfo={"SizeInMiB": 4096},
            SupportedUsageClasses=["on-demand"],
        )
        for t in [TYPE, OLD]
    }
    ec2.describe_instance_types.side_effect = lambda InstanceTypes: {
        "InstanceTypes": [types[t] for t in InstanceTypes]
    }
    zones = ["ap-south-1a", "ap-south-1b"]
    ec2.describe_subnets.return_value = {
        "Subnets": [
            dict(SubnetId=s, AvailabilityZone=z, VpcId=VPC, State="available", AvailableIpAddressCount=251)
            for s, z in zip(SUBNETS, zones)
        ]
    }
    offers = [dict(Location=z, InstanceType=TYPE) for z in zones]
    ec2.describe_instance_type_offerings.return_value = {"InstanceTypeOfferings": offers}
    pages = {
        "describe_instances": [{"Reservations": []}],
        "describe_capacity_reservations": [{"CapacityReservations": []}],
    }

    def paginator(operation):
        p = MagicMock()
        p.paginate.return_value = pages[operation]
        return p

    ec2.get_paginator.side_effect = paginator
    quota = {"Value": 4}
    clients["service-quotas"].get_service_quota.return_value = {"Quota": quota}
    s3 = MagicMock()
    s3.get_object.side_effect = lambda Bucket, Key: artifact(
        original if Key.endswith("input.json") else states
    )
    runner = functions()
    runner.update(s3=s3, bucket="state-bucket", plan_policy=plan_policy, node_recovery=node_recovery, os=os)
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "project:build")
    return locals()


VALID = {"valid": True, "error_count": 0}


def assess(job):
    return job["runner"]["assess_plan"](job["plan"], job["req"], VALID, SHA, job["clients"])


@pytest.mark.parametrize(
    "key,value,reason",
    [
        ("complete", False, "incomplete"),
        ("errored", True, "errored"),
        ("deferred_changes", [{}], "deferred_changes"),
        ("action_invocations", [{}], "action_invocations"),
        ("resource_drift", [{"address": NODE}], "failed system group"),
        ("resource_drift", [None], "invalid entry"),
        ("resource_drift", True, "invalid drift list"),
    ],
)
def test_explain_recovery_block_without_bypassing_it(job, key, value, reason):
    job["plan"][key] = value
    with pytest.raises(ValueError, match=reason):
        assess(job)


def failed_create_refresh(job):
    """Model incomplete Create state and a provider read, without relying on live AWS."""
    raw = job["states"]["resources"][-1]["instances"][0]["attributes"]
    template = job["states"]["resources"][1]["instances"][0]["attributes"]
    template["name"] = "generated-system-template"
    pool = job["group"]
    pool["launchTemplate"]["name"] = template["name"]
    pool.update(amiType="AL2023_x86_64_STANDARD", releaseVersion="1.37.4-20261220", version="1.37")
    raw.update(arn=None, version=None, status=None, ami_type=None, release_version=None, resources=[])
    raw["launch_template"][0]["name"] = ""
    refreshed = deepcopy(raw)
    refreshed.update(
        arn=ARN,
        status="CREATE_FAILED",
        ami_type=pool["amiType"],
        version=pool["version"],
        release_version=pool["releaseVersion"],
        resources=[{"autoscaling_groups": [{"name": ASG}], "remote_access_security_group_id": ""}],
        disk_size=0,
    )
    refreshed["launch_template"][0]["name"] = template["name"]
    refreshed["update_config"][0]["max_unavailable"] = 0
    plan = job["plan"]
    plan["resource_drift"] = [
        {
            "address": NODE,
            "type": "aws_eks_node_group",
            "mode": "managed",
            "index": NAME,
            "change": {"actions": ["update"], "before": deepcopy(raw), "after": refreshed},
        }
    ]
    plan["resource_changes"][-1]["change"]["before"] = deepcopy(refreshed)
    return plan["resource_drift"][0]


def test_refresh_preserves_absent_optional_values(job):
    entry = failed_create_refresh(job)
    after = entry["change"]["after"]
    after.pop("disk_size")
    after["update_config"][0].pop("max_unavailable")
    after["resources"][0].pop("remote_access_security_group_id")
    job["plan"]["resource_changes"][-1]["change"]["before"] = deepcopy(after)
    assert assess(job)[1]["status"] == "PASSED"


def test_refresh_recovery_revalidates_on_apply(job, monkeypatch, installer_sessions):
    failed_create_refresh(job)
    value = certified_plan(job, monkeypatch)
    assert value["status"] == "PLAN_READY" and certification.certified(value)
    api = job["api"]
    api.provisioner.codebuild.start_build.return_value = {"build": {"id": "project:apply"}}
    api.change(CID, "apply", {"version": 3, "recoveryPlanSha256": SHA})
    req = payload(api)
    verify = job["runner"]["require_approved_plan"]
    verify(job["plan"], req, VALID, SHA, job["clients"])
    job["group"]["releaseVersion"] = "changed"
    with pytest.raises(ValueError):
        verify(job["plan"], req, VALID, SHA, job["clients"])
    job["group"]["releaseVersion"] = "1.37.4-20261220"
    job["asg"]["Instances"] = [{"LifecycleState": "Pending"}]
    with pytest.raises(ValueError):
        verify(job["plan"], req, VALID, SHA, job["clients"])


@pytest.mark.parametrize("address", BASE)
def test_no_refresh_allowed_on_base_resources(job, address):
    entry = failed_create_refresh(job)
    entry.update(address=address, type=address.partition(".")[0])
    with pytest.raises(ValueError, match="resource_drift"):
        assess(job)


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "extra",
        "unknown",
        "unrelated",
        "partial",
        "deferred",
        "action",
        "moved",
        "deposed",
        "import",
        "index",
        "stale-before",
        "stale-config",
        "stale-template",
        "live-override",
        "missing-evidence",
        "malformed",
        "live-template",
        "live-remote",
        "wrong-after",
        "status",
        "ami",
        "release",
        "version",
        "arn",
        "asg",
        "remote",
        "disk",
        "old-arn",
        "template-name",
        "template-id",
        "template-version",
        "old-name",
        "update",
        "launch-extra",
        "tags",
        "no-asg",
        "role",
    ],
)
def test_reject_unproven_refresh(job, fault):
    plan = job["plan"]
    entry = failed_create_refresh(job)
    delta = entry["change"]
    before, after = delta["before"], delta["after"]
    raw = job["states"]["resources"][-1]["instances"][0]["attributes"]
    if fault == "duplicate":
        plan["resource_drift"].append(deepcopy(entry))
    if fault == "extra":
        plan["resource_drift"].append(plan["resource_changes"][0])
    if fault == "unknown":
        delta["after_unknown"] = {"arn": True}
    if fault == "unrelated":
        after["unrecognized"] = "unexpected"
    if fault == "partial":
        plan["complete"] = False
    if fault == "deferred":
        plan["deferred_changes"] = [{}]
    if fault == "action":
        delta["actions"] = ["delete"]
    if fault == "moved":
        entry["previous_address"] = NODE
    if fault == "deposed":
        entry["deposed"] = "deposed"
    if fault == "import":
        delta["importing"] = {"id": "old"}
    if fault == "index":
        entry["index"] = "other"
    if fault == "stale-before":
        raw["arn"] = ARN + "-other"
    if fault == "stale-config":
        raw["scaling_config"][0]["min_size"] = 1
    if fault == "stale-template":
        job["states"]["resources"][1]["instances"][0]["attributes"]["name"] = "other"
    if fault == "live-override":
        job["group"]["diskSize"] = 100
    if fault == "live-template":
        job["group"]["launchTemplate"]["name"] = "other"
    if fault == "live-remote":
        job["group"]["resources"]["remoteAccessSecurityGroup"] = "sg-unsafe"
    if fault == "missing-evidence":
        job["group"].pop("releaseVersion")
    if fault == "malformed":
        before["launch_template"] = []
    if fault == "wrong-after":
        delta["after"] = dict(after, release_version="other")
    if fault in {"status", "version", "arn"}:
        after[fault] = "other"
    if fault == "ami":
        after["ami_type"] = "CUSTOM"
    if fault == "release":
        after["release_version"] = "other"
    if fault == "asg":
        after["resources"][0]["autoscaling_groups"][0]["name"] = "other"
    if fault == "remote":
        after["resources"][0]["remote_access_security_group_id"] = "sg-other"
    if fault == "disk":
        after["disk_size"] = 100
    if fault == "old-arn":
        raw["arn"] = before["arn"] = ARN + "-other"
    if fault.startswith("template-"):
        after["launch_template"][0][fault.split("-")[1]] = "other"
    if fault == "old-name":
        raw["launch_template"][0]["name"] = before["launch_template"][0]["name"] = "other"
    if fault == "update":
        after["update_config"][0]["max_unavailable"] = 1
    if fault == "launch-extra":
        after["launch_template"][0]["unexpected"] = True
    if fault == "tags":
        before["tags"] = raw["tags"] = {}
    if fault == "no-asg":
        after["resources"] = []
    if fault == "role":
        before["node_role_arn"] = raw["node_role_arn"] = "other"
    plan["resource_changes"][-1]["change"]["before"] = deepcopy(after)
    with pytest.raises(ValueError):
        assess(job)


def test_multiple_recovery_failures_hide_values_and_untrusted_keys(job):
    job["plan"].pop("complete")
    job["plan"]["resource_drift"] = [
        {
            "address": "aws_security_group.managed_nodes",
            "change": {
                "before": {"ingress": [], "private-key": None},
                "after": {"ingress": ["private-value"]},
            },
        },
        {"address": NODE, "change": {"before": {"arn": None}, "after": {"arn": "private-arn"}}},
        {"address": "private-address"},
    ]
    with pytest.raises(ValueError) as exc:
        assess(job)
    message = str(exc.value)
    assert "incomplete" in message and "resource_drift (3)" in message
    assert "aws_security_group.managed_nodes (ingress, other)" in message
    assert "failed system group (arn)" in message and "unexpected resource" in message
    assert "private" not in message and NAME not in message


def callback(api, monkeypatch, result, build_status="SUCCEEDED"):
    value = api.repo.get.return_value
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = value
    cb = MagicMock()
    build_id = value["provider_execution_id"]
    cb.batch_get_builds.return_value = {
        "builds": [
            {
                "id": build_id,
                "buildStatus": "SUCCEEDED",
                "projectName": "project",
                "environment": {"image": os.environ["TERRAFORM_RUNNER_IMAGE"]},
            }
        ]
    }
    monkeypatch.setattr(certification.boto3, "client", lambda service: cb)
    monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))
    s3 = MagicMock()
    s3.get_object.side_effect = [artifact(result), s3.get_object.return_value]
    s3.get_object.return_value["Body"].iter_chunks.return_value = [b"saved plan"]
    monkeypatch.setattr(status_handler, "s3", s3)
    monkeypatch.setattr(status_handler, "Repository", MagicMock())
    status_handler.Repository.return_value.request_connector_install.return_value = {
        "connectorId": "connector",
        "executionId": "job",
    }
    monkeypatch.setattr(status_handler, "ConnectorInstaller", MagicMock())
    status_handler.lambda_handler({"detail": {"build-id": build_id, "build-status": build_status}}, None)
    args = db.execute.call_args_list[1].args[1]
    value.update(
        status=args[0],
        version=args[1],
        plan_sha256=args[2],
        workflow=json.loads(args[4]),
        configuration=json.loads(args[5]),
    )
    return value


def certified_plan(job, monkeypatch):
    scan, proof = assess(job)
    assert proof["checks"]["failedSystemGroupOnly"] and scan["status"] == "PASSED"
    result = {
        "success": True,
        "mode": "plan",
        "planSha256": SHA,
        "certification": proof,
        "securityScan": scan,
        "validation": {"valid": True, "errorCount": 0},
    }
    return callback(job["api"], monkeypatch, result)


@pytest.mark.parametrize(
    "tamper", [None, "buildId", "planSha256", "recoveryEvidence", "recoveryIntent", "outputs"]
)
@pytest.mark.parametrize("with_prefix_refresh", [False, True])
def test_keystone_offline_replay(job, monkeypatch, installer_sessions, tamper, with_prefix_refresh):
    if with_prefix_refresh:
        explicit_name_refresh(job, None, "")
    api = job["api"]
    assert job["req"]["environmentApprovedVersion"] == 4
    assert job["req"]["configuration"] == job["old"]["configuration"]
    assert node_recovery.recovery_type(job["req"]) == TYPE
    assert node_recovery.addresses(NAME) == set(BASE)
    value = certified_plan(job, monkeypatch)
    assert value["status"] == "PLAN_READY" and certification.certified(value)
    for extra in (
        {},
        {"recoveryPlanSha256": "a" * 64},
        {"recoveryInstanceType": TYPE, "recoveryPlanSha256": SHA},
    ):
        with pytest.raises(ApiError):
            api.change(CID, "apply", {"version": 3, **extra})
    api.provisioner.codebuild.start_build.return_value = {"build": {"id": "project:apply"}}
    api.change(CID, "apply", {"version": 3, "recoveryPlanSha256": SHA})
    request = payload(api)
    assert (
        request["approvedPlanSha256"] == SHA
        and request["nodeGroupRecovery"] == job["req"]["nodeGroupRecovery"]
    )
    assert request["configuration"] == job["old"]["configuration"]
    job["runner"]["require_approved_plan"](job["plan"], request, VALID, SHA, job["clients"])
    facts = request["approvedPlanFacts"]
    outputs = {"cluster_name": {"value": CLUSTER}, "node_groups": {"value": {NAME: ARN + "-new"}}}
    inst = job["states"]["resources"][-1]["instances"][0]
    inst.pop("status")
    inst["attributes"].update(arn=ARN + "-new", instance_types=[TYPE], status="ACTIVE")
    node_recovery.verify_completion(job["plan"], request, outputs, job["s3"], "state-bucket")
    result = dict(
        mode="apply",
        success=True,
        planSha256=SHA,
        buildId="project:apply",
        outputs=outputs,
        recoveryEvidence=facts["recoveryEvidence"],
        recoveryIntent=facts["recoveryIntent"],
    )
    if tamper:
        result.pop(tamper)
    value = callback(api, monkeypatch, result)
    expected = deepcopy(job["old"]["configuration"])
    if tamper:
        assert value["status"] == "FAILED"
        status_handler.Repository.assert_not_called()
    else:
        expected["nodeGroups"][0]["instanceTypes"] = [TYPE]
        assert value["status"] == "BOOTSTRAPPING"
        assert value["workflow"]["lastNodeGroupRecovery"]["planSha256"] == SHA
        assert "nodeGroupRecovery" not in value["workflow"]
    assert value["configuration"] == expected


@pytest.mark.parametrize("address", list(BASE))
@pytest.mark.parametrize("action", [["update"], ["delete", "create"], ["delete"], ["create"]])
def test_never_change_any_of_the_eight(job, address, action):
    change = next(c for c in job["plan"]["resource_changes"] if c["address"] == address)
    change["change"]["actions"] = action
    with pytest.raises(ValueError, match="eight base resources"):
        assess(job)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "duplicate",
        "move",
        "import",
        "drift",
        "extra",
        "wrong-id",
        "untainted",
        "deposed",
        "non-taint",
        "partial",
        "deferred",
        "wrong-direction",
        "type",
        "role",
        "lt",
        "label",
        "taint",
        "min",
        "subnet",
        "unknown",
        "cause",
        "healthy",
        "asg",
        "occupied",
        "suspended",
        "created",
        "new-arn",
        "another-group",
        "wrong-project",
        "quota",
        "used",
        "reservation",
        "zone",
        "architecture",
        "size",
        "eligibility",
        "unapproved",
        "no-live-access",
    ],
)
def test_guards_fail_closed(job, fault):
    plan, req = job["plan"], job["req"]
    changes = plan["resource_changes"]
    inst = job["states"]["resources"][-1]["instances"][0]
    pool = job["group"]
    asg = job["asg"]
    after = changes[-1]["change"]["after"]
    if fault == "missing":
        changes.pop(0)
    if fault == "duplicate":
        changes.append(changes[0])
    if fault == "move":
        changes[0]["previous_address"] = "old"
    if fault == "import":
        changes[0]["change"]["importing"] = {"id": "other"}
    if fault == "drift":
        plan["resource_drift"] = [changes[0]]
    if fault == "extra":
        changes.append({**changes[0], "address": "aws_iam_role.other"})
    if fault == "wrong-id":
        changes[0]["change"]["before"]["id"] = "other"
    if fault == "untainted":
        inst.pop("status")
    if fault == "deposed":
        inst["deposed"] = "old"
    if fault == "non-taint":
        changes[-1]["action_reason"] = "replace_because_cannot_update"
    if fault == "partial":
        plan["complete"] = False
    if fault == "deferred":
        plan["deferred_changes"] = [changes[0]]
    if fault == "wrong-direction":
        changes[-1]["change"]["actions"] = ["create", "delete"]
    if fault == "type":
        after["instance_types"] = ["m7i-flex.large"]
    if fault == "role":
        after["node_role_arn"] = "other"
    if fault == "lt":
        after["launch_template"][0]["version"] = "2"
    if fault == "label":
        after["labels"].pop("navigan.io/node-purpose")
    if fault == "taint":
        after["taint"] = []
    if fault == "min":
        after["scaling_config"][0]["min_size"] = 1
    if fault == "subnet":
        after["subnet_ids"] = []
    if fault == "unknown":
        changes[-1]["change"]["after_unknown"]["labels"] = {"other": True}
    if fault == "cause":
        pool["health"]["issues"][0]["message"] = "Quota"
    if fault == "healthy":
        pool["status"] = "ACTIVE"
    if fault == "asg":
        asg["AutoScalingGroupName"] = "other"
    if fault == "occupied":
        asg["Instances"] = [{"LifecycleState": "Pending"}]
    if fault == "suspended":
        asg["SuspendedProcesses"] = [{"ProcessName": "Launch"}]
    if fault == "created":
        pool["createdAt"] = CREATED.replace(hour=8)
    if fault == "new-arn":
        pool["nodegroupArn"] = ARN + "new"
    if fault == "another-group":
        job["eks"].list_nodegroups.return_value["nodegroups"].append("app")
    if fault == "wrong-project":
        job["original"]["approvedPlanSha256"] = "0" * 64
    if fault == "quota":
        job["quota"]["Value"] = 3
    if fault == "used":
        job["pages"]["describe_instances"].append({"Reservations": [{"Instances": [{"InstanceType": TYPE}]}]})
    if fault == "reservation":
        job["pages"]["describe_capacity_reservations"][0]["CapacityReservations"] = [
            {"AvailableInstanceCount": 1, "InstanceType": TYPE}
        ]
    if fault == "zone":
        job["offers"].pop()
    if fault == "architecture":
        job["types"][TYPE]["ProcessorInfo"]["SupportedArchitectures"] = ["arm64"]
    if fault == "size":
        job["types"][TYPE]["MemoryInfo"]["SizeInMiB"] = 2048
    if fault == "eligibility":
        job["types"][TYPE]["FreeTierEligible"] = False
    if fault == "unapproved":
        req["environment"]["configuration"]["extensions"]["provisioningContract"]["instanceTypes"] = [OLD]
    if fault == "no-live-access":
        job["eks"].describe_nodegroup.side_effect = PermissionError()
    with pytest.raises((ValueError, PermissionError)):
        assess(job)


@pytest.mark.parametrize("fault", ["serial", "occupied", "asg-arn", "zone", "quota", "old-facts"])
def test_apply_rechecks_after_certification(job, fault):
    _, proof = assess(job)
    req = job["req"]
    req.update(mode="apply", approvedPlanFacts=proof["facts"], approvedPolicyVersion=plan_policy.VERSION)
    if fault == "serial":
        job["states"]["serial"] += 1
    if fault == "occupied":
        job["asg"]["Instances"] = [{"LifecycleState": "InService"}]
    if fault == "asg-arn":
        job["asg"]["AutoScalingGroupARN"] += "new"
    if fault == "zone":
        job["offers"].pop()
    if fault == "quota":
        job["quota"]["Value"] = 0
    if fault == "old-facts":
        req["approvedPlanFacts"].pop("recoveryEvidence")
    with pytest.raises(ValueError):
        job["runner"]["require_approved_plan"](job["plan"], req, VALID, SHA, job["clients"])


def test_no_exception_for_ordinary_plan(job):
    del job["req"]["nodeGroupRecovery"]
    scan, proof = assess(job)
    assert proof["status"] == "FAILED"
    assert {r["rule"] for r in scan["findings"]} == {
        "PROTECTED_SYSTEM_NODE_GROUP",
        "NO_DESTRUCTIVE_CHANGES",
        "SYSTEM_NODE_GROUP_MIGRATION_SCOPE",
    }


@pytest.mark.parametrize("phase", ["plan", "apply"])
@pytest.mark.parametrize("key", [*TAGS, "Owner"])
@pytest.mark.parametrize("replacement", [None, "changed"])
def test_live_group_tag_drift_blocks_replacement(job, phase, key, replacement):
    req = job["req"]
    req["environment"]["configuration"]["tags"]["Owner"] = "environment"
    req["configuration"]["tags"]["Owner"] = "cluster"
    for side in ("before", "after"):
        job["plan"]["resource_changes"][-1]["change"][side]["tags"]["Owner"] = "cluster"
    live = job["group"]["tags"]
    live.update(Owner="cluster", Extra="unrelated")
    if phase == "apply":
        _, proof = assess(job)
        assert proof["status"] == "PASSED"
        req.update(mode="apply", approvedPlanFacts=proof["facts"], approvedPolicyVersion=plan_policy.VERSION)
    if replacement is None:
        live.pop(key)
    else:
        live[key] = replacement
    with pytest.raises(ValueError, match="tags"):
        if phase == "plan":
            assess(job)
        else:
            job["runner"]["require_approved_plan"](job["plan"], req, VALID, SHA, job["clients"])


def three_worker_group(job):
    # Keep all simulated sources consistent so only IP availability can block.
    job["req"]["configuration"]["nodeGroups"][0].update(desiredSize=3, maxSize=3)
    job["group"]["scalingConfig"].update(desiredSize=3, maxSize=3)
    job["asg"].update(DesiredCapacity=3, MaxSize=3)
    job["quota"]["Value"] = 6
    job["states"]["resources"][-1]["instances"][0]["attributes"]["scaling_config"][0].update(
        desired_size=3, max_size=3
    )
    for side in ("before", "after"):
        job["plan"]["resource_changes"][-1]["change"][side]["scaling_config"][0].update(
            desired_size=3, max_size=3
        )
    return job["ec2"].describe_subnets.return_value["Subnets"]


@pytest.mark.parametrize("counts", [(1, 1), (0, 3), (3, 0), (True, 2), (None, 3)])
def test_insufficient_or_unverified_distinct_subnet_capacity(job, counts):
    first, second = three_worker_group(job)
    first["AvailableIpAddressCount"], second["AvailableIpAddressCount"] = counts
    with pytest.raises(ValueError, match="subnet"):
        assess(job)


def test_duplicate_subnet_cannot_supply_extra_capacity(job):
    subnets = three_worker_group(job)
    for subnet in subnets:
        subnet["AvailableIpAddressCount"] = 1
    subnets.append(dict(subnets[0]))
    with pytest.raises(ValueError, match="subnet"):
        assess(job)


def test_exact_subnet_capacity_and_recheck_before_apply(job):
    first, second = three_worker_group(job)
    first["AvailableIpAddressCount"], second["AvailableIpAddressCount"] = 1, 2
    _, proof = assess(job)
    assert proof["status"] == "PASSED"
    req = job["req"]
    req.update(mode="apply", approvedPlanFacts=proof["facts"], approvedPolicyVersion=plan_policy.VERSION)
    job["runner"]["require_approved_plan"](job["plan"], req, VALID, SHA, job["clients"])
    second["AvailableIpAddressCount"] = 1
    with pytest.raises(ValueError, match="subnet"):
        job["runner"]["require_approved_plan"](job["plan"], req, VALID, SHA, job["clients"])


@pytest.mark.parametrize("fault", ["no-intent", "new-type", "missing-evidence", "wrong-type", "wrong-build"])
def test_no_stale_or_stripped_evidence(job, monkeypatch, fault):
    value = certified_plan(job, monkeypatch)
    wf = value["workflow"]
    if fault == "no-intent":
        wf.pop("nodeGroupRecovery")
    if fault == "new-type":
        wf["nodeGroupRecovery"]["toType"] = "m7i-flex.large"
    if fault == "missing-evidence":
        wf["certification"]["facts"].pop("recoveryEvidence")
    if fault == "wrong-type":
        wf["certification"]["recoveryType"] = OLD
    if fault == "wrong-build":
        value["provider_execution_id"] = "project:other"
    assert not certification.certified(value)


@pytest.mark.parametrize(
    "fault",
    [
        "catalog",
        "same",
        "author",
        "history",
        "adopted",
        "applications",
        "approval",
        "outputs",
        "build",
        "stale",
        "storage",
        "comments",
        "status",
        "legacy",
        "blueprint",
        "action",
    ],
)
def test_denied_api_never_starts_build(api, fault):
    value = api.repo.get.return_value
    body = dict(BODY)
    config = value["configuration"]
    if fault == "catalog":
        body["recoveryInstanceType"] = "c6i.large"
    if fault == "same":
        body["recoveryInstanceType"] = OLD
    if fault == "author":
        value["created_by"] = "architect"
    if fault == "history":
        api.repo.failed_initial_apply.return_value = None
    if fault == "adopted":
        config["nodeGroups"][0]["managementMode"] = "ADOPTED"
    if fault == "applications":
        config["nodeGroups"].append({"purpose": "APPLICATION"})
    if fault == "approval":
        value["workflow"].pop("approved")
    if fault == "outputs":
        value["outputs"] = {"cluster_name": {}}
    if fault == "build":
        value["provider_execution_id"] = "other"
    if fault == "stale":
        body["version"] = 4
    if fault == "storage":
        body["storageAction"] = "enable"
    if fault == "comments":
        body["comments"] = " "
    if fault == "status":
        value["status"] = "ACTIVE"
    if fault == "legacy":
        value["terraform_module_version"] = "1.0.0"
    if fault == "blueprint":
        config["blueprintName"] = "custom"
    with pytest.raises(ApiError):
        api.change(CID, "delete" if fault == "action" else "plan", body)
    api.provisioner.codebuild.start_build.assert_not_called()


def test_no_client_supplied_evidence():
    assert Action.model_validate(BODY).recoveryInstanceType == TYPE
    with pytest.raises(ValidationError):
        Action.model_validate({**BODY, "nodeGroupRecovery": {"verified": True}})


def retry_detail(api, monkeypatch, *, can_plan=True):
    from navigan.modules.cluster_management import handler

    access = MagicMock()
    access.has.side_effect = lambda privilege: privilege != "cluster.plan" or can_plan
    monkeypatch.setattr(handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(handler, "AccessEvaluator", lambda repo: MagicMock(evaluate=lambda _: access))
    monkeypatch.setattr(handler, "Repository", lambda *_: api.repo)
    monkeypatch.setattr(handler, "refresh_installer_status", lambda repo, row, correlation: row)
    event = {"rawPath": f"{handler.BASE}/{CID}", "requestContext": {"http": {"method": "GET"}}}
    response = handler.execute(event, api.principal, "correlation")
    assert response["statusCode"] == 200
    return json.loads(response["body"])["workflow"]


def test_failed_ordinary_retries_keep_original_apply_available(api, monkeypatch):
    original = deepcopy(api.repo.failed_initial_apply.return_value)
    value = api.repo.get.return_value
    for retry in (1, 2):
        api.provisioner.codebuild.start_build.return_value = {"build": {"id": f"project:retry-{retry}"}}
        api.change(CID, "plan", {"version": value["version"]})
        assert "nodeGroupRecovery" not in payload(api)
        callback(api, monkeypatch, {}, build_status="FAILED")
        assert value["status"] == "FAILED" and value["plan_sha256"] is None
        assert value["workflow"]["lastExecution"]["mode"] == "plan"
        assert retry_detail(api, monkeypatch)["hasFailedInitialApply"] is True
        assert "hasFailedInitialApply" not in value["workflow"]
    api.change(CID, "plan", {**BODY, "version": value["version"]})
    req = payload(api)
    intent = req["nodeGroupRecovery"]
    assert {key: intent[key] for key in original} == original
    assert intent["toType"] == TYPE and req["configuration"]["nodeGroups"][0]["instanceTypes"] == [OLD]
    assert req["approvedPlanSha256"] is None and req["approvedPlanArtifactKey"] is None


def test_stale_retry_hint_cannot_authorize_recovery(api, monkeypatch):
    api.change(CID, "plan", {"version": 1})
    value = callback(api, monkeypatch, {}, build_status="FAILED")
    assert not retry_detail(api, monkeypatch, can_plan=False).get("hasFailedInitialApply")
    api.repo.failed_initial_apply.assert_not_called()
    assert retry_detail(api, monkeypatch)["hasFailedInitialApply"] is True
    api.repo.failed_initial_apply.return_value = None
    assert not retry_detail(api, monkeypatch).get("hasFailedInitialApply")
    api.provisioner.codebuild.start_build.reset_mock()
    with pytest.raises(ApiError) as err:
        api.change(CID, "plan", {**BODY, "version": value["version"]})
    assert err.value.code == "RECOVERY_UNAVAILABLE"
    api.provisioner.codebuild.start_build.assert_not_called()


def test_uncertified_retry_can_recover_without_reusing_ordinary_plan(api, monkeypatch):
    api.change(CID, "plan", {"version": 1})
    value = callback(api, monkeypatch, {"success": True, "mode": "plan", "planSha256": SHA})
    assert value["status"] == "PLAN_READY" and not certification.certified(value)
    assert retry_detail(api, monkeypatch)["hasFailedInitialApply"] is True
    api.change(CID, "plan", {**BODY, "version": value["version"]})
    assert payload(api)["nodeGroupRecovery"]["failedPlanSha256"] == "e" * 64
    assert payload(api)["approvedPlanSha256"] is None


@pytest.mark.parametrize("key", ["failedBuildId", "failedPrefix", "failedPlanSha256", "failedAt", "startedAt"])
def test_recovery_rechecks_history_on_apply(job, monkeypatch, key):
    api = job["api"]
    value = certified_plan(job, monkeypatch)
    api.repo.failed_initial_apply.return_value[key] = "superseded"
    api.provisioner.codebuild.start_build.reset_mock()
    with pytest.raises(ApiError) as err:
        api.change(CID, "apply", {"version": value["version"], "recoveryPlanSha256": SHA})
    assert err.value.code == "RECOVERY_UNAVAILABLE"
    api.provisioner.codebuild.start_build.assert_not_called()


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="Requires migrated disposable PostgreSQL")
@pytest.mark.parametrize("subsequent", ["APPLYING", "ACTIVE", "DELETING"])
def test_recovery_history_under_restricted_api_role(api, monkeypatch, subsequent):
    from pathlib import Path
    import psycopg
    from psycopg.rows import dict_row
    from navigan.modules.cluster_management.repository import Repository

    with (
        psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db,
        db.transaction(force_rollback=True),
    ):
        db.execute(Path("database/bootstrap/roles.sql").read_text())
        db.execute("""
            INSERT INTO customer_management.customers
              (customer_id,onboarding_request_id,name,status,created_by)
              VALUES ('CUS-test','req-r','Recovery fixture','ACTIVE','engineer');
            INSERT INTO customer_management.customer_cloud_providers(customer_id,provider_code,created_by)
              VALUES ('CUS-test','AWS','engineer');
            INSERT INTO environment_management.environments
              (environment_id,customer_id,provider_code,kubernetes_distribution,environment_name,
               environment_type,status,configuration_schema_version,approved_version,created_by)
              VALUES ('ENV-test','CUS-test','AWS','EKS','Demo','DEV','ACTIVE','1',5,'engineer');
            INSERT INTO environment_management.environment_versions(environment_id,version,snapshot,created_by)
              VALUES ('ENV-test',5,'{}','engineer');
        """)
        db.execute(
            """INSERT INTO environment_management.environment_versions(environment_id,version,snapshot,created_by)
                   VALUES ('ENV-test',4,%s::jsonb,'engineer')""",
            [json.dumps(api.repo.pinned_environment_snapshot.return_value[1])],
        )
        db.execute("SET LOCAL ROLE navigan_api")
        repo = Repository(db, api.principal)
        value = api.repo.get.return_value
        draft = {**value, "status": "DRAFT", "version": 1}
        applying = {
            **value,
            "status": "APPLYING",
            "version": 2,
            "workflow": {
                "approved": value["workflow"]["approved"],
                "currentExecution": {
                    "mode": "apply",
                    "startedAt": "2026-12-25T04:10:00+00:00",
                    "buildId": "project:failed",
                }
            },
        }
        repo.save(applying, create=True)
        repo.record(None, draft, "ClusterCreated", {}, "test")
        repo.record(draft, applying, "ClusterApply", {}, "test")
        monkeypatch.setattr(status_handler, "transaction", lambda: nullcontext(db))

        def fail_build(build_id):
            event = {"detail": {"build-id": build_id, "build-status": "FAILED"}}
            assert status_handler.lambda_handler(event, None)["status"] == "FAILED"

        fail_build("project:failed")
        original = repo.failed_initial_apply(CID)
        assert original == {
            **api.repo.failed_initial_apply.return_value,
            "failedAt": repo.get(CID)["workflow"]["lastExecution"]["completedAt"],
        }
        service = Service(repo, "test", api.provisioner)
        service.change(CID, "plan", {"version": 3})
        fail_build("project:build")
        assert repo.failed_initial_apply(CID) == original
        api.provisioner.codebuild.start_build.return_value = {"build": {"id": "project:recovery"}}
        response = service.change(CID, "plan", {**BODY, "version": 5})
        assert response["status"] == "PLAN_RUNNING"
        assert repo.get(CID)["configuration"] == value["configuration"]
        assert payload(api)["environmentApprovedVersion"] == 4
        assert repo.failed_initial_apply(CID) == original
        assert all(payload(api)["nodeGroupRecovery"][key] == val for key, val in original.items())
        fail_build("project:recovery")
        repo.record(repo.get(CID), {**applying, "version": 8, "status": subsequent}, "test", {}, "test")
        assert not repo.failed_initial_apply(CID)


@pytest.mark.parametrize(
    "action, extra", [("plan", BODY), ("apply", {"version": 3, "recoveryPlanSha256": SHA})]
)
def test_customer_check_before_cached_response(api, monkeypatch, action, extra):
    from navigan.modules.cluster_management import handler

    event = {
        "rawPath": f"{handler.BASE}/{CID}/{action}",
        "requestContext": {"http": {"method": "POST"}},
        "headers": {"Content-Type": "application/json", "Idempotency-Key": "recover-1"},
        "body": json.dumps(extra),
    }
    access, cache = MagicMock(), MagicMock()
    access.require_customer.side_effect = ApiError(403, "OUT_OF_SCOPE", "Not authorized")
    monkeypatch.setattr(handler, "transaction", lambda: nullcontext(MagicMock()))
    monkeypatch.setattr(handler, "AccessEvaluator", lambda repo: MagicMock(evaluate=lambda _: access))
    monkeypatch.setattr(handler, "Repository", lambda *_: api.repo)
    monkeypatch.setattr(handler, "CustomerRepository", lambda *_: cache)
    with pytest.raises(ApiError, match="Not authorized"):
        handler.execute(event, api.principal, "correlation")
    access.require.assert_called_once_with("cluster." + action)
    access.require_customer.assert_called_once_with("CUS-test")
    cache.idempotency_get.assert_not_called()


@pytest.mark.parametrize("change", ["labels", "taints", "private", "plan-arn", "other-setting"])
def test_recovery_refuses_drifted_protected_properties(job, change):
    diff = job["plan"]["resource_changes"][-1]["change"]
    if change == "labels":
        job["group"]["labels"] = {}
    if change == "taints":
        job["group"]["taints"] = []
    if change == "private":
        job["eks"].describe_cluster.return_value["cluster"]["resourcesVpcConfig"]["endpointPrivateAccess"] = (
            False
        )
    if change == "plan-arn":
        diff["before"]["arn"] = ARN + "-other"
    if change == "other-setting":
        diff["after"]["ami_type"] = "CUSTOM"
    with pytest.raises(ValueError):
        assess(job)


def test_failed_verification_preserves_original_for_explicit_replan(job, monkeypatch):
    api = job["api"]
    scan, cert = assess(job)
    cert["facts"].pop("recoveryEvidence")
    result = {
        "success": True,
        "mode": "plan",
        "planSha256": SHA,
        "certification": cert,
        "securityScan": scan,
        "validation": {"valid": True, "errorCount": 0},
    }
    value = callback(api, monkeypatch, result)
    assert value["status"] == "FAILED" and not certification.certified(value)
    with pytest.raises(ApiError):
        api.change(CID, "plan", {"version": 3})
    api.change(CID, "plan", {**BODY, "version": 3})
    assert payload(api)["nodeGroupRecovery"]["failedBuildId"] == "project:failed"
    assert value["configuration"] == job["old"]["configuration"]


@pytest.mark.parametrize("key", ["customer_id", "status", "customer_status"])
def test_environment_and_customer_must_match(api, key):
    api.repo.pinned_environment_snapshot.return_value[0][key] = "INACTIVE"
    with pytest.raises(ApiError, match="active customer"):
        api.change(CID, "plan", BODY)
    api.provisioner.s3.put_object.assert_not_called()


def explicit_name_refresh(job, old, new):
    """Reproduce the provider refresh observed in the isolated Keystone replay."""
    entry = failed_create_refresh(job)
    change = entry["change"]
    saved = job["states"]["resources"][-1]["instances"][0]["attributes"]
    before = change["before"]
    after = change["after"]
    for record in (saved, before):
        record.update(node_group_name_prefix=old, resources=None, disk_size=None)
    after["node_group_name_prefix"] = new
    after["update_config"] = deepcopy(before["update_config"])
    replace = job["plan"]["resource_changes"][-1]["change"]
    replace["before"] = deepcopy(after)
    replace["after_unknown"]["node_group_name_prefix"] = True
    return entry


@pytest.mark.parametrize("old,new", [(None, ""), ("", None)])
def test_explicit_name_empty_prefix_refresh(job, old, new):
    entry = explicit_name_refresh(job, old, new)
    observed = node_recovery.drift_summary([entry], NAME)
    assert "node_group_name_prefix" in observed and "other" not in observed
    assert assess(job)[1]["status"] == "PASSED"


@pytest.mark.parametrize("source", ["saved", "before", "refreshed", "replacement", "live", "extra"])
def test_prefix_refresh_rejects_nonempty_or_unrelated_changes(job, source):
    change = explicit_name_refresh(job, None, "")["change"]
    saved = job["states"]["resources"][-1]["instances"][0]["attributes"]
    old, new = change["before"], change["after"]
    replacement = job["plan"]["resource_changes"][-1]["change"]
    if source == "live":
        job["group"]["nodegroupName"] = "different"
    elif source == "extra":
        new["private-field"] = "private-value"
    else:
        attrs = dict(saved=saved, before=old, refreshed=new, replacement=replacement["after"])
        attrs[source]["node_group_name_prefix"] = "private-prefix"
    replacement["before"] = deepcopy(new)
    with pytest.raises(ValueError) as failure:
        assess(job)
    assert "private" not in str(failure.value)


@pytest.mark.parametrize("field", ["region", "warm_pool_config", "remote_access", "force_update_version"])
def test_unexpected_provider_fields_are_named_and_blocked(job, field):
    change = failed_create_refresh(job)["change"]
    change["after"][field] = "private-value"
    replacement = job["plan"]["resource_changes"][-1]["change"]
    replacement["before"] = deepcopy(change["after"])
    with pytest.raises(ValueError):
        assess(job)
    msg = node_recovery.drift_summary(job["plan"]["resource_drift"], NAME)
    assert field in msg and "private" not in msg
