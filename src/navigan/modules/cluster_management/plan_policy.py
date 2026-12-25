"""Shared, dependency-free policy for the runner image and the Cluster API.

Only the allowlisted facts below leave the runner. Never serialize the full
Terraform JSON, which can include credentials and sensitive outputs.
"""

import hashlib
import json
import re

VERSION = "navigan.eks.v2"
PROTECTED_MODULE = "1.1.0"


def initial_creation(plan):
    """No import, move, prior resource, state reconciliation or replacement."""
    changes = plan.get("resource_changes") or []
    return (
        sum(item.get("address") == "aws_eks_cluster.this" and item.get("type") == "aws_eks_cluster"
            and item.get("mode") == "managed" for item in changes) == 1
        and all(
            not item.get("previous_address")
            and not item["change"].get("importing")
            and item["change"].get("before") is None
            and (
                (item.get("mode") == "managed" and item["change"].get("actions") == ["create"])
                or (item.get("mode") == "data" and item["change"].get("actions") == ["read"])
            )
            for item in changes
        )
    )


def scope(configuration, storage=False):
    if storage:
        return "storage", None
    groups = configuration.get("nodeGroups") or []
    systems = [
        group
        for index, group in enumerate(groups)
        if group.get("purpose", "SYSTEM" if index == 0 else "APPLICATION") == "SYSTEM"
    ]
    if len(systems) != 1 or not systems[0].get("name"):
        return "invalid", None
    group = systems[0]
    mode = group.get("managementMode", "MANAGED")
    if mode == "ADOPTED":
        return "adopted", group["name"]
    return ("managed", group["name"]) if mode == "MANAGED" else ("invalid", None)


def _application_only(changes, name):
    """Adding application capacity must not change existing infrastructure."""
    allowed = {f'aws_launch_template.node["{name}"]', f'aws_eks_node_group.this["{name}"]'}
    seen = set()
    for resource in changes:
        change = resource.get("change") or {}
        actions = change.get("actions")
        address = resource.get("address")
        if resource.get("previous_address") or change.get("importing"):
            return False
        if address in allowed:
            if address in seen or resource.get("mode") != "managed" or actions not in (["create"], ["no-op"]):
                return False
            seen.add(address)
        elif actions != ["no-op"] and not (resource.get("mode") == "data" and actions == ["read"]):
            return False
    return seen == allowed


def recovery_digest(intent):
    return hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_facts(plan, configuration, storage=False, application_group=None, recovery_evidence=None):
    kind, name = scope(configuration, storage)
    changes = plan.get("resource_changes") or []
    facts = {
        "complete": plan.get("complete") is True
        and not plan.get("errored")
        and not plan.get("deferred_changes")
        and not plan.get("action_invocations"),
    }
    if kind == "storage":
        return facts
    if application_group:
        facts["applicationOnly"] = _application_only(changes, application_group)
    address = "aws_eks_node_group.this[" + json.dumps(name) + "]"
    matches = [r for r in changes if r.get("address") == address]
    if kind == "adopted":
        # Adopted pools are read via a Terraform data source. Never treat a
        # new cluster or a managed resource as an adoption.
        facts["existingOnly"] = (
            not matches
            and any(
                r.get("type") == "aws_eks_cluster"
                and r.get("mode") == "managed"
                and r["change"]["actions"] in (["no-op"], ["update"])
                for r in changes
            )
            and not any(
                r.get("type") == "aws_eks_cluster" and "create" in r["change"]["actions"] for r in changes
            )
        )
        return facts
    if kind != "managed" or len(matches) != 1:
        return facts
    resource = matches[0]
    change = resource["change"]
    after = change.get("after") or {}
    allowed = (["create"], ["update"], ["no-op"])
    if recovery_evidence:
        allowed = (["delete", "create"],)
        facts["recoveryEvidence"] = recovery_evidence
    if (
        resource.get("type") != "aws_eks_node_group"
        or resource.get("mode") != "managed"
        or change.get("actions") not in allowed
        or after.get("node_group_name") != name
    ):
        return facts
    unknown = change.get("after_unknown") or {}
    if any(unknown.get(key) is True for key in ("labels", "taint", "scaling_config", "capacity_type")):
        return facts
    labels = after.get("labels") or {}
    scaling = after.get("scaling_config") or []
    sizes = scaling[0] if len(scaling) == 1 else {}
    facts.update(
        {
            "group": name,
            "platformServices": labels.get("navigan.io/platform-services") == "true",
            "systemPurpose": labels.get("navigan.io/node-purpose") == "system",
            "systemOnly": any(
                t.get("key") == "navigan.io/system-only"
                and t.get("value") == "true"
                and t.get("effect") == "NO_SCHEDULE"
                for t in after.get("taint") or []
            ),
            "onDemand": after.get("capacity_type") == "ON_DEMAND",
            "minimum": sizes.get("min_size"),
            "desired": sizes.get("desired_size"),
        }
    )
    return facts


def evaluate(kind, name, facts, scan_ok, application_group=None, recovery=None):
    checks = {"completePlan": facts.get("complete") is True, "securityPolicy": scan_ok is True}
    if kind == "storage":
        checks["storageOnly"] = scan_ok is True
    elif kind == "adopted":
        checks["existingAdoptedPool"] = facts.get("existingOnly") is True
    elif kind == "managed":
        checks["systemGroup"] = facts.get("group") == name
        for key in ("platformServices", "systemPurpose", "systemOnly", "onDemand"):
            checks[key] = facts.get(key) is True
        for key in ("minimum", "desired"):
            checks[key] = type(facts.get(key)) is int and facts[key] >= 2
    else:
        checks["systemGroup"] = False
    if application_group:
        checks["applicationOnly"] = facts.get("applicationOnly") is True
    if recovery:
        checks["failedSystemGroupOnly"] = bool(
            kind == "managed" and not application_group and recovery["group"] == name
            and facts.get("recoveryIntent") == recovery_digest(recovery)
            and re.fullmatch("[a-f0-9]{64}", facts.get("recoveryEvidence", ""))
        )
    elif "recoveryEvidence" in facts or "recoveryIntent" in facts:
        checks["failedSystemGroupOnly"] = False
    return checks
