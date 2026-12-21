"""Independent inspection of the installed private EKS controls. No apply or bootstrap."""

from copy import deepcopy
from fnmatch import fnmatchcase

from .readiness_probe import private_get
from .validation_preparation import DNS, require

# Pinned to the two sets of managed installer manifests by a regression test.
CONTROLS = {
    "admission": [
        "navigan-admission-validator-dry-run",
        {
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["*"],
                        "apiVersions": ["*"],
                        "operations": ["CREATE", "UPDATE", "DELETE", "CONNECT"],
                        "resources": ["*/*"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "navigan-validator",
                    "expression": "'navigan-admission-validator' in request.userInfo.groups",
                }
            ],
            "validations": [
                {
                    "expression": "request.operation == 'CREATE' && has(request.dryRun) && request.dryRun",
                    "message": "The Navigan validator may only perform admission dry-run creates.",
                }
            ],
        },
        {"policyName": "navigan-admission-validator-dry-run", "validationActions": ["Deny"]},
        "navigan-admission-validator",
        [
            {"apiGroups": [""], "resources": ["resourcequotas", "limitranges"], "verbs": ["list"]},
            {
                "apiGroups": [""],
                "resources": ["configmaps", "serviceaccounts", "services", "persistentvolumeclaims"],
                "verbs": ["create"],
            },
            {
                "apiGroups": ["apps"],
                "resources": ["deployments", "statefulsets", "daemonsets"],
                "verbs": ["create"],
            },
            {"apiGroups": ["batch"], "resources": ["jobs", "cronjobs"], "verbs": ["create"]},
            {
                "apiGroups": ["networking.k8s.io"],
                "resources": ["ingresses", "networkpolicies"],
                "verbs": ["create"],
            },
            {
                "apiGroups": ["rbac.authorization.k8s.io"],
                "resources": ["roles", "rolebindings"],
                "verbs": ["create"],
            },
            {"apiGroups": ["autoscaling"], "resources": ["horizontalpodautoscalers"], "verbs": ["create"]},
            {"apiGroups": ["policy"], "resources": ["poddisruptionbudgets"], "verbs": ["create"]},
        ],
        "navigan-admission-validator",
    ],
    "preflight": [
        "navigan-staging-preflight-read-only",
        {
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["*"],
                        "apiVersions": ["*"],
                        "operations": ["CREATE", "UPDATE", "DELETE", "CONNECT"],
                        "resources": ["*/*"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "staging-preflight",
                    "expression": "'navigan-staging-preflight' in request.userInfo.groups",
                }
            ],
            "validations": [
                {"expression": "false", "message": "The Navigan staging preflight worker is read-only."}
            ],
        },
        {"policyName": "navigan-staging-preflight-read-only", "validationActions": ["Deny"]},
        "navigan-staging-preflight-read-only",
        [
            {
                "apiGroups": [""],
                "resources": ["configmaps", "serviceaccounts", "services", "persistentvolumeclaims"],
                "verbs": ["get"],
            },
            {
                "apiGroups": ["apps"],
                "resources": ["deployments", "statefulsets", "daemonsets"],
                "verbs": ["get"],
            },
            {"apiGroups": ["batch"], "resources": ["jobs", "cronjobs"], "verbs": ["get"]},
            {
                "apiGroups": ["networking.k8s.io"],
                "resources": ["ingresses", "networkpolicies"],
                "verbs": ["get"],
            },
            {
                "apiGroups": ["rbac.authorization.k8s.io"],
                "resources": ["roles", "rolebindings"],
                "verbs": ["get"],
            },
            {"apiGroups": ["autoscaling"], "resources": ["horizontalpodautoscalers"], "verbs": ["get"]},
            {"apiGroups": ["policy"], "resources": ["poddisruptionbudgets"], "verbs": ["get"]},
        ],
        "navigan-staging-preflight",
    ],
}

RBAC = "rbac.authorization.k8s.io"
BASE = "/apis/" + RBAC + "/v1/"
POLICY = "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolic"


def check_guard(get, control):
    name, expected, binding = control[:3]
    policy = get(POLICY + "ies/" + name)
    link = get(POLICY + "ybindings/" + name)
    for item in (policy, link):
        require(
            item["metadata"]["name"] == name and not item["metadata"].get("deletionTimestamp"),
            "READINESS_POLICY_MISSING",
        )
    require(
        policy["metadata"]["generation"] == policy["status"]["observedGeneration"]
        and policy["status"]["typeChecking"] in ({}, {"expressionWarnings": []}),
        "READINESS_POLICY_STALE",
    )
    for obj, key, ref in ((policy, "matchConstraints", expected), (link, "matchResources", binding)):
        spec = deepcopy(obj["spec"])
        rules = spec.get(key, {})
        for k, v in (("namespaceSelector", {}), ("objectSelector", {}), ("matchPolicy", "Equivalent")):
            if rules.get(k) == v:
                rules.pop(k)
        for rule in rules.get("resourceRules", []):
            if rule.get("scope") == "*":
                rule.pop("scope")
        if not rules:
            spec.pop(key, None)
        require(spec == ref, "READINESS_POLICY_DRIFT")


