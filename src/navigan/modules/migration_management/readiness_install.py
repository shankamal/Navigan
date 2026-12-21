"""Private EKS installer. Only create missing Navigan controls. Never patch or delete."""

import json
import re
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from botocore.exceptions import ClientError

from .readiness_inspection import BASE, CONTROLS, POLICY, RBAC, check_bindings, check_guard
from .readiness_probe import active_namespace, identity, private_get
from .target_discovery import resolve_private_eks_target
from .validation_preparation import require

FILES = Path("/app/onboarding")
INSPECTOR = "navigan-readiness-inspector"
KINDS = ("admission", "preflight")


def verify_scope(plan, region, role):
    account = plan["cluster"].split(":")[4]
    require(
        plan["installer_role"] == role
        and re.fullmatch(r"CLU-[0-9a-f]{32}", plan["target"])
        and re.fullmatch(
            r"arn:aws:eks:" + re.escape(region) + r":[0-9]{12}:cluster/[a-zA-Z0-9_-]{1,100}", plan["cluster"]
        ),
        "ONBOARDING_DOMAIN",
    )
    principals = [role, plan["inspector_role"]]
    for kind in KINDS:
        slot = plan[kind]
        if slot["role"]:
            principals.append(slot["role"])
        if slot["owned"]:
            require(
                slot["secret"].startswith(f"arn:aws:secretsmanager:{region}:{account}:secret:"),
                "ONBOARDING_SECRET",
            )
    require(
        len(set(principals)) == len(principals)
        and all(re.fullmatch(f"arn:aws:iam::{account}:role/[A-Za-z0-9_+=,.@/-]+", p) for p in principals),
        "ONBOARDING_IDENTITY",
    )
    for field in ("namespaces", "repositories"):
        values = plan[field]
        require(1 <= len(values) <= 100 and values == sorted(set(values)), "ONBOARDING_SCOPE")
    for ns in plan["namespaces"]:
        require(
            re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", ns)
            and ns != "default"
            and not ns.startswith("kube-"),
            "ONBOARDING_NAMESPACE",
        )
    prefix = f"{account}.dkr.ecr.{region}.amazonaws.com/"
    for repo in plan["repositories"]:
        require(
            repo.startswith(prefix)
            and len(repo) <= 1024
            and re.fullmatch(r"[a-z0-9]+([._/-][a-z0-9]+)*", repo[len(prefix) :]),
            "ONBOARDING_REPOSITORY",
        )


def controls(kind, namespaces):
    name, spec, binding, role, rules, group = CONTROLS[kind]
    for suffix, obj, desired in (
        ("ies", "ValidatingAdmissionPolicy", spec),
        ("ybindings", "ValidatingAdmissionPolicyBinding", binding),
    ):
        yield (
            POLICY + suffix,
            {
                "apiVersion": "admissionregistration.k8s.io/v1",
                "kind": obj,
                "metadata": {"name": name},
                "spec": desired,
            },
        )
    prefix = {"apiVersion": RBAC + "/v1"}
    yield BASE + "clusterroles", {**prefix, "kind": "ClusterRole", "metadata": {"name": role}, "rules": rules}
    for ns in namespaces:
        reader = group + "-read-" + ns
        yield (
            BASE + "clusterroles",
            {
                **prefix,
                "kind": "ClusterRole",
                "metadata": {"name": reader},
                "rules": [
                    {"apiGroups": [""], "resources": ["namespaces"], "resourceNames": [ns], "verbs": ["get"]}
                ],
            },
        )
        for cluster in (True, False):
            path = "clusterrolebindings" if cluster else f"namespaces/{ns}/rolebindings"
            yield (
                BASE + path,
                {
                    **prefix,
                    "kind": "ClusterRoleBinding" if cluster else "RoleBinding",
                    "metadata": {"name": reader} if cluster else {"name": group, "namespace": ns},
                    "subjects": [{"kind": "Group", "name": group, "apiGroup": RBAC}],
                    "roleRef": {"kind": "ClusterRole", "name": reader if cluster else role, "apiGroup": RBAC},
                },
            )


