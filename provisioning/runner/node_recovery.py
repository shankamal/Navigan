"""Narrow exception for a failed first system pool. No mutation APIs here."""

from contextlib import closing
from datetime import datetime
import hashlib
import json
import math
import re


def require(ok, message):
    if not ok:
        raise ValueError("System node group recovery blocked. " + message)


def addresses(group):
    return {
        "aws_eks_cluster.this",
        "aws_launch_template.node[" + json.dumps(group) + "]",
        "aws_security_group.managed_nodes",
        "aws_vpc_security_group_egress_rule.managed_nodes_ipv4",
        "aws_vpc_security_group_ingress_rule.managed_nodes_self",
        "aws_vpc_security_group_ingress_rule.managed_nodes_from_control_plane_https",
        "aws_vpc_security_group_ingress_rule.managed_nodes_from_control_plane_kubelet",
        "aws_vpc_security_group_ingress_rule.control_plane_from_managed_nodes_https",
    }


def target_address(group):
    return "aws_eks_node_group.this[" + json.dumps(group) + "]"


def read_object(s3, bucket, key, *, is_input=False):
    obj = s3.get_object(Bucket=bucket, Key=key)
    with closing(obj["Body"]) as stream:
        require(
            obj["ServerSideEncryption"] == "aws:kms" and 0 < obj["ContentLength"] <= 8 * 1024 * 1024,
            "Unexpected artifact metadata.",
        )
        raw = stream.read()
    digest = hashlib.sha256(raw).hexdigest()
    require(
        len(raw) == obj["ContentLength"] and (not is_input or obj["Metadata"]["sha256"] == digest),
        "Incomplete or changed execution evidence.",
    )
    return json.loads(raw), digest


def failed_input(request, s3, bucket):
    intent = request["nodeGroupRecovery"]
    customer, env, cluster = request["customerId"], request["environmentId"], request["clusterName"]
    state = request["state"]
    require(
        state["bucket"] == bucket
        and state["key"] == f"customers/{customer}/environments/{env}/clusters/{cluster}/terraform.tfstate",
        "Unexpected state binding.",
    )
    base = f"executions/{customer}/{request['clusterId']}/"
    prefix = intent["failedPrefix"]
    require(
        prefix.startswith(base) and re.fullmatch(r"[a-f0-9-]{36}", prefix[len(base) :]),
        "Unexpected failed execution binding.",
    )
    original, _ = read_object(s3, bucket, prefix + "/input.json", is_input=True)
    require(
        original["artifactPrefix"] == prefix
        and original["mode"] == "apply"
        and original["approvedPlanSha256"] == intent["failedPlanSha256"]
        and not original.get("nodeGroupRecovery")
        and not original.get("applicationGroup")
        and all(
            request[key] == original[key]
            for key in (
                "clusterName",
                "customerId",
                "clusterId",
                "environmentId",
                "environmentApprovedVersion",
                "platform",
                "terraformModuleVersion",
                "configuration",
                "provisioningRoleArn",
                "externalIdSecretArn",
                "state",
            )
        )
        and original["environment"]["configuration"] == request["environment"]["configuration"],
        "The pinned configuration differs from the failed apply.",
    )


def recovery_type(request):
    intent = request["nodeGroupRecovery"]
    config = request["configuration"]
    baseline = request["environment"]["configuration"]
    catalog = baseline["extensions"]["provisioningContract"]["instanceTypes"]
    approved = {t if isinstance(t, str) else t["instanceType"] for t in catalog}
    (group,) = config["nodeGroups"]
    target = intent["toType"]
    require(
        request["mode"] in ("plan", "apply")
        and request["terraformModuleVersion"] == "1.1.0"
        and not request.get("applicationGroup")
        and not request.get("initialModuleUpgrade")
        and config["endpointAccess"] == "PRIVATE"
        and config["blueprintName"] == "environment-default"
        and not baseline.get("clusters")
        and not config.get("systemNodeGroupMigration")
        and not config.get("ebsCsi")
        and group["name"] == intent["group"]
        and group["purpose"] == "SYSTEM"
        and group.get("managementMode", "MANAGED") == "MANAGED"
        and group["capacityType"] == "ON_DEMAND"
        and group["instanceTypes"] == [intent["fromType"]]
        and 2 <= group["minSize"] <= group["desiredSize"] <= group["maxSize"]
        and target in approved
        and target != intent["fromType"],
        "Use a different approved type for the original managed system group.",
    )
    return target


