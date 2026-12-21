"""Reconcile reviewed historical runs through the real renderer, admission and staging."""

import base64
from copy import deepcopy
import hashlib
import json
from unittest.mock import Mock

import pytest

from navigan.modules.migration_management import validation_plans as plans
from navigan.modules.migration_management.staging_readiness import build_scope
from navigan.modules.migration_management.validation_integration import (
    prepare_target_package,
    inspect_plain_export,
)
from navigan.modules.migration_management.validation_preparation import PreparationError, digest
from test_migration_validation_rendering import doc, plan, collected, stateful_case
from test_migration_validation_target_package import inputs, admission_plan


def scenario(ns="retailflow", parent="retailflow-periodic-check", *, with_storage=True, full_scope=False):
    args = inputs()
    ctx, draft, export = args["context"], args["planning_draft"], args["export"]
    image, definition = export["artifacts"]
    bundle = args["read_bundle"].return_value
    docs = [
        doc("CronJob", parent, "batch/v1"),
        doc("DaemonSet", "node-agent"),
        doc(name="web"),
        doc(name="api"),
        doc(name="orders"),
    ]
    claims = []
    if with_storage:
        args.update(claim_bindings=[], source_resources=[])
        for name in ("postgres", "redis"):
            sts, opts = stateful_case()
            sts["metadata"]["name"] = name
            docs.append(sts)
            claim = f"data-{name}-0"
            claims.append(dict(opts["planned"][1], namespace=ns, name=claim))
            args["source_resources"].extend(
                [dict(o, namespace=ns, name=n) for o, n in zip(opts["source_resources"], (name, claim))]
            )
            args["storage_mappings"].append(
                dict(opts["storage_mappings"][0], namespace=ns, sourceClaim=claim)
            )
            args["claim_bindings"].append(
                dict(opts["claim_bindings"][0], namespace=ns, statefulSet=name, sourceClaim=claim)
            )
    args["namespace_mappings"] = [dict(args["namespace_mappings"][0], sourceNamespace=ns, targetNamespace=ns)]
    for d in docs:
        d["metadata"]["namespace"] = ns
    resources = [dict(plan(d), treatment="MIGRATE") for d in docs] + claims
    cron = {k: resources[0][k] for k in ("kind", "name", "namespace", "apiVersion")}
    definition["workloads"] = [cron]
    image["workloads"] = [link for d in docs for link in collected(d)["workloads"]]
    if full_scope:
        configs = [
            dict(apiVersion="v1", kind="ConfigMap", metadata=dict(namespace=ns, name=f"settings-{i}"))
            for i in range(10)
        ]
        docs.extend(configs)
        resources.extend(dict(plan(d), dependency=True) for d in configs)
        resources.append(
            dict(
                apiVersion="v1",
                kind="Namespace",
                namespace=None,
                name=ns,
                dependency=True,
                treatment="RECREATE",
            )
        )
        resources.extend(
            dict(apiVersion="v1", kind="Secret", namespace=ns, name=n, dependency=True, treatment="RECREATE")
            for n in ("pull-access", "application")
        )
    raw = "\n---\n".join(json.dumps(d) for d in docs).encode()
    bundle["files"][0].update(
        contentBase64=base64.b64encode(raw).decode(),
        sha256=hashlib.sha256(raw).hexdigest(),
        gitBlob=hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
    )
    records = [
        dict(
            artifact_id=a["artifactId"],
            object_key=a["storage"]["key"],
            object_version="v1",
            sha256=a["storage"]["sha256"],
            size_bytes=a["storage"]["sizeBytes"],
        )
        for a in (definition, image)
    ]
    files = {definition["storage"]["key"]: bundle}
    for i in range(2):
        job = dict(cron, kind="Job", name=f"run-{i}")
        resources.append(dict(job, treatment="MIGRATE"))
        aid = f"ART-run-{i}"
        review = dict(
            parent=cron,
            decisionId=f"DEC-{i}",
            reviewedBy="engineer",
            reviewedAt="2026-12-21T01:00:00Z",
            parentDefinitionArtifactId=definition["artifactId"],
            imageArtifactIds=[image["artifactId"]],
            sourceAbsence="OPERATOR_CONFIRMED",
            parentOwnership="OPERATOR_ASSERTED",
            replayRequired=False,
            targetReady=False,
        )
        receipt = dict(
            schemaVersion=1,
            kind="HISTORICAL_JOB_REVIEW",
            artifactId=aid,
            review=deepcopy(review),
            resource=job,
            collectedParentObjects=deepcopy(records),
            **{k: export[k] for k in ("workspaceId", "migrationId", "sourceClusterId", "inventoryDigest")},
        )
        files[aid] = receipt
        export["artifacts"].append(
            dict(
                artifactId=aid,
                kind="LIVE_DEFINITION",
                source={"resource": job},
                workloads=[job],
                status="EXCLUDED_FROM_REPLAY",
                validation={"historicalReview": review},
                objectRole="HISTORICAL_REVIEW_RECEIPT",
                contentFormat="HISTORICAL_JOB_REVIEW",
                replayRequired=False,
                storage=dict(definition["storage"], key=aid, sha256=digest(receipt)),
            )
        )
    args["read_bundle"] = lambda pin: files[pin["key"]]
    args["workspace_artifacts"] = deepcopy(export["artifacts"])
    args["workspace_artifacts"][0]["validation"]["digest"] = image["source"]["digest"]
    draft["resources"] = resources
    ctx["scopeDigest"] = digest(draft)
    ctx["workspaceArtifactDigest"] = digest(
        sorted(
            [{k: a[k] for k in ("artifactId", "kind", "status", "storage")} for a in export["artifacts"]],
            key=lambda a: a["artifactId"],
        )
    )
    return args, files