def post_control(endpoint, tls, token, path, obj):
    conn = HTTPSConnection(urlsplit(endpoint).hostname, timeout=8, context=tls)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(obj).encode(),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        require(response.status == 201, "ONBOARDING_CREATE_DENIED")
        if obj["kind"] == "SubjectAccessReview":
            return json.loads(response.read(32768))["status"]
    finally:
        conn.close()


def ensure_control(get, create, path, desired):
    url = path + "/" + desired["metadata"]["name"]
    found = get(url, allow_missing=True)
    if found is None:
        create(path, desired)
        found = get(url)
    require(
        not found["metadata"].get("deletionTimestamp")
        and not found.get("aggregationRule")
        and all(found["metadata"].get(k) == v for k, v in desired["metadata"].items())
        and all(found.get(k) == v for k, v in desired.items() if k not in ("metadata", "spec")),
        "ONBOARDING_CONTROL_CONFLICT",
    )


def check_existing_access(get, namespaces):
    groups = {INSPECTOR, *(c[-1] for c in CONTROLS.values())}
    legacy = get("/api/v1/namespaces/kube-system/configmaps/aws-auth", allow_missing=True)
    if legacy is not None:
        require(not any(g in json.dumps(legacy["data"]) for g in groups), "ONBOARDING_LEGACY_ACCESS")
    # Do not fill in a missing role already referenced by an unrelated principal.
    allowed = {}
    for kind in KINDS:
        for _, obj in controls(kind, namespaces):
            if "roleRef" in obj:
                allowed[(obj["metadata"].get("namespace"), obj["metadata"]["name"])] = obj
    allowed[(None, INSPECTOR)] = list(
        yaml.safe_load_all((FILES / "readiness-inspector-rbac.yaml").read_text())
    )[1]
    for suffix in ("clusterrolebindings", "rolebindings"):
        result = get(BASE + suffix)
        require(not result["metadata"].get("continue"), "ONBOARDING_INCOMPLETE_RBAC")
        for item in result["items"]:
            ref = item["roleRef"]
            if not (
                any(s.get("kind") == "Group" and s.get("name") in groups for s in item.get("subjects", []))
                or (ref["kind"] == "ClusterRole" and any(ref["name"].startswith(g) for g in groups))
            ):
                continue
            meta = item["metadata"]
            match = allowed.get((meta.get("namespace"), meta["name"]))
            require(
                match
                and match["roleRef"] == ref
                and item.get("subjects") == match["subjects"]
                and not meta.get("deletionTimestamp"),
                "ONBOARDING_UNEXPECTED_ACCESS",
            )


def verify_preflight_permissions(post, namespaces):
    group = CONTROLS["preflight"][-1]

    def check(allowed, verb, resource, ns=None, name=None, api=""):
        attrs = {"verb": verb, "resource": resource, "group": api}
        if ns:
            attrs["namespace"] = ns
        if name:
            attrs["name"] = name
        status = post(
            "/apis/authorization.k8s.io/v1/subjectaccessreviews",
            {
                "kind": "SubjectAccessReview",
                "apiVersion": "authorization.k8s.io/v1",
                "spec": {
                    "user": group + "-sar",
                    "groups": [group, "system:authenticated"],
                    "resourceAttributes": attrs,
                },
            },
        )
        require(
            status["allowed"] is allowed and not status.get("evaluationError"), "ONBOARDING_AUTHORIZATION"
        )

    check(False, "list", "namespaces")
    check(False, "get", "namespaces", name="kube-system")
    check(False, "get", "configmaps", "kube-system", "navigan-authz-probe")
    for ns in namespaces:
        check(True, "get", "namespaces", name=ns)
        for rule in CONTROLS["preflight"][4]:
            for resource in rule["resources"]:
                api = rule["apiGroups"][0]
                check(True, "get", resource, ns, "navigan-authz-probe", api)
                check(False, "list", resource, ns, api=api)
                check(False, "create", resource, ns, api=api)
        for verb in ("update", "patch", "delete", "deletecollection", "watch"):
            check(False, verb, "configmaps", ns, "navigan-authz-probe")
        check(False, "get", "secrets", ns, "navigan-authz-probe")
        check(False, "list", "secrets", ns)
        check(False, "create", "pods", ns)