def read_state(request, s3, bucket, *, completed=False):
    state, digest = read_object(s3, bucket, request["state"]["key"])
    name = request["nodeGroupRecovery"]["group"]
    target = target_address(name)
    require(state["version"] == 4 and state["serial"] > 0 and state["lineage"], "Unknown state format.")
    resources = {}
    for resource in state["resources"]:
        if resource["mode"] == "data":
            continue
        require(resource["mode"] == "managed" and not resource.get("module"), "Unexpected state resource.")
        for inst in resource["instances"]:
            addr = resource["type"] + "." + resource["name"]
            if "index_key" in inst:
                addr += "[" + json.dumps(inst["index_key"]) + "]"
            require(
                addr not in resources
                and not inst.get("deposed")
                and inst.get("status", "ready")
                == ("tainted" if addr == target and not completed else "ready")
                and inst["attributes"]["id"],
                "Unexpected taint, duplicate or deposed resource.",
            )
            resources[addr] = inst["attributes"]
    require(
        resources.keys() == addresses(name) | {target}
        and resources[target]["id"] == request["clusterName"] + ":" + name,
        "Expected eight base resources and the original tainted group.",
    )
    return resources, digest


def unknown(value):
    if isinstance(value, dict):
        return any(unknown(v) for v in value.values())
    if isinstance(value, list):
        return any(unknown(v) for v in value)
    return value is not False


def drift_summary(entries, name):
    """Only log known resource labels and field names, never raw plan content."""
    if not isinstance(entries, list):
        return "invalid drift list"
    known = {addr: addr.partition("[")[0] for addr in addresses(name)}
    known[target_address(name)] = "failed system group"
    fields = {
        "arn",
        "id",
        "status",
        "version",
        "platform_version",
        "release_version",
        "ami_type",
        "ingress",
        "egress",
        "tags",
        "tags_all",
        "resources",
        "launch_template",
        "scaling_config",
        "labels",
        "taint",
        "vpc_config",
        "instance_types",
        "update_config",
        "node_role_arn",
        "subnet_ids",
        "node_repair_config",
        "disk_size",
        "region",
        "capacity_type",
        "cluster_name",
        "node_group_name",
        "node_group_name_prefix",
        "force_update_version",
        "remote_access",
        "warm_pool_config",
        "timeouts",
    }
    parts = []
    for entry in entries[: len(known)]:
        if not isinstance(entry, dict) or not isinstance(entry.get("address"), str):
            parts.append("invalid entry")
            continue
        label = known.get(entry["address"], "unexpected resource")
        change = entry.get("change")
        if isinstance(change, dict):
            before, after = change.get("before"), change.get("after")
            if isinstance(before, dict) and isinstance(after, dict):
                diff = (before.keys() ^ after.keys()) | {
                    key for key in before.keys() & after.keys() if before[key] != after[key]
                }
                if diff:
                    labels = sorted(diff & fields)
                    if diff - fields:
                        labels.append("other")
                    label += " (" + ", ".join(labels) + ")"
        parts.append(label)
    return f"resource_drift ({len(entries)}) on " + ", ".join(parts)