def stage(args, result):
    report = result["report"]
    approved, tasks = admission_plan(result["package"], report["packageDigest"])
    ctx = dict(
        args["context"],
        sourcePreparation=dict(
            exportId=approved.binding.exportId,
            exportManifestDigest=approved.binding.exportManifestDigest,
            coverage=deepcopy(report["sourceCoverage"]),
            targetPreview=dict(report=report),
        ),
    )
    target = dict(clusterId=ctx["targetClusterId"])
    ctx.update(targetConfigurationDigest=digest(target))
    row = dict(
        status="COMPLETED",
        context=ctx,
        context_digest=digest(ctx),
        plan_id=approved.planId,
        migration_id=ctx["migrationId"],
        submitted_by="engineer",
        created_by="engineer",
        approved_by="architect",
        plan_digest=approved.plan_digest(),
        approved_plan_digest=approved.plan_digest(),
        prepared_plan=approved.model_dump(mode="json"),
    )
    migration = dict(
        migration_id=ctx["migrationId"],
        customer_id=ctx["customerId"],
        version=ctx["migrationVersion"],
        source_configuration=dict(sourceClusterId=ctx["sourceClusterId"]),
        target_configuration=target,
        target_platform=ctx["targetPlatform"],
        planning_draft=args["planning_draft"],
    )
    return row, migration, tasks


@pytest.mark.parametrize("platform", ["EKS", "GKE", "AKS", "OPENSHIFT", "SELF_MANAGED_KUBERNETES"])
def test_replay_across_targets_and_exact_claims(platform):
    args, _ = scenario() if platform == "EKS" else scenario("accounts", "ledger-close")
    args["context"].update(targetPlatform=platform, targetClusterId=f"CLU-{platform}")
    before = deepcopy(args["planning_draft"])
    result = prepare_target_package(**args)
    assert before == args["planning_draft"]
    coverage = result["report"]["sourceCoverage"]
    assert coverage["selectedResources"] == 11 and coverage["missingByKind"] == {"PersistentVolumeClaim": 2}
    assert len(coverage["historicalJobExclusions"]) == 2
    assert result["report"]["controllerManagedClaimCount"] == 2
    row, migration, tasks = stage(args, result)
    assert len(tasks) == 7 and all(d["kind"] != "Job" for d in tasks.values())
    scope = build_scope(row, migration, tasks)
    assert len(scope["claims"]) == 2 and len(scope["documents"]) == 7
    assert not any("/jobs/" in p for p in scope["paths"])
    assert any("/cronjobs/" in p for p in scope["paths"])
    for source in (row["context"]["sourcePreparation"]["coverage"], coverage):
        source["historicalJobExclusions"].pop()
    row["context_digest"] = digest(row["context"])
    with pytest.raises(PreparationError, match="STAGING_REPLAY_EVIDENCE_INVALID"):
        build_scope(row, migration, tasks)