def install_controls(get, create, namespaces):
    for ns in namespaces:
        value = get("/api/v1/namespaces/" + ns, allow_missing=True)
        require(value is not None, "READINESS_NAMESPACE_UNAVAILABLE")
        active_namespace(value, ns)
        require(not value["metadata"].get("deletionTimestamp"), "ONBOARDING_NAMESPACE")
    # Guard both groups and wait for Kubernetes type checking before any RBAC grant.
    for kind in KINDS:
        for path, obj in controls(kind, []):
            if "spec" in obj:
                ensure_control(get, create, path, obj)
        check_guard(get, CONTROLS[kind])
    for kind in KINDS:
        for path, obj in controls(kind, namespaces):
            if "spec" not in obj:
                ensure_control(get, create, path, obj)
        check_bindings(get, CONTROLS[kind], namespaces)
    for obj in yaml.safe_load_all((FILES / "readiness-inspector-rbac.yaml").read_text()):
        ensure_control(get, create, BASE + obj["kind"].lower() + "s", obj)


def access_entries(eks, cluster, expected):
    groups = {INSPECTOR, *(c[-1] for c in CONTROLS.values())}
    seen = set()
    for page in eks.get_paginator("list_access_entries").paginate(clusterName=cluster):
        for principal in page["accessEntries"]:
            args = {"clusterName": cluster, "principalArn": principal}
            entry = eks.describe_access_entry(**args)["accessEntry"]
            assigned = entry.get("kubernetesGroups", [])
            if principal not in expected and not groups.intersection(assigned):
                continue
            require(
                principal in expected
                and entry["type"] == "STANDARD"
                and entry["principalArn"] == principal
                and assigned == [expected[principal]],
                "ONBOARDING_UNEXPECTED_ACCESS",
            )
            policies = eks.list_associated_access_policies(**args)
            require(
                not policies.get("nextToken") and not policies["associatedAccessPolicies"],
                "ONBOARDING_EXTRA_ACCESS",
            )
            seen.add(principal)
    return set(expected) - seen