def group_refresh(entries, name):
    """Recognize only a read of this one group. Its values still require live verification."""
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        return False
    item = entries[0]
    change = item.get("change")
    return (
        item.get("address") == target_address(name)
        and item.get("mode") == "managed"
        and item.get("type") == "aws_eks_node_group"
        and item.get("index") == name
        and not item.get("module_address")
        and not item.get("previous_address")
        and not item.get("deposed")
        and isinstance(change, dict)
        and change.get("actions") == ["update"]
        and not change.get("importing")
        and not change.get("generated_config")
        and not unknown(change.get("after_unknown", False))
        and isinstance(change.get("before"), dict)
        and isinstance(change.get("after"), dict)
    )


def check_refresh(change, saved, refreshed, pool, template):
    """A failed create can leave computed fields empty. Never reconcile configuration here."""
    old = change["before"]
    require(
        old.get("id") == saved["id"]
        and change["after"] == refreshed
        and old.get("arn") in (None, "")
        and old.get("status") in (None, "")
        and saved.get("arn") in (None, "")
        and saved.get("status") in (None, ""),
        "Expected an incomplete create record for this exact failed group.",
    )
    # Bind the refresh to the original state, not just its cluster:group ID.
    # Terraform can reorder subnet IDs when decoding a set.
    protected = (
        "cluster_name",
        "node_group_name",
        "instance_types",
        "node_role_arn",
        "capacity_type",
        "launch_template",
        "scaling_config",
        "taint",
        "labels",
        "tags",
        "update_config",
    )
    require(
        all(saved[k] == old[k] for k in protected)
        and sorted(saved["subnet_ids"]) == sorted(old["subnet_ids"]),
        "The failed group configuration differs from saved state.",
    )
    # Only fill blanks, and only from the same EKS read used to verify the failed
    # launch and its empty Auto Scaling group. No guessed defaults for identity.
    expected = dict(old)
    for field, key in (
        ("arn", "nodegroupArn"),
        ("status", "status"),
        ("ami_type", "amiType"),
        ("version", "version"),
        ("release_version", "releaseVersion"),
    ):
        value = pool.get(key)
        require(
            isinstance(value, str)
            and value
            and old.get(field) in (None, "", value)
            and saved.get(field) in (None, "", value),
            "Cannot verify refreshed group field " + field + ".",
        )
        expected[field] = value

    (link,) = pool["resources"]["autoScalingGroups"]
    groups = [{"name": link["name"]}]
    require(
        old.get("resources") in (None, [])
        and saved.get("resources") in (None, [])
        and not pool["resources"].get("remoteAccessSecurityGroup")
        and refreshed.get("resources")
        in (
            [{"autoscaling_groups": groups}],
            [{"autoscaling_groups": groups, "remote_access_security_group_id": ""}],
            [{"autoscaling_groups": groups, "remote_access_security_group_id": None}],
        ),
        "Unexpected Auto Scaling or remote access linkage.",
    )
    expected["resources"] = refreshed["resources"]
    (lt,) = old["launch_template"]
    name = pool["launchTemplate"].get("name")
    require(
        name and name == template.get("name") and lt.get("name") in (None, "", name),
        "The launch template name cannot be reconciled with its saved identity.",
    )
    expected["launch_template"] = [{**lt, "name": name}]

    # A launch template supplies the disk, and update_config uses percentage only.
    # The provider may return zero instead of null for these unused integer fields.
    (update,) = old["update_config"]
    require(
        old.get("disk_size") == saved.get("disk_size")
        and old.get("disk_size") in (None, 0)
        and pool.get("diskSize") in (None, 0)
        and update.get("max_unavailable") in (None, 0)
        and pool.get("updateConfig", {}).get("maxUnavailable") in (None, 0),
        "Unexpected disk or update overrides on the failed group.",
    )
    if old.get("disk_size") is None and refreshed.get("disk_size") == 0:
        expected["disk_size"] = 0
    if update.get("max_unavailable") is None and refreshed["update_config"][0].get("max_unavailable") == 0:
        expected["update_config"] = [{**update, "max_unavailable": 0}]
    # The module sets node_group_name explicitly. An unused computed prefix
    # may be encoded as null or an empty string when the failed create is read.
    prefix = "node_group_name_prefix"
    require(
        saved["node_group_name"] == old["node_group_name"] == pool["nodegroupName"]
        and all(record.get(prefix) in (None, "") for record in (saved, old, refreshed)),
        "The explicit group name or its prefix changed.",
    )
    if prefix in old and prefix in refreshed:
        expected[prefix] = refreshed[prefix]
    require(expected == refreshed, "The failed group refresh includes unrelated drift.")


