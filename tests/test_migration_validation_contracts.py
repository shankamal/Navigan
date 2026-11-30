
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from navigan.modules.migration_management.validation_contracts import (
    ValidationBinding,
    ValidationTask,
    ValidationPlan,
    ValidationEvidence,
    evaluate_evidence,
)


NOW = datetime(2026, 11, 27, 8, tzinfo=timezone.utc)
START = NOW - timedelta(minutes=10)

A = "a" * 64
B = "b" * 64


def binding(**overrides):
    values = dict(
        platformInstanceId="DEV",
        customerId="CUS-test",
        environmentId="ENV-test",
        migrationId="MIG-test",
        migrationVersion=1,
        sourceClusterId="SRC-test",
        assessmentVersion=1,
        sourceInventoryDigest=A,
        targetClusterId="CLU-test",
        targetPlatform="EKS",
        targetIdentityDigest=A,
        targetInventoryDigest=A,
        workspaceId="AWS-test",
        exportId="EXP-test",
        exportManifestDigest=A,
        scopeDigest=A,
        mappingDigest=A,
        renderedManifestDigest=A,
        dataStrategy="DATA_MIGRATION_HANDLED_SEPARATELY",
    )
    return ValidationBinding(**{**values, **overrides})


def plan(**overrides):
    values = dict(
        planId="VAL-test",
        version=1,
        binding=binding(),
        tasks=[
            ValidationTask(
                taskId="storage",
                capability="STORAGE",
                inputDigest=A,
                validationMode="ISOLATED",
            )
        ],
        createdAt=NOW - timedelta(hours=1),
        validUntil=NOW + timedelta(hours=1),
    )
    return ValidationPlan(**{**values, **overrides})


def evidence(p, **overrides):
    values = dict(
        evidenceId="EVD-test",
        planId=p.planId,
        planVersion=p.version,
        planDigest=p.plan_digest(),
        taskId="storage",
        inputDigest=A,
        capability="STORAGE",
        runId="RUN-test",
        executorId="EXEC-test",
        targetClusterId=p.binding.targetClusterId,
        targetIdentityDigest=A,
        validationMode="ISOLATED",
        outcome="PASSED",
        reportDigest=B,
        observedAt=NOW,
        expiresAt=NOW + timedelta(minutes=30),
    )
    return ValidationEvidence(**{**values, **overrides})


def evaluate(p, e, **overrides):
    values = dict(
        current_binding=p.binding,
        approved_plan_digest=p.plan_digest(),
        expected_run_id="RUN-test",
        expected_executor_id="EXEC-test",
        run_started_at=START,
        now=NOW,
    )
    return evaluate_evidence(
        p, e, **{**values, **overrides}
    )


def test_digest_is_deterministic():
    assert plan().plan_digest() == plan().plan_digest()


@pytest.mark.parametrize("field,value", [
    ("scopeDigest", B),
    ("mappingDigest", B),
    ("renderedManifestDigest", B),
    ("exportManifestDigest", B),
    ("sourceInventoryDigest", B),
    ("targetInventoryDigest", B),
    ("targetIdentityDigest", B),
    ("targetClusterId", "CLU-other"),
    ("customerId", "CUS-other"),
    ("migrationVersion", 2),
    ("platformInstanceId", "PROD"),
])
def test_binding_changes_invalidate_plan(field, value):
    original = plan()
    changed = binding(**{field: value})

    assert original.plan_digest() != plan(
        binding=changed
    ).plan_digest()

    assert evaluate(
        original,
        evidence(original),
        current_binding=changed,
    )["status"] == "PENDING_EVIDENCE"


@pytest.mark.parametrize("field,value", [
    ("planId", "VAL-other"),
    ("planVersion", 2),
    ("planDigest", B),
    ("taskId", "other"),
    ("inputDigest", B),
    ("capability", "REGISTRY"),
    ("runId", "RUN-other"),
    ("executorId", "EXEC-other"),
    ("targetClusterId", "CLU-other"),
    ("targetIdentityDigest", B),
    ("validationMode", "TARGET_CONTEXT"),
])
def test_mismatched_evidence_is_rejected(field, value):
    p = plan()

    assert evaluate(
        p, evidence(p, **{field: value})
    )["status"] == "PENDING_EVIDENCE"


def test_approval_digest_must_match():
    p = plan()

    assert evaluate(
        p,
        evidence(p),
        approved_plan_digest=B,
    )["status"] == "PENDING_EVIDENCE"


def test_valid_evidence_matches_without_certifying_readiness():
    p = plan()
    result = evaluate(p, evidence(p))

    assert result["status"] == "EVIDENCE_MATCHED"
    assert result["outcome"] == "PASSED"
    assert result["validationMode"] == "ISOLATED"
    assert "executionReady" not in result


@pytest.mark.parametrize("outcome", [
    "FAILED", "REMEDIATION_REQUIRED", "INCONCLUSIVE"
])
def test_nonpassing_results_are_preserved(outcome):
    p = plan()
    result = evaluate(p, evidence(p, outcome=outcome))

    assert result["status"] == "EVIDENCE_MATCHED"
    assert result["outcome"] == outcome


def test_expired_evidence_is_pending():
    p = plan()

    e = evidence(
        p,
        observedAt=START,
        expiresAt=NOW - timedelta(minutes=1),
    )

    assert evaluate(p, e)["status"] == "PENDING_EVIDENCE"


def test_pre_run_observation_is_rejected():
    p = plan()

    e = evidence(
        p,
        observedAt=START - timedelta(minutes=1),
    )

    assert evaluate(p, e)["status"] == "PENDING_EVIDENCE"


def test_future_observation_is_rejected():
    p = plan()

    e = evidence(
        p,
        observedAt=NOW + timedelta(minutes=1),
    )

    assert evaluate(p, e)["status"] == "PENDING_EVIDENCE"


def test_evidence_cannot_outlive_plan():
    p = plan()

    e = evidence(
        p,
        expiresAt=p.validUntil + timedelta(minutes=1),
    )

    assert evaluate(p, e)["status"] == "PENDING_EVIDENCE"


def test_expired_plan_is_pending():
    p = plan()

    assert evaluate(
        p,
        evidence(p),
        now=p.validUntil,
    )["status"] == "PENDING_EVIDENCE"


def test_duplicate_task_ids_are_rejected():
    tasks = plan().tasks

    with pytest.raises(ValidationError):
        plan(tasks=tasks + tasks)


def test_empty_plan_is_rejected():
    with pytest.raises(ValidationError):
        plan(tasks=[])


def test_naive_timestamp_is_rejected():
    with pytest.raises(ValidationError):
        plan(createdAt=NOW.replace(tzinfo=None))


@pytest.mark.parametrize("strategy", [
    "BACKUP_RESTORE",
    "REPLICATION",
    "UNDECIDED",
])
def test_out_of_scope_data_strategies_rejected(strategy):
    with pytest.raises(ValidationError):
        binding(dataStrategy=strategy)


def test_unknown_fields_rejected():
    with pytest.raises(ValidationError):
        binding(credential="not-allowed")