def stack(cf, plan, kind, config, authorize):
    slot = plan[kind]
    if not slot["owned"]:
        return slot["role"]
    name = "ng-" + plan["target"][4:] + "-" + kind[0]
    output = "ValidatorRoleArn" if kind == "admission" else "StagingPreflightRoleArn"
    params = {
        key: config[key]
        for key in (
            "ClusterArn",
            "WorkerImage",
            "ExecutionRoleArn",
            "SubnetIds",
            "SecurityGroupIds",
            "DatabaseProxyHost",
            "DatabaseName",
            "SecretsKmsKeyArn",
        )
    }
    params.update(
        TargetClusterArn=plan["cluster"], TargetId=plan["target"], ReadinessProbes="true", DesiredCount="1"
    )
    if kind == "admission":
        params.update(ValidatorDatabaseSecretArn=slot["secret"], UseScopedValidatorRegistry="true")
        file = "validation-worker-service.yaml"
    else:
        prefix = "arn:aws:ecr:" + ":".join(plan["cluster"].split(":")[3:5]) + ":repository/"
        params.update(
            StagingPreflightDatabaseSecretArn=slot["secret"],
            VerificationEnabled="true",
            ApprovedRepositoryArns=",".join(prefix + r.split("/", 1)[1] for r in plan["repositories"]),
        )
        file = "staging-preflight-worker-service.yaml"
    # Derive the name from the immutable ID to avoid generated IAM name truncation.
    template = (FILES / file).read_text()
    marker = "      AssumeRolePolicyDocument:"
    require(template.count(marker) == 1, "ONBOARDING_TEMPLATE")
    template = template.replace(
        marker, "      RoleName: !Sub '" + "ng-${TargetId}-" + kind[0] + "-worker'\n" + marker
    )
    expected = (
        "arn:aws:iam::"
        + plan["cluster"].split(":")[4]
        + ":role/ng-"
        + plan["target"]
        + "-"
        + kind[0]
        + "-worker"
    )
    try:
        existing = cf.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError as error:
        detail = error.response["Error"]
        if detail["Code"] != "ValidationError" or "does not exist" not in detail["Message"]:
            raise
        require(slot["status"] == "NEW", "ONBOARDING_STACK_LOST")
        authorize()
        cf.create_stack(
            StackName=name,
            RoleARN=config["StackRoleArn"],
            TemplateBody=template,
            Parameters=[{"ParameterKey": k, "ParameterValue": v} for k, v in params.items()],
            Capabilities=["CAPABILITY_NAMED_IAM"],
            Tags=[{"Key": "NaviganReadiness", "Value": plan["policy_key"]}],
        )
        return None
    require(
        existing.get("RoleARN") == config["StackRoleArn"]
        and {t["Key"]: t["Value"] for t in existing["Tags"]}.get("NaviganReadiness") == plan["policy_key"]
        and {p["ParameterKey"]: p["ParameterValue"] for p in existing["Parameters"]} == params,
        "ONBOARDING_STACK_CONFLICT",
    )
    if existing["StackStatus"] == "CREATE_IN_PROGRESS":
        return None
    require(
        existing["StackStatus"] in ("CREATE_COMPLETE", "UPDATE_COMPLETE")
        and cf.get_template(StackName=name, TemplateStage="Original")["TemplateBody"].strip()
        == template.strip()
        and {o["OutputKey"]: o["OutputValue"] for o in existing["Outputs"]}[output] == expected
        and slot["role"] in (None, expected),
        "ONBOARDING_STACK_DRIFT",
    )
    return expected


def install(session, plan, config, authorize):
    region = config["AWS_REGION"]
    role = config["InstallerRoleArn"]
    verify_scope(plan, region, role)
    arn = plan["cluster"]
    cluster = arn.split("/")[-1]
    eks = session.client("eks", region_name=region)
    endpoint, tls = resolve_private_eks_target(
        registered_arn=arn, region=region, client=eks, private_only=True
    )
    token = identity(session, arn, region, role)()
    get = private_get(session, arn, region, role)
    expected = {plan["inspector_role"]: INSPECTOR}
    for kind in KINDS:
        slot = plan[kind]
        principal = (
            slot["role"]
            or "arn:aws:iam::" + arn.split(":")[4] + ":role/ng-" + plan["target"] + "-" + kind[0] + "-worker"
        )
        expected[principal] = CONTROLS[kind][-1]
    require(len(expected) == 3, "ONBOARDING_IDENTITY")
    missing = access_entries(eks, cluster, expected)

    def create(path, obj):
        authorize()
        post_control(endpoint, tls, token, path, obj)

    # A registered worker without its access entry may have been intentionally revoked.
    for kind in KINDS:
        if plan[kind]["role"] is not None:
            require(plan[kind]["role"] not in missing, "ONBOARDING_WORKER_ACCESS_REMOVED")
    check_existing_access(get, plan["namespaces"])
    install_controls(get, create, plan["namespaces"])
    authorize()
    verify_preflight_permissions(
        lambda path, obj: post_control(endpoint, tls, token, path, obj), plan["namespaces"]
    )
    cf = session.client("cloudformation", region_name=region)
    roles = [stack(cf, plan, kind, config, authorize) for kind in KINDS]
    if not all(roles):
        return None
    require(set(roles) == set(expected) - {plan["inspector_role"]}, "ONBOARDING_IDENTITY")
    for principal in sorted(missing):
        authorize()
        eks.create_access_entry(
            clusterName=cluster,
            principalArn=principal,
            type="STANDARD",
            kubernetesGroups=[expected[principal]],
        )
    if missing:
        return None
    return roles