def check_diff(plan, request, resources):
    intent = request["nodeGroupRecovery"]
    name = intent["group"]
    target = target_address(name)
    blockers = []
    if plan.get("complete") is not True:
        blockers.append("plan is incomplete")
    for key in ("errored", "deferred_changes", "action_invocations"):
        if plan.get(key):
            blockers.append(key)
    if plan.get("resource_drift", []) != [] and not group_refresh(plan["resource_drift"], name):
        blockers.append(drift_summary(plan["resource_drift"], name))
    require(not blockers, "Plan checks failed for " + ", ".join(blockers) + ".")
    seen = set()
    for item in plan["resource_changes"]:
        addr, change = item["address"], item["change"]
        require(
            addr in resources
            and addr not in seen
            and item["mode"] == "managed"
            and item["type"] == addr.split(".")[0]
            and not item.get("previous_address")
            and not item.get("deposed")
            and not change.get("importing")
            and not change.get("generated_config")
            and change["before"]["id"] == resources[addr]["id"],
            "Unexpected plan resource or identity.",
        )
        seen.add(addr)
        if addr != target:
            require(
                change["actions"] == ["no-op"] and change["before"] == change["after"],
                "All eight base resources must be unchanged.",
            )
            continue
        require(
            change["actions"] == ["delete", "create"]
            and item.get("action_reason") == "replace_because_tainted",
            "Only the tainted same-name node group may be replaced.",
        )
        check_group_change(request, change, resources)
    require(seen == resources.keys(), "The plan does not cover all nine managed resources.")


def approved_group_tags(request):
    return {
        **request["environment"]["configuration"]["tags"],
        **request["configuration"].get("tags", {}),
        "ManagedBy": "Navigan",
        "NaviganClusterId": request["clusterId"],
        "NaviganNodePurpose": "SYSTEM",
    }


def check_group_change(request, change, resources):
    intent = request["nodeGroupRecovery"]
    group = request["configuration"]["nodeGroups"][0]
    baseline = request["environment"]["configuration"]
    name = intent["group"]
    template = resources["aws_launch_template.node[" + json.dumps(name) + "]"]
    expected = {
        "cluster_name": request["clusterName"],
        "node_group_name": name,
        "node_role_arn": baseline["iam"]["nodeRole"]["roleArn"],
        "capacity_type": "ON_DEMAND",
        "labels": {
            "navigan.io/node-purpose": "system",
            "navigan.io/managed-by": "navigan",
            "navigan.io/platform-services": "true",
        },
        "taint": [{"key": "navigan.io/system-only", "value": "true", "effect": "NO_SCHEDULE"}],
        "scaling_config": [
            {"min_size": group["minSize"], "max_size": group["maxSize"], "desired_size": group["desiredSize"]}
        ],
        "tags": approved_group_tags(request),
    }
    for side, instance in (("before", intent["fromType"]), ("after", intent["toType"])):
        attrs = change[side]
        (lt,) = attrs["launch_template"]
        (update,) = attrs["update_config"]
        require(
            all(attrs.get(k) == v for k, v in expected.items())
            and attrs["instance_types"] == [instance]
            and sorted(attrs["subnet_ids"])
            == sorted(s["subnetId"] for s in baseline["network"]["nodeSubnets"])
            and lt["id"] == template["id"]
            and lt["version"] == str(template["latest_version"])
            and update.get("max_unavailable_percentage") == 25
            and attrs.get("region", baseline["location"]["region"]) == baseline["location"]["region"]
            and not attrs.get("node_group_name_prefix")
            and not attrs.get("remote_access"),
            "The replacement must retain group identity, networking, launch template, tags and protection.",
        )
    # Reject additional configured values. A replacement may omit provider-computed
    # attributes such as ARN or AMI in the planned after image.
    before, after = change["before"], change["after"]
    validated = {*expected, "subnet_ids", "instance_types", "launch_template", "update_config"}
    require(
        all(
            value is None or before.get(key) == value for key, value in after.items() if key not in validated
        ),
        "The replacement includes an unrelated node group change.",
    )
    flags = change.get("after_unknown") or {}
    require(
        not any(unknown(flags.get(key, False)) for key in (*expected, "subnet_ids", "instance_types"))
        and all(
            not unknown(x.get(k, False)) for x in flags.get("launch_template", []) for k in ("id", "version")
        ),
        "A protected property is unknown.",
    )