def check_bindings(get, control, namespaces):
    role, rules, group = control[3:]
    expected = set()

    def role_matches(name, required):
        value = get(BASE + "clusterroles/" + name)
        require(
            value["metadata"]["name"] == name
            and not value["metadata"].get("deletionTimestamp")
            and not value.get("aggregationRule")
            and value["rules"] == required,
            "READINESS_ROLE_DRIFT",
        )

    role_matches(role, rules)
    for ns in namespaces:
        require(DNS.fullmatch(ns) and "." not in ns and len(ns) <= 63, "READINESS_NAMESPACE_INVALID")
        reader = group + "-read-" + ns
        role_matches(
            reader,
            [{"apiGroups": [""], "resources": ["namespaces"], "resourceNames": [ns], "verbs": ["get"]}],
        )
        expected.update([(None, reader, reader), (ns, group, role)])
    subject = {"kind": "Group", "name": group, "apiGroup": RBAC}
    for resource in ("clusterrolebindings", "rolebindings"):
        data = get(BASE + resource)
        require(not data["metadata"].get("continue"), "READINESS_INCOMPLETE_RBAC")
        for item in data["items"]:
            subjects = item.get("subjects", [])
            if not any(s.get("kind") == "Group" and s.get("name") == group for s in subjects):
                continue
            meta = item["metadata"]
            ref = item["roleRef"]
            key = (meta.get("namespace"), meta["name"], ref["name"])
            require(
                not meta.get("deletionTimestamp")
                and key in expected
                and subjects == [subject]
                and ref == {"kind": "ClusterRole", "name": ref["name"], "apiGroup": RBAC},
                "READINESS_EXTRA_BINDING",
            )
            expected.remove(key)
    require(not expected, "READINESS_MISSING_BINDING")


def items(field):
    return field if isinstance(field, list) else [field]


def check_registry_policy(iam, role, repositories, account, region):
    # The approved worker uses only inline policies. Reject unreviewed additional ECR access.
    attached = iam.list_attached_role_policies(RoleName=role)
    policies = iam.list_role_policies(RoleName=role)
    require(
        not attached["AttachedPolicies"] and not attached["IsTruncated"] and not policies["IsTruncated"],
        "READINESS_IAM_DRIFT",
    )
    resources = set()
    for name in policies["PolicyNames"]:
        doc = iam.get_role_policy(RoleName=role, PolicyName=name)["PolicyDocument"]
        for st in items(doc["Statement"]):
            if st["Effect"] != "Allow":
                continue
            actions = [x.lower() for x in items(st["Action"])]
            if any(fnmatchcase("ecr:batchgetimage", a) or a.startswith("ecr:") for a in actions):
                require(
                    actions == ["ecr:batchgetimage"] and "NotResource" not in st, "READINESS_REGISTRY_ACCESS"
                )
                resources.update(items(st["Resource"]))
    prefix = f"{account}.dkr.ecr.{region}.amazonaws.com/"
    require(
        repositories
        and all(r.startswith(prefix) for r in repositories)
        and resources
        == {f"arn:aws:ecr:{region}:{account}:repository/" + r[len(prefix) :] for r in repositories},
        "READINESS_REGISTRY_SCOPE",
    )


def inspect(session, request, region, inspector):
    control = CONTROLS[request["kind"]]
    arn = request["cluster"]
    account = arn.split(":")[4]
    role = request["role"]
    require(
        account == role.split(":")[4] == inspector.split(":")[4]
        and role != inspector
        and arn.split(":")[3] == region,
        "READINESS_DOMAIN_CHANGED",
    )
    eks = session.client("eks", region_name=region)
    args = dict(clusterName=arn.rsplit("/", 1)[1], principalArn=role)
    entry = eks.describe_access_entry(**args)["accessEntry"]
    policies = eks.list_associated_access_policies(**args)
    require(
        entry["principalArn"] == role
        and entry["type"] == "STANDARD"
        and entry["kubernetesGroups"] == [control[-1]]
        and not policies["associatedAccessPolicies"]
        and not policies.get("nextToken"),
        "READINESS_ACCESS_CHANGED",
    )
    get = private_get(session, arn, region, inspector)
    check_guard(get, control)
    check_bindings(get, control, request["namespaces"])
    if request["kind"] == "preflight":
        check_registry_policy(
            session.client("iam"), role.rsplit("/", 1)[1], request["repositories"], account, region
        )