@pytest.mark.parametrize(
    "change", ["tenant", "pin", "review", "parent", "type", "status", "absent", "receipt", "image"]
)
def test_invalid_exclusions_stay_blocked(change):
    args, files = scenario(with_storage=False)
    receipt = files["ART-run-0"]
    if change == "tenant":
        args["context"]["customerId"] = "CUS-other"
    if change == "pin":
        receipt["collectedParentObjects"][0]["object_version"] = "replaced"
    if change == "review":
        receipt["review"]["replayRequired"] = True
    if change == "parent":
        args["planning_draft"]["resources"][0]["treatment"] = "RETIRE"
    if change == "type":
        args["export"]["artifacts"][2]["objectRole"] = "COLLECTED_ARTIFACT"
    if change == "status":
        args["export"]["artifacts"][2]["status"] = "COLLECTED"
    if change == "absent":
        receipt["review"]["sourceAbsence"] = "UNKNOWN"
    if change == "receipt":
        receipt["workspaceId"] = "AWS-other"
    if change == "image":
        receipt["collectedParentObjects"].pop()
    args["context"]["scopeDigest"] = digest(args["planning_draft"])
    with pytest.raises(PreparationError, match="REVIEW_INVALID|EXPORT_"):
        prepare_target_package(**args)


def test_same_named_standalone_job_in_another_namespace_and_unbound_claim_are_required():
    args, _ = scenario()
    planned = args["planning_draft"]["resources"]
    planned += [dict(planned[-1], namespace="other"), dict(planned[-3], name="independent")]
    args["namespace_mappings"].append(
        dict(sourceNamespace="other", targetNamespace="other", status="REVIEWED")
    )
    args["context"]["scopeDigest"] = digest(args["planning_draft"])
    report = inspect_plain_export(
        args["export"], args["context"], args["workspace_artifacts"], planned, read_bundle=args["read_bundle"]
    )
    assert report["missingByKind"] == {"Job": 1, "PersistentVolumeClaim": 3}
    with pytest.raises(PreparationError, match="MANIFEST_SCOPE_INCOMPLETE"):
        prepare_target_package(**args)


def test_draft_reuse_requires_same_actor_inputs_and_active_draft():
    service = Mock()
    service.principal.user_id = "alice"
    context = {"scopeDigest": "original"}
    row = dict(
        created_by="alice", status="DRAFT", context=context, context_digest=digest(context), plan_digest=None
    )
    get = service.repo.db.execute.return_value.fetchone
    get.return_value = row
    assert plans.matching_draft(service, "MIG-x", context, None) == row
    assert plans.matching_draft(service, "MIG-x", {"scopeDigest": "changed"}, None) is None
    for change in (
        dict(status="CANCELLED"),
        dict(created_by="bob"),
        dict(status="SUBMITTED"),
        dict(plan_digest="stale"),
    ):
        get.return_value = dict(row, **change)
        assert plans.matching_draft(service, "MIG-x", context, None) is None