def check_capacity(request, clients):
    """Require regional standard On-Demand headroom, counting unused reservations too."""
    target = recovery_type(request)
    ec2 = clients["ec2"]
    baseline = request["environment"]["configuration"]
    old = request["nodeGroupRecovery"]["fromType"]
    types = ec2.describe_instance_types(InstanceTypes=[old, target])["InstanceTypes"]
    records = {v["InstanceType"]: v for v in types}
    info = records[target]
    cpu = info["VCpuInfo"]["DefaultVCpus"]
    require(
        len(types) == 2
        and records[old]["FreeTierEligible"] is False
        and info["FreeTierEligible"] is True
        and target.startswith(("c", "m"))
        and cpu >= 2
        and info["MemoryInfo"]["SizeInMiB"] >= 4096
        and "x86_64" in info["ProcessorInfo"]["SupportedArchitectures"]
        and "on-demand" in info["SupportedUsageClasses"],
        "Check EC2 eligibility and x86 On-Demand capacity.",
    )
    ids = {s["subnetId"] for s in baseline["network"]["nodeSubnets"]}
    subnets = ec2.describe_subnets(SubnetIds=sorted(ids))["Subnets"]
    zones = {s["AvailabilityZone"] for s in subnets}
    desired = request["configuration"]["nodeGroups"][0]["desiredSize"]
    available = {s["SubnetId"]: s.get("AvailableIpAddressCount") for s in subnets}
    require(
        available.keys() == ids
        and len(subnets) == len(ids)
        and len(zones) >= 2
        and all(
            s["State"] == "available" and s["VpcId"] == baseline["network"]["vpc"]["vpcId"]
            for s in subnets
        )
        and all(type(count) is int and count > 0 for count in available.values())
        and sum(available.values()) >= desired,
        "Verify the approved subnets and enough free IP addresses for the desired workers.",
    )
    offers = ec2.describe_instance_type_offerings(
        LocationType="availability-zone",
        Filters=[
            {"Name": "instance-type", "Values": [target]},
            {"Name": "location", "Values": sorted(zones)},
        ],
    )
    require(
        {x["Location"] for x in offers["InstanceTypeOfferings"] if x["InstanceType"] == target} == zones,
        "Check instance type availability in every node zone.",
    )
    quota = clients["service-quotas"].get_service_quota(ServiceCode="ec2", QuotaCode="L-1216C47A")["Quota"][
        "Value"
    ]
    # Conservatively count all non-Spot instances. Use default vCPU counts, even for custom CPU options.
    counts = {}
    for page in ec2.get_paginator("describe_instances").paginate(
        Filters=[{"Name": "instance-state-name", "Values": ["pending", "running"]}]
    ):
        for reservation in page["Reservations"]:
            for vm in reservation["Instances"]:
                if vm.get("InstanceLifecycle") != "spot":
                    key = vm["InstanceType"]
                    counts[key] = counts.get(key, 0) + 1
    for page in ec2.get_paginator("describe_capacity_reservations").paginate(
        Filters=[{"Name": "state", "Values": ["active"]}]
    ):
        for reservation in page["CapacityReservations"]:
            key = reservation["InstanceType"]
            counts[key] = counts.get(key, 0) + reservation["AvailableInstanceCount"]
    missing = sorted(counts.keys() - records.keys())
    for start in range(0, len(missing), 100):
        batch = ec2.describe_instance_types(InstanceTypes=missing[start : start + 100])["InstanceTypes"]
        records.update({v["InstanceType"]: v for v in batch})
    used = sum(n * records[t]["VCpuInfo"]["DefaultVCpus"] for t, n in counts.items())
    require(
        math.isfinite(quota) and quota >= used + desired * cpu,
        "Insufficient verified regional On-Demand vCPU headroom.",
    )


