
"""Provider-independent runtime validation contracts.

These contracts do not authorize execution or certify migration readiness.
All bindings must eventually be populated from trusted backend records.
"""

from datetime import datetime, timezone
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .models import Model
from .artifact_workspace import canonical


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

Identifier = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]+$",
    ),
]

Capability = Literal[
    "KUBERNETES_ADMISSION",
    "STORAGE",
    "SCHEDULING",
    "IDENTITY",
    "REGISTRY",
    "NETWORK",
    "INGRESS",
    "CONFIGURATION",
]

Outcome = Literal[
    "PASSED",
    "FAILED",
    "REMEDIATION_REQUIRED",
    "INCONCLUSIVE",
]


def aware_utc(value):
    if value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamps are required.")
    return value.astimezone(timezone.utc)


class ValidationBinding(Model):
    """Exact source, destination and artifact context."""

    platformInstanceId: Identifier
    customerId: Identifier
    environmentId: Identifier
    migrationId: Identifier
    migrationVersion: int = Field(gt=0)

    sourceClusterId: Identifier
    assessmentVersion: int = Field(gt=0)
    sourceInventoryDigest: Digest

    targetClusterId: Identifier
    targetPlatform: Literal[
        "EKS",
        "AKS",
        "GKE",
        "OPENSHIFT",
        "SELF_MANAGED_KUBERNETES",
        "ECS",
    ]
    targetIdentityDigest: Digest
    targetInventoryDigest: Digest

    workspaceId: Identifier
    exportId: Identifier
    exportManifestDigest: Digest

    scopeDigest: Digest
    mappingDigest: Digest
    renderedManifestDigest: Digest

    dataStrategy: Literal[
        "DATA_MIGRATION_HANDLED_SEPARATELY",
        "NO_PERSISTENT_DATA",
    ]


class ValidationTask(Model):
    taskId: Identifier
    capability: Capability

    # Digest of the exact server-generated task inputs.
    inputDigest: Digest

    validationMode: Literal[
        "ISOLATED",
        "TARGET_CONTEXT",
    ]

    required: Literal[True] = True


class ValidationPlan(Model):
    schemaVersion: Literal[1] = 1

    planId: Identifier
    version: int = Field(gt=0)

    binding: ValidationBinding
    executorRegistrationDigest: Digest | None = Field(default=None, exclude_if=lambda value: value is None)

    tasks: list[ValidationTask] = Field(
        min_length=1,
        max_length=2000,
    )

    createdAt: datetime
    validUntil: datetime

    @field_validator("createdAt", "validUntil")
    @classmethod
    def validate_time(cls, value):
        return aware_utc(value)

    @model_validator(mode="after")
    def validate_plan(self):
        if self.validUntil <= self.createdAt:
            raise ValueError("Plan validity window is invalid.")

        task_ids = [task.taskId for task in self.tasks]

        if len(task_ids) != len(set(task_ids)):
            raise ValueError("Validation task IDs must be unique.")

        return self

    def plan_digest(self):
        return sha256(
            canonical(self.model_dump(mode="json"))
        ).hexdigest()


class ValidationEvidence(Model):
    schemaVersion: Literal[1] = 1

    evidenceId: Identifier
    planId: Identifier
    planVersion: int = Field(gt=0)
    planDigest: Digest

    taskId: Identifier
    inputDigest: Digest
    capability: Capability

    runId: Identifier
    executorId: Identifier

    targetClusterId: Identifier
    targetIdentityDigest: Digest

    validationMode: Literal[
        "ISOLATED",
        "TARGET_CONTEXT",
    ]

    outcome: Outcome

    # Digest of a separate, sanitized evidence report.
    reportDigest: Digest

    observedAt: datetime
    expiresAt: datetime

    @field_validator("observedAt", "expiresAt")
    @classmethod
    def validate_time(cls, value):
        return aware_utc(value)

    @model_validator(mode="after")
    def validate_window(self):
        if self.expiresAt <= self.observedAt:
            raise ValueError("Evidence validity window is invalid.")
        return self


def evaluate_evidence(
    plan,
    evidence,
    *,
    current_binding,
    approved_plan_digest,
    expected_run_id,
    expected_executor_id,
    run_started_at,
    now,
):
    """Check evidence binding and freshness only.

    Caller must independently authenticate the executor and verify
    approval, stored report integrity and execution state.

    A matching record is not proof that a reported outcome is true.
    """

    def pending(reason):
        return {
            "status": "PENDING_EVIDENCE",
            "reason": reason,
        }

    now = aware_utc(now)
    run_started_at = aware_utc(run_started_at)

    if current_binding != plan.binding:
        return pending("VALIDATION_BINDING_CHANGED")

    digest = plan.plan_digest()

    if approved_plan_digest != digest:
        return pending("VALIDATION_APPROVAL_CHANGED")

    if not plan.createdAt <= run_started_at <= now < plan.validUntil:
        return pending("VALIDATION_PLAN_NOT_CURRENT")

    if (
        evidence.planId != plan.planId
        or evidence.planVersion != plan.version
        or evidence.planDigest != digest
    ):
        return pending("VALIDATION_PLAN_MISMATCH")

    task = next(
        (t for t in plan.tasks if t.taskId == evidence.taskId),
        None,
    )

    if task is None:
        return pending("VALIDATION_TASK_NOT_FOUND")

    if (
        evidence.capability != task.capability
        or evidence.inputDigest != task.inputDigest
        or evidence.validationMode != task.validationMode
    ):
        return pending("VALIDATION_TASK_MISMATCH")

    if (
        evidence.targetClusterId != plan.binding.targetClusterId
        or evidence.targetIdentityDigest
        != plan.binding.targetIdentityDigest
    ):
        return pending("VALIDATION_TARGET_MISMATCH")

    if (
        evidence.runId != expected_run_id
        or evidence.executorId != expected_executor_id
    ):
        return pending("VALIDATION_EXECUTION_MISMATCH")

    if not run_started_at <= evidence.observedAt <= now:
        return pending("VALIDATION_OBSERVATION_TIME_INVALID")

    if (
        evidence.expiresAt <= now
        or evidence.expiresAt > plan.validUntil
    ):
        return pending("VALIDATION_EVIDENCE_NOT_CURRENT")

    return {
        "status": "EVIDENCE_MATCHED",
        "outcome": evidence.outcome,
        "capability": evidence.capability,
        "validationMode": evidence.validationMode,
        "reportDigest": evidence.reportDigest,
    }