def test_guided_choices_and_draft_recheck_same_pinned_receipt(monkeypatch):
    from navigan.modules.migration_management import validation_choices as choices
    from navigan.modules.migration_management.artifact_workspace import canonical
    from navigan.shared.errors import ApiError
    from test_migration_validation_source_preparation_api import (
        scenario as with_storage,
        EXP,
        WS,
        BUCKET,
        KMS,
        OWNER,
    )

    service, migration, context, workspace, client, key, objects, export = with_storage(monkeypatch)
    args, files = scenario("orders", "prepare-invoices", with_storage=False)
    planned = args["planning_draft"]
    migration["planning_draft"] = planned
    context["scopeDigest"] = digest(planned)
    prefix = key.split("exports/")[0]
    live = args["workspace_artifacts"]
    for item in live:
        pin = item["storage"]
        old_key = pin["key"]
        pin["key"] = prefix + old_key
        if item["kind"] == "IMAGE":
            continue
        body = files[old_key]
        if item["status"] == "EXCLUDED_FROM_REPLAY":
            body["workspaceId"] = WS
            for record in body["collectedParentObjects"]:
                parent_pin = next(a["storage"] for a in live if a["artifactId"] == record["artifact_id"])
                record.update(
                    object_key=parent_pin["key"],
                    sha256=parent_pin["sha256"],
                    size_bytes=parent_pin["sizeBytes"],
                )
        raw = canonical(body)
        pin.update(sha256=hashlib.sha256(raw).hexdigest(), sizeBytes=len(raw))
        objects[pin["key"]] = ("v1", raw)
    workspace["artifacts"] = live
    export["artifacts"] = deepcopy(live)
    objects[key] = ("export-v1", canonical(export))
    context["workspaceArtifactDigest"] = digest(
        sorted(
            [{k: a[k] for k in ("artifactId", "kind", "status", "storage")} for a in live],
            key=lambda a: a["artifactId"],
        )
    )
    monkeypatch.setenv("MIGRATION_TARGET_PREPARATION_ENABLED", "true")
    monkeypatch.setattr(choices, "authorize", lambda *a: migration)
    monkeypatch.setattr(choices, "current_context", lambda *a: context)
    monkeypatch.setattr(choices, "read", lambda *a: workspace)
    monkeypatch.setattr(choices, "storage_configuration", lambda: (BUCKET, KMS, OWNER))
    monkeypatch.setattr(choices, "s3_client", lambda **kw: client)
    monkeypatch.setattr(choices, "target_registration", lambda *a: (None, {}))
    monkeypatch.setattr(choices, "deployment_policy", lambda *a: (None, []))
    monkeypatch.setattr(choices, "saved_export_ids", lambda *a: [EXP])
    service.repo.get_source_inventory.return_value = {
        "inventory": {"inventoryDigest": context["sourceInventoryDigest"]}
    }
    result = choices.get_choices(service, migration["migration_id"], WS)
    assert result["replaySummary"] == {"selected": 7, "excluded": 2, "eligible": 5}
    report = plans.source_preparation(service, migration, context, EXP, client=client)
    assert report["coverage"]["blockers"] == {}
    assert prefix not in json.dumps(report)
    objects[prefix + "ART-run-0"] = ("v1", b"{}")
    with pytest.raises(ApiError) as error:
        choices.get_choices(service, migration["migration_id"], WS)
    assert error.value.code == "VALIDATION_JOB_REVIEW_INVALID"
    with pytest.raises(ApiError):
        plans.source_preparation(service, migration, context, EXP, client=client)


def test_payment_shape_preserves_target_prerequisites_and_17_admission_tasks():
    args, _ = scenario(full_scope=True)
    result = prepare_target_package(**args)
    report = result["report"]
    coverage = report["sourceCoverage"]
    assert (
        coverage["selectedResources"],
        coverage["admissionShapeVerified"],
        coverage["targetPrerequisiteCount"],
    ) == (24, 17, 3)
    assert report["controllerManagedClaimCount"] == 2
    assert "TARGET_PREREQUISITES_REQUIRED" in report["blockers"]
    assert not report["targetReady"] and not report["executionReady"]
    row, migration, tasks = stage(args, result)
    assert len(tasks) == 17
    scope = build_scope(row, migration, tasks)
    assert len(scope["prerequisites"]) == 3
    assert len(scope["claims"]) == 2
    assert all(
        d["kind"] not in {"Job", "Secret", "Namespace", "PersistentVolumeClaim"} for d in tasks.values()
    )


def test_repeated_blocked_preview_returns_same_draft_without_writing(monkeypatch):
    service = Mock()
    service.principal.user_id = "engineer"
    migration = {"version": 4, "target_platform": "EKS"}
    context = {"preparationBlockers": ["SOURCE_PREPARATION_REVIEW_REQUIRED"], "scopeDigest": "scope"}
    monkeypatch.setattr(plans, "authorize", lambda *args, **kw: migration)
    monkeypatch.setattr(plans, "current_context", lambda *args: context)
    monkeypatch.setattr(plans, "prepare_draft_context", lambda *args, **kw: (context, None))
    monkeypatch.setattr(plans, "admission_target", lambda *args: False)
    row = dict(
        plan_id="VAL-old",
        migration_id="MIG-x",
        version=1,
        created_by="engineer",
        status="DRAFT",
        context=context,
        context_digest=digest(context),
        plan_digest=None,
        approved_plan_digest=None,
        submitted_by=None,
        approved_by=None,
    )
    service.repo.db.execute.return_value.fetchone.return_value = row
    response = plans.create(
        service,
        "MIG-x",
        dict(
            version=4,
            workspaceId="AWS-x",
            exportId="EXP-x",
            targetPreview={"retainSourceNamespaces": True, "images": [], "claimBindings": []},
        ),
    )
    assert response["planId"] == "VAL-old"
    assert all(call.args[0].startswith("SELECT") for call in service.repo.db.execute.call_args_list)