def check_live(request, clients, resources):
    intent = request["nodeGroupRecovery"]
    name, cluster = intent["group"], request["clusterName"]
    baseline = request["environment"]["configuration"]
    region, account = baseline["location"]["region"], baseline["account"]["accountId"]
    prefix = f"arn:aws:eks:{region}:{account}:"
    eks = clients["eks"]
    control = eks.describe_cluster(name=cluster)["cluster"]
    recorded = resources["aws_eks_cluster.this"]
    groups = eks.list_nodegroups(clusterName=cluster)
    require(
        control["arn"] == recorded["arn"] == prefix + "cluster/" + cluster
        and recorded["id"] == cluster
        and control["status"] == "ACTIVE"
        and control["tags"]["NaviganClusterId"] == request["clusterId"]
        and control["resourcesVpcConfig"]["vpcId"] == baseline["network"]["vpc"]["vpcId"]
        and control["resourcesVpcConfig"]["endpointPublicAccess"] is False
        and control["resourcesVpcConfig"]["endpointPrivateAccess"] is True
        and control["version"] == request["configuration"]["kubernetesVersion"]
        and groups["nodegroups"] == [name]
        and not groups.get("nextToken"),
        "Expected the original private cluster and a single failed group.",
    )
    pool = eks.describe_nodegroup(clusterName=cluster, nodegroupName=name)["nodegroup"]
    # A saved plan cannot reveal ownership changes made since certification.
    live_tags = pool.get("tags")
    require(
        isinstance(live_tags, dict)
        and all(k in live_tags and live_tags[k] == v for k, v in approved_group_tags(request).items()),
        "The live node group tags no longer match the approved configuration.",
    )
    saved = resources[target_address(name)]
    arn = pool["nodegroupArn"]
    started, failed = (datetime.fromisoformat(intent[k]) for k in ("startedAt", "failedAt"))
    scaling = pool["scalingConfig"]
    group = request["configuration"]["nodeGroups"][0]
    lt = resources["aws_launch_template.node[" + json.dumps(name) + "]"]
    issues = pool["health"]["issues"]
    # Failed provider creates can leave only a name-based ID in raw state.
    # Also require both creation timestamps inside the recorded failed build.
    require(
        pool["status"] == "CREATE_FAILED"
        and pool["clusterName"] == cluster
        and pool["nodegroupName"] == name
        and arn.startswith(prefix + f"nodegroup/{cluster}/{name}/")
        and (not saved.get("arn") or saved["arn"] == arn)
        and started <= pool["createdAt"] <= failed
        and pool["instanceTypes"] == [intent["fromType"]]
        and pool["nodeRole"] == baseline["iam"]["nodeRole"]["roleArn"]
        and pool["capacityType"] == "ON_DEMAND"
        and pool["labels"]
        == {
            "navigan.io/platform-services": "true",
            "navigan.io/managed-by": "navigan",
            "navigan.io/node-purpose": "system",
        }
        and pool["taints"] == [{"key": "navigan.io/system-only", "value": "true", "effect": "NO_SCHEDULE"}]
        and pool["launchTemplate"]["id"] == lt["id"]
        and pool["launchTemplate"]["version"] == str(lt["latest_version"])
        and sorted(pool["subnets"]) == sorted(s["subnetId"] for s in baseline["network"]["nodeSubnets"])
        and all(scaling[k] == group[k] for k in ("minSize", "desiredSize", "maxSize"))
        and issues
        and all(
            i["code"] == "AsgInstanceLaunchFailures"
            and "free tier" in i["message"].lower()
            and "not eligible" in i["message"].lower()
            for i in issues
        ),
        "The failed group, launch cause or ownership changed.",
    )
    (link,) = pool["resources"]["autoScalingGroups"]
    original = link["name"]
    response = clients["autoscaling"].describe_auto_scaling_groups(AutoScalingGroupNames=[original])
    (asg,) = response["AutoScalingGroups"]
    require(
        asg["AutoScalingGroupName"] == original
        and started <= asg["CreatedTime"] <= failed
        and not response.get("NextToken")
        and asg["Instances"] == []
        and asg["DesiredCapacity"] == scaling["desiredSize"]
        and asg["MinSize"] == scaling["minSize"]
        and asg["MaxSize"] == scaling["maxSize"]
        and all(p["ProcessName"] != "Launch" for p in asg["SuspendedProcesses"]),
        "The original Auto Scaling group must still be empty and unchanged.",
    )
    return pool, asg["AutoScalingGroupARN"]


