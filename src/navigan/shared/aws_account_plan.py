"""Account-bound, read-only AWS plan and EKS capacity evidence."""
from datetime import datetime, timezone

from botocore.config import Config
from navigan.shared.errors import ApiError

READ_CONFIG = Config(connect_timeout=2, read_timeout=4, retries={"total_max_attempts": 1})


def read_account_plan(session, account_id, partition="aws"):
    observed = {"type": "UNVERIFIED", "status": "UNVERIFIED",
                "observedAt": datetime.now(timezone.utc).isoformat()}
    if partition != "aws":
        return observed
    try:
        plan = session.client("freetier", region_name="us-east-1", config=READ_CONFIG).get_account_plan_state()
        if (plan.get("accountId") == account_id
                and plan.get("accountPlanType") in {"FREE", "PAID"}
                and plan.get("accountPlanStatus") in {"ACTIVE", "EXPIRED", "NOT_STARTED"}):
            observed.update(type=plan["accountPlanType"], status=plan["accountPlanStatus"])
            expiration = plan.get("accountPlanExpirationDate")
            if isinstance(expiration, datetime):
                observed["expiresAt"] = expiration.isoformat()
    except Exception:
        # No billing credits, credentials, or raw AWS exceptions leave this boundary.
        pass
    return observed


def catalogue(configuration):
    contract = configuration.get("extensions", {}).get("provisioningContract", {})
    entries = contract.get("instanceTypes", [])
    if configuration.get("clusters"):
        # Named blueprints own the entire pool specification; retain their constraint.
        entries = [item for blueprint in configuration["clusters"]
                   for group in blueprint.get("nodeGroups", [])
                   for item in group.get("instanceTypes", [])]
    return sorted({entry if isinstance(entry, str) else entry["instanceType"]
                   for entry in entries if isinstance(entry, str)
                   or isinstance(entry, dict) and isinstance(entry.get("instanceType"), str)})


def _pages(client, action, key, **args):
    # Explicit pagination; never interpret an incomplete response as eligibility.
    for page in client.get_paginator(action).paginate(**args):
        yield from page[key]


def eligibility(session, configuration, plan, *, selected=None):
    """Intersect an approved catalogue with observed availability and the x86 EKS AMI."""
    approved = set(catalogue(configuration))
    types = set(selected) if selected is not None else approved
    if not types or not types.issubset(approved):
        raise ApiError(422, "INSTANCE_TYPE_NOT_APPROVED", "Select instance types from the approved environment.")
    region = configuration["location"]["region"]
    network = configuration["network"]
    subnets = [s if isinstance(s, str) else s.get("subnetId")
               for s in network.get("nodeSubnets", [])]
    if not subnets or not all(subnets):
        raise ApiError(409, "CAPACITY_ELIGIBILITY_UNVERIFIED", "Select approved worker subnets first.")
    try:
        ec2 = session.client("ec2", region_name=region, config=READ_CONFIG)
        subnet_rows = ec2.describe_subnets(SubnetIds=list(set(subnets)))["Subnets"]
        if {s["SubnetId"] for s in subnet_rows} != set(subnets):
            raise ValueError("Incomplete subnet evidence")
        zones = {s["AvailabilityZone"] for s in subnet_rows}
        vpc = network.get("vpc", {}).get("vpcId")
        if len(zones) < 2 or any(s.get("VpcId") != vpc for s in subnet_rows):
            raise ValueError("Subnet binding changed")
        # For a selected pool, query just those types. For discovery, filter the
        # AWS inventory first (one paginated query), rather than N calls per type.
        if selected is not None:
            records = ec2.describe_instance_types(InstanceTypes=sorted(types))["InstanceTypes"]
            if {item["InstanceType"] for item in records} != types:
                raise ValueError("Incomplete instance type evidence")
        else:
            filters = [{"Name": "processor-info.supported-architecture", "Values": ["x86_64"]}]
            if plan.get("type") != "PAID" or plan.get("status") != "ACTIVE":
                filters.append({"Name": "free-tier-eligible", "Values": ["true"]})
            records = list(_pages(ec2, "describe_instance_types", "InstanceTypes", Filters=filters))
        eligible = set()
        if plan.get("status") not in {"EXPIRED", "NOT_STARTED"}:
            for item in records:
                name = item["InstanceType"]
                if (name in types and not name.endswith((".nano", ".micro"))
                        and "x86_64" in item.get("ProcessorInfo", {}).get("SupportedArchitectures", [])
                        and (item.get("FreeTierEligible") is True
                             or (item.get("FreeTierEligible") is False
                                 and plan.get("type") == "PAID" and plan.get("status") == "ACTIVE"))):
                    eligible.add(name)
        if eligible:
            filters = [{"Name": "location", "Values": sorted(zones)}]
            if selected is not None:
                filters.append({"Name": "instance-type", "Values": sorted(eligible)})
            offerings = {(r["InstanceType"], r["Location"]) for r in _pages(
                ec2, "describe_instance_type_offerings", "InstanceTypeOfferings",
                LocationType="availability-zone", Filters=filters)}
            eligible = {name for name in eligible if all((name, zone) in offerings for zone in zones)}
        return {"accountPlan": plan, "eligibleInstanceTypes": sorted(eligible),
                "availabilityZones": sorted(zones), "status": "OBSERVED"}
    except Exception:
        raise ApiError(409, "CAPACITY_ELIGIBILITY_UNVERIFIED",
                       "AWS instance and subnet eligibility could not be verified. Recheck account access.") from None