def verify(plan, request, clients, s3, bucket):
    """Run for both certification and saved-plan apply. Return only a stable fingerprint."""
    failed_input(request, s3, bucket)
    resources, state_hash = read_state(request, s3, bucket)
    check_diff(plan, request, resources)
    check_capacity(request, clients)
    pool, asg = check_live(request, clients, resources)
    arn = pool["nodegroupArn"]
    name = request["nodeGroupRecovery"]["group"]
    target = target_address(name)
    before = next(r["change"]["before"] for r in plan["resource_changes"] if r["address"] == target)
    if plan.get("resource_drift"):
        template = resources["aws_launch_template.node[" + json.dumps(name) + "]"]
        try:
            check_refresh(plan["resource_drift"][0]["change"], resources[target], before, pool, template)
        except (KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
            detail = drift_summary(plan["resource_drift"], name)
            raise ValueError("System node group recovery blocked. Unverified " + detail + ".") from exc
    require(not before.get("arn") or before["arn"] == arn, "The refreshed group identity changed.")
    return hashlib.sha256(json.dumps([state_hash, arn, asg]).encode()).hexdigest()


def verify_completion(plan, request, outputs, s3, bucket):
    resources, _ = read_state(request, s3, bucket, completed=True)
    intent = request["nodeGroupRecovery"]
    name = intent["group"]
    for item in plan["resource_changes"]:
        if item["address"] in addresses(name):
            require(
                resources[item["address"]]["id"] == item["change"]["before"]["id"],
                "A protected resource identity changed after apply.",
            )
    pool = resources[target_address(name)]
    expected = next(
        r["change"]["after"] for r in plan["resource_changes"] if r["address"] == target_address(name)
    )
    require(
        all(
            pool[k] == expected[k]
            for k in ("labels", "taint", "scaling_config", "capacity_type", "node_role_arn")
        ),
        "The recovered group failed its protection checks.",
    )
    require(
        pool["status"] == "ACTIVE"
        and pool["instance_types"] == [intent["toType"]]
        and outputs["cluster_name"]["value"] == request["clusterName"]
        and outputs["node_groups"]["value"] == {name: pool["arn"]},
        "Failed to verify the new group in the saved state.",
    )
