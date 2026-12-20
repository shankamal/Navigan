"use client";

import { useState } from "react";
import { Facts, type MigrationView } from "./migration-views";
import { MigrationActions } from "./migration-actions";
import nav from "./migration-navigation.module.css";
import { runtimeConfig } from "@/shared/config/runtime-config";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Clock3,
  ClipboardCheck,
  Play,
  ShieldCheck,
} from "lucide-react";
import { z } from "zod";
import {
  apiClient,
  normalizeApiError,
  parseResponse,
  writeHeaders,
} from "@/shared/api/client";
import styles from "./source-migration-workspace.module.css";
import flow from "./migration-experience.module.css";
import admission from "./migration-admission.module.css";

const targetPreviewSchema = z.discriminatedUnion("status", [
  z.object({
    status: z.literal("OFFLINE_TARGET_PACKAGE_BLOCKED"),
    reason: z.string(),
  }),
  z.object({
    status: z.literal("OFFLINE_TARGET_PACKAGE_SNAPSHOT"),
    report: z.object({
      renderedResourceCount: z.number(),
      controllerManagedClaimCount: z.number(),
      controllerManagedClaims: z
        .array(
          z.object({
            namespace: z.string(),
            name: z.string(),
          }),
        )
        .optional(),
      publicationRequestCount: z.number(),
      blockers: z.array(z.string()),
      executionReady: z.literal(false),
      targetReady: z.literal(false),
      targetResources: z.object({ counts: z.record(z.string(), z.number()) }),
    }),
  }),
]);
const sourceCoverageSchema = z.object({
  exportId: z.string(),
  status: z.literal("SOURCE_COVERAGE_SNAPSHOT"),
  targetPreview: targetPreviewSchema.optional(),
  coverage: z.object({
    selectedResources: z.number(),
    admissionShapeVerified: z.number(),
    targetPrerequisiteCount: z.number(),
    missingByKind: z.record(z.string(), z.number()),
    resourceFindings: z.array(
      z.object({
        apiVersion: z.string(),
        kind: z.string(),
        namespace: z.string().nullable(),
        name: z.string(),
        preparationStatus: z.string(),
        blockers: z.array(z.string()),
      }),
    ),
    blockers: z.record(z.string(), z.number()),
    targetReady: z.literal(false),
  }),
});
const stagingIdentity = z.object({
  apiVersion: z.string(),
  kind: z.string(),
  namespace: z.string(),
  name: z.string(),
});
const historicalVerificationSchema = z.object({
  eligible: z.boolean(),
  latest: z
    .object({
      jobId: z.string(),
      status: z.enum(["QUEUED", "RUNNING", "PASSED", "FAILED"]),
      requestedAt: z.string(),
      expiresAt: z.string(),
      observedAt: z.string().nullable(),
      reportDigest: z.string().nullable(),
      report: z
        .object({
          status: z.string(),
          resources: z.array(stagingIdentity.extend({ status: z.string() })),
          controllerManagedClaims: z.array(
            stagingIdentity.extend({ status: z.string() }),
          ),
        })
        .nullable(),
    })
    .nullable(),
});
const stagingSchema = z.object({
  stageId: z.string(),
  stageDigest: z.string(),
  version: z.number().int().positive(),
  status: z.string(),
  expiresAt: z.string(),
  targetEvidenceReference: z.string(),
  submittedBy: z.string(),
  approvedBy: z.string().nullable(),
  expectedResources: z.number(),
  nextAction: z.enum(["approve", "execute"]).optional(),
  canCancel: z.boolean(),
  canVerify: z.boolean().optional(),
  verification: historicalVerificationSchema.optional(),
  receipts: z.array(
    z.object({
      taskId: z.string(),
      resource: stagingIdentity,
      status: z.enum(["INTENT", "CREATED"]),
      uid: z.string().nullable(),
    }),
  ),
  runtimeReport: z
    .object({
      status: z.string(),
      healthScope: z.string(),
      controllerManagedClaims: z.array(
        stagingIdentity.extend({ status: z.string() }),
      ),
      resources: z.array(stagingIdentity.extend({ status: z.string() })),
      applicationFunctionalHealth: z.string(),
      dataMigration: z.string(),
      trafficCutover: z.string(),
    })
    .nullable(),
});
const planSchema = z.object({
  planId: z.string(),
  migrationId: z.string(),
  version: z.number().int().positive(),
  status: z.string(),
  executionReady: z.literal(false),
  planDigest: z.string().nullish(),
  submittedBy: z.string().nullish(),
  admissionAction: z.enum(["submit", "approve", "execute"]).optional(),
  stagingPreflightAvailable: z.boolean().optional(),
  stagingExecutionAvailable: z.boolean().optional(),
  stagingCanSubmit: z.boolean().optional(),
  stagingPreflight: z
    .object({
      jobId: z.string(),
      status: z.string(),
      expiresAt: z.string(),
    })
    .optional(),
  stagingReadiness: z
    .object({
      status: z.string(),
      blockers: z.array(z.string()),
      executionReady: z.literal(false),
    })
    .optional(),
  stagingExecution: stagingSchema.nullish(),
  admissionReadiness: z
    .object({
      planExpiresAt: z.string().nullable(),
      targetEvidenceExpiresAt: z.string().nullable(),
      blocker: z.string().nullable(),
    })
    .optional(),
  validationRun: z
    .object({
      status: z.string(),
      admissionFindings: z.array(
        z.object({
          taskId: z.string(),
          resource: z.object({
            apiVersion: z.string(),
            kind: z.string(),
            namespace: z.string(),
            name: z.string(),
          }),
          outcome: z.enum(["PASSED", "REMEDIATION_REQUIRED"]),
          reason: z.string().nullable(),
          placement: z
            .object({
              scheduling: z
                .enum([
                  "CANDIDATE_NODES_OBSERVED",
                  "NO_CANDIDATE_NODES_OBSERVED",
                  "PENDING_EVIDENCE",
                ])
                .optional(),
              storage: z
                .enum(["CLASS_AND_DRIVER_OBSERVED", "PENDING_EVIDENCE"])
                .optional(),
            })
            .optional(),
          namespacePolicy: z
            .object({
              status: z.enum([
                "POLICIES_OBSERVED",
                "NO_POLICIES_OBSERVED",
                "UNAVAILABLE",
              ]),
              resourceQuotas: z.number().int().nonnegative().optional(),
              limitRanges: z.number().int().nonnegative().optional(),
            })
            .optional(),
        }),
      ),
    })
    .optional(),
  context: z.object({
    migrationVersion: z.number(),
    targetClusterId: z.string(),
    workspaceId: z.string(),
    preparationBlockers: z.array(z.string()),
    admissionPreparationBlocker: z.string().optional(),
    sourcePreparation: sourceCoverageSchema.optional(),
  }),
});
const plansSchema = z.object({
  migrationId: z.string(),
  items: z.array(planSchema),
});
const workspacesSchema = z.object({
  workspaces: z.array(
    z.object({
      workspaceId: z.string(),
      stale: z.boolean(),
      namespaces: z.array(z.string()),
    }),
  ),
});

const choicesSchema = z.object({
  exports: z.array(
    z.object({ exportId: z.string(), createdAt: z.string().nullable() }),
  ),
  selectedExportId: z.string().nullable(),
  repositories: z.array(z.string()),
  images: z.array(
    z.object({
      sourceImage: z.string(),
      suggestedRepository: z.string().nullable(),
    }),
  ),
  claimCandidates: z.array(
    z.object({
      namespace: z.string(),
      statefulSet: z.string(),
      template: z.string(),
      sourceClaim: z.string(),
      ordinal: z.number(),
      requestedStorage: z.string(),
    }),
  ),
});

const previewNextActions: Record<string, string> = {
  PUBLICATION_EXPORT_BINDING_MISMATCH:
    "Verify that the source export belongs to the selected workspace and scope, then create a new draft.",
  TARGET_IMAGE_MAPPING_REQUIRED:
    "Select a destination repository for each collected image.",
  REVIEWED_STORAGE_MAPPING_REQUIRED:
    "Confirm the target storage mapping for each selected claim.",
};

const admissionNextActions: Record<string, string> = {
  EKS_VALIDATION_HTTP_403: "Review validator RBAC and target admission policy.",
  EKS_VALIDATION_HTTP_404: "Verify the target namespace and API resource.",
  EKS_VALIDATION_HTTP_409: "Review conflicts with existing target resources.",
  EKS_VALIDATION_HTTP_422:
    "Review the rendered definition against the target schema and admission policy.",
};

const admissionActionLabels = {
  submit: "Submit admission plan",
  approve: "Approve admission plan",
  execute: "Run admission dry-run",
};

const admissionBlockers: Record<string, string> = {
  VALIDATION_CONTEXT_CHANGED:
    "This plan belongs to an earlier migration version or a different target. Prepare a new draft for the current scope.",
  VALIDATION_TARGET_EVIDENCE_CHANGED:
    "The saved assessment changed. Create a new draft against the current target evidence.",
  VALIDATION_TARGET_STALE:
    "Target evidence expired or is unavailable. Assess the target, then create a new draft.",
  VALIDATION_PLAN_EXPIRED:
    "The sealed plan expired. Create and submit a new draft.",
  VALIDATION_EXECUTOR_EVIDENCE_STALE:
    "The target validator readiness check or heartbeat expired. Verify the worker before continuing.",
  VALIDATION_EXECUTOR_NOT_REGISTERED:
    "No validator is registered for this target.",
  VALIDATION_EXECUTOR_NOT_ENABLED:
    "The registered target validator is not enabled.",
  VALIDATION_EXECUTOR_UNAVAILABLE:
    "An authorized target validator is unavailable. Check the target registration.",
  VALIDATION_EXECUTOR_REGISTRATION_CHANGED:
    "The target validator registration changed. Review the registration and create a new draft.",
};

function evidenceDeadline(value: string | null | undefined) {
  if (!value) return "Unavailable";
  const deadline = new Date(value);
  if (Number.isNaN(deadline.getTime())) return "Unavailable";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(deadline);
}

const admissionResultStatuses = [
  "QUEUED",
  "COMPLETED",
  "FAILED",
  "CLEANUP_REQUIRED",
];

const schedulingMessages = {
  CANDIDATE_NODES_OBSERVED:
    "Observed nodes match the request floor, selectors and hard taints. Free capacity and actual placement remain unverified.",
  NO_CANDIDATE_NODES_OBSERVED:
    "No observed node matches the request floor, selectors and hard taints. Review requests and placement constraints.",
  PENDING_EVIDENCE:
    "Refresh target node inventory and review the rendered workload’s resource requests and placement constraints.",
};

const storageMessages = {
  CLASS_AND_DRIVER_OBSERVED:
    "The target StorageClass and CSI driver were observed. Provisioning and mounting remain unverified.",
  PENDING_EVIDENCE:
    "Review the target StorageClass mapping, CSI inventory and claim requirements.",
};

function AdmissionResults({
  run,
}: {
  run: z.infer<typeof planSchema>["validationRun"];
}) {
  if (run?.status === "STALE") {
    return <p>The assessment context has changed. Prepare a current plan.</p>;
  }
  if (run?.status === "FAILED") {
    return (
      <p>
        Admission validation stopped before recording a complete result. Review
        the validator status and prepare a current plan to retry.
      </p>
    );
  }
  if (run?.status === "QUEUED" || run?.status === "RUNNING") {
    return <p>Admission validation is {run.status.toLowerCase()}.</p>;
  }
  if (!run?.admissionFindings.length) {
    return <p>No current admission results are available.</p>;
  }
  const namespaceFindings = new Map(
    run.admissionFindings
      .filter((finding) => finding.namespacePolicy)
      .map((finding) => [finding.resource.namespace, finding.namespacePolicy]),
  );
  return (
    <>
      <p>Admission dry-run results for the selected target</p>
      <Facts
        entries={[
          ["Tasks reported", run.admissionFindings.length],
          [
            "Passed",
            run.admissionFindings.filter((r) => r.outcome === "PASSED").length,
          ],
          [
            "Remediation required",
            run.admissionFindings.filter(
              (r) => r.outcome === "REMEDIATION_REQUIRED",
            ).length,
          ],
        ]}
      />
      <ul>
        {run.admissionFindings.map(
          ({ taskId, resource, outcome, reason, placement }) => (
            <li key={taskId}>
              {resource.kind} {resource.namespace}/{resource.name} ·{" "}
              {outcome === "PASSED"
                ? "Admission passed"
                : (admissionNextActions[reason ?? ""] ??
                  "Review the target admission result.")}
              <small>
                {" "}
                · {resource.apiVersion} · {taskId}
              </small>
              {placement?.scheduling && (
                <p>{schedulingMessages[placement.scheduling]}</p>
              )}
              {placement?.storage && (
                <p>{storageMessages[placement.storage]}</p>
              )}
            </li>
          ),
        )}
      </ul>
      {Array.from(namespaceFindings, ([namespace, policy]) => (
        <p key={namespace}>
          {namespace} ·{" "}
          {policy?.status === "UNAVAILABLE"
            ? "Quota and limit range evidence unavailable. Review validator access and refresh."
            : policy?.status === "NO_POLICIES_OBSERVED"
              ? "No ResourceQuota or LimitRange objects observed."
              : `${policy?.resourceQuotas} ResourceQuota and ${policy?.limitRanges} LimitRange objects observed. Review remaining quota for the selected workloads.`}
        </p>
      ))}
    </>
  );
}

export function RuntimeValidationPanel({
  migrationId,
  version,
  targetId,
  canEdit,
  actorKey,
  sessionExport,
  assessmentReady,
  storageReviewPending,
  canApprove = false,
  migrationName,
  targetName = targetId,
  namespaces = [],
  workloadCount,
  claimCount,
  embedded = false,
  view,
  onView,
  onBusy,
}: {
  migrationId: string;
  version: number;
  targetId: string;
  canEdit: boolean;
  actorKey: string;
  assessmentReady: boolean;
  storageReviewPending: number;
  canApprove?: boolean;
  migrationName?: string;
  targetName?: string;
  namespaces?: string[];
  workloadCount?: number;
  claimCount?: number;
  embedded?: boolean;
  view?: MigrationView;
  onView?: (view: MigrationView) => void;
  onBusy?: (busy: boolean) => void;
  sessionExport?: { workspaceId: string; exportId: string };
}) {
  const enabled = runtimeConfig().migrationTargetPreparation === true;
  const base = `/migrations/${migrationId}`;
  const cache = useQueryClient();
  const key = [
    "migration-runtime-validation",
    actorKey,
    migrationId,
    version,
    targetId,
  ];
  const [workspaceSelection, setWorkspace] = useState(
    sessionExport?.workspaceId ?? "",
  );
  const [reviewedPlanId, setReviewedPlanId] = useState("");
  const [exportId, setExportId] = useState(sessionExport?.exportId ?? "");
  const [step, setStep] = useState(0);
  const [imageOverrides, setImageOverrides] = useState<Record<string, string>>(
    {},
  );
  const [imageRows, setImageRows] = useState<
    { sourceImage: string; targetRepository: string }[]
  >([]);
  const [claimRows, setClaimRows] = useState<
    {
      namespace: string;
      statefulSet: string;
      template: string;
      sourceClaim: string;
      ordinal: string;
    }[]
  >([]);
  const exportValid =
    !exportId.trim() || /^EXP-[a-f0-9]{32}$/.test(exportId.trim());
  const claimsValid =
    claimRows.every(
      (row) =>
        row.namespace.trim() &&
        row.statefulSet.trim() &&
        row.template.trim() &&
        row.sourceClaim.trim() &&
        /^\d+$/.test(row.ordinal) &&
        Number(row.ordinal) <= 2147483647,
    ) &&
    new Set(
      claimRows.map(
        (row) => row.namespace.trim() + "/" + row.sourceClaim.trim(),
      ),
    ).size === claimRows.length;

  function clearMappings() {
    setImageOverrides({});
    setImageRows([]);
    setClaimRows([]);
  }

  function chooseExport(value: string) {
    setExportId(value);
    clearMappings();
  }
  const [busy, setPending] = useState(false);
  function setBusy(value: boolean) {
    setPending(value);
    onBusy?.(value);
  }
  const showPlan = !view || view === "plan";
  const showPackage = !view || view === "package";
  const showHistory = !view || view === "history";
  const showRun =
    !view ||
    view === "results" ||
    view === "staging" ||
    view === "receipts" ||
    view === "verification";
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState<{
    planId: string;
    message: string;
    correlationId?: string;
  }>();
  const architectReview = canApprove && !canEdit;
  const plans = useQuery({
    queryKey: key,
    enabled: enabled && !!actorKey,
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.items.some(
        (plan) =>
          plan.context.migrationVersion === version &&
          plan.context.targetClusterId === targetId &&
          ["SUBMITTED", "APPROVED", "QUEUED"].includes(plan.status),
      )
        ? 15_000
        : false,
    queryFn: async () =>
      parseResponse(
        plansSchema,
        (await apiClient.get(`${base}/validation-plans`)).data,
      ),
  });
  const currentPlan = plans.data?.items.find(
    (plan) =>
      plan.context.migrationVersion === version &&
      plan.context.targetClusterId === targetId &&
      !["CANCELLED", "CANCELED"].includes(plan.status),
  );
  const history =
    plans.data?.items.filter((plan) => plan.planId !== currentPlan?.planId) ??
    [];
  const currentRunPlanId =
    currentPlan && admissionResultStatuses.includes(currentPlan.status)
      ? currentPlan.planId
      : undefined;
  const resultPlanId =
    (showHistory &&
      history.some((item) => item.planId === reviewedPlanId) &&
      reviewedPlanId) ||
    currentRunPlanId;
  const planDetail = useQuery({
    queryKey: [...key, "run", resultPlanId],
    enabled: enabled && !!actorKey && !!resultPlanId,
    refetchInterval: (query) =>
      (currentPlan?.status === "QUEUED" && resultPlanId === currentRunPlanId) ||
      ["QUEUED", "RUNNING"].includes(
        query.state.data?.stagingExecution?.verification?.latest?.status ?? "",
      )
        ? 5_000
        : false,
    retry: false,
    queryFn: async () =>
      parseResponse(
        planSchema,
        (await apiClient.get(`${base}/validation-plans/${resultPlanId}`)).data,
      ),
  });
  const workspaces = useQuery({
    queryKey: [...key, "workspaces"],
    enabled: enabled && canEdit && !!actorKey,
    retry: false,
    queryFn: async () =>
      parseResponse(
        workspacesSchema,
        (await apiClient.get(`${base}/artifact-workspaces`)).data,
      ),
  });
  const choices = workspaces.data?.workspaces.filter((w) => !w.stale) ?? [];
  const workspace =
    workspaceSelection || (choices.length === 1 ? choices[0].workspaceId : "");
  const savedChoices = useQuery({
    queryKey: [...key, "preparation-choices", workspace, exportId.trim()],
    enabled:
      enabled &&
      canEdit &&
      assessmentReady &&
      !!actorKey &&
      !!workspace &&
      exportValid,
    retry: false,
    queryFn: async () =>
      parseResponse(
        choicesSchema,
        (
          await apiClient.get(base + "/validation-plans", {
            params: {
              workspaceId: workspace,
              exportId: exportId.trim() || undefined,
            },
          })
        ).data,
      ),
  });
  const available = savedChoices.data;
  const selectedExportId = exportId.trim() || available?.selectedExportId || "";
  const choicesError = savedChoices.isError
    ? normalizeApiError(savedChoices.error)
    : null;
  const manualFallback =
    !!exportId.trim() &&
    available === undefined &&
    ["INVALID_RESPONSE", "VALIDATION_CHOICES_TIMEOUT"].includes(
      choicesError?.code ?? "",
    );
  const guidedChoices =
    available?.selectedExportId === selectedExportId ? available : undefined;
  const resolvedImages = guidedChoices
    ? guidedChoices.images.map(({ sourceImage, suggestedRepository }) => ({
        sourceImage,
        targetRepository:
          imageOverrides[sourceImage] ?? suggestedRepository ?? "",
      }))
    : imageRows;
  const imagesValid =
    (guidedChoices !== undefined || manualFallback) &&
    resolvedImages.every(
      (row) =>
        row.sourceImage.trim() &&
        row.targetRepository.trim() &&
        (!guidedChoices ||
          guidedChoices.repositories.includes(row.targetRepository)),
    ) &&
    new Set(resolvedImages.map((row) => row.sourceImage.trim())).size ===
      resolvedImages.length;
  const canCreatePreview =
    !!selectedExportId &&
    exportValid &&
    imagesValid &&
    claimsValid &&
    !savedChoices.isFetching &&
    storageReviewPending === 0;
  async function createDraft(preview: boolean) {
    if (
      !enabled ||
      !canEdit ||
      !assessmentReady ||
      busy ||
      !exportValid ||
      (preview && !canCreatePreview) ||
      !choices.some((w) => w.workspaceId === workspace)
    )
      return;
    setBusy(true);
    setError("");
    try {
      parseResponse(
        planSchema,
        (
          await apiClient.post(
            `${base}/validation-plans`,
            {
              version,
              workspaceId: workspace,
              ...(selectedExportId ? { exportId: selectedExportId } : {}),
              ...(preview
                ? {
                    targetPreview: {
                      retainSourceNamespaces: true,
                      images: resolvedImages.map((r) => ({
                        sourceImage: r.sourceImage.trim(),
                        targetRepository: r.targetRepository.trim(),
                      })),
                      claimBindings: claimRows.map((r) => ({
                        namespace: r.namespace.trim(),
                        statefulSet: r.statefulSet.trim(),
                        template: r.template.trim(),
                        sourceClaim: r.sourceClaim.trim(),
                        ordinal: Number(r.ordinal),
                      })),
                    },
                  }
                : {}),
            },
            { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
          )
        ).data,
      );
      await cache.invalidateQueries({ queryKey: key });
      onView?.("plan");
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setBusy(false);
    }
  }
  async function changePlan(
    plan: z.infer<typeof planSchema>,
    action:
      NonNullable<z.infer<typeof planSchema>["admissionAction"]> | "cancel",
  ) {
    if (
      !enabled ||
      busy ||
      plan.planId !== currentPlan?.planId ||
      (action === "cancel"
        ? !canEdit || plan.status !== "DRAFT"
        : plan.admissionAction !== action || !plan.planDigest)
    )
      return;
    setBusy(true);
    setActionError(undefined);
    try {
      parseResponse(
        planSchema,
        (
          await apiClient.post(
            `${base}/validation-plans/${plan.planId}/${action}`,
            {
              version: plan.version,
              reason:
                action === "cancel"
                  ? "Cancel runtime validation draft"
                  : admissionActionLabels[action],
              ...(action === "cancel" ? {} : { planDigest: plan.planDigest }),
            },
            {
              headers: writeHeaders({
                key: crypto.randomUUID(),
                version: plan.version,
              }),
            },
          )
        ).data,
      );
      if (action === "execute") {
        setReviewedPlanId("");
        onView?.("results");
      }
      await cache.invalidateQueries({ queryKey: key });
    } catch (e) {
      const failure = normalizeApiError(e);
      setActionError({
        planId: plan.planId,
        message: admissionBlockers[failure.code] ?? failure.message,
        correlationId: failure.correlationId,
      });
      await cache.invalidateQueries({ queryKey: key });
    } finally {
      setBusy(false);
    }
  }
  async function changeStage(
    detail: z.infer<typeof planSchema>,
    action:
      "preflight" | "submit" | "approve" | "execute" | "cancel" | "verify",
  ) {
    if (
      busy ||
      !detail.planDigest ||
      (action !== "verify" && detail.planId !== currentPlan?.planId)
    )
      return;
    const stage = detail.stagingExecution;
    const isAdmission = action === "preflight" || action === "submit";
    if (
      action === "preflight" &&
      (!canEdit || !detail.stagingPreflightAvailable)
    )
      return;
    if (action === "submit" && !detail.stagingCanSubmit) return;
    if (action === "verify" && (!canEdit || !stage?.canVerify)) return;
    if (
      !isAdmission &&
      action !== "verify" &&
      (!stage ||
        (action === "cancel" ? !stage.canCancel : stage.nextAction !== action))
    )
      return;
    const writeVersion = isAdmission ? detail.version : stage!.version;
    setBusy(true);
    setActionError(undefined);
    try {
      await apiClient.post(
        `${base}/validation-plans/${detail.planId}/staging-${action}`,
        {
          version: writeVersion,
          planDigest: isAdmission ? detail.planDigest : stage!.stageDigest,
          reason: `Workload staging: ${action}`,
        },
        {
          headers: writeHeaders({
            key: crypto.randomUUID(),
            version: writeVersion,
          }),
        },
      );
      await cache.invalidateQueries({ queryKey: key });
    } catch (e) {
      const failure = normalizeApiError(e);
      setActionError({
        planId: detail.planId,
        message: failure.message,
        correlationId: failure.correlationId,
      });
      await cache.invalidateQueries({ queryKey: key });
    } finally {
      setBusy(false);
    }
  }
  function renderStaging(detail: z.infer<typeof planSchema>, current: boolean) {
    if (!detail.stagingPreflightAvailable || detail.status !== "COMPLETED")
      return null;
    const preflight = detail.stagingPreflight;
    const stage = detail.stagingExecution;
    const verification = stage?.verification;
    const latest = verification?.latest;
    const receipts = stage?.receipts ?? [];
    const full = !view || !current;
    const staging = full || view === "staging";
    const original = full || view === "receipts";
    const observe = full || view === "verification";
    const created = receipts.filter((r) => r.status === "CREATED").length;
    return (
      <section aria-label="Workload staging" className={admission.evidence}>
        <h4>
          {staging
            ? "Workload staging"
            : observe
              ? "Runtime verification"
              : "Original staging record"}
        </h4>
        {!stage && !staging && (
          <p>No staging record is available for this plan.</p>
        )}
        {staging && (
          <>
            <p>
              Admission dry-run does not deploy workloads. Staging requires
              separately verified prerequisites and approval.
            </p>
            <p>
              Preflight: {preflight?.status.replaceAll("_", " ") ?? "Not run"}
            </p>
            {preflight && (
              <p>
                Preflight expires:{" "}
                {new Date(preflight.expiresAt).toLocaleString()}
              </p>
            )}
            {detail.stagingReadiness && !stage && (
              <ul className={admission.evidenceList}>
                {detail.stagingReadiness.blockers.map((blocker) => (
                  <li key={blocker}>
                    {blocker.replaceAll("_", " ").toLowerCase()}
                  </li>
                ))}
              </ul>
            )}
            {current &&
              canEdit &&
              !stage &&
              !["QUEUED", "RUNNING", "COMPLETED"].includes(
                preflight?.status ?? "",
              ) && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void changeStage(detail, "preflight")}
                >
                  Run staging preflight
                </button>
              )}
            {current &&
              detail.stagingExecutionAvailable &&
              detail.stagingCanSubmit &&
              canEdit &&
              !stage && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void changeStage(detail, "submit")}
                >
                  Submit workload staging for approval
                </button>
              )}
          </>
        )}
        {stage && (
          <>
            <Facts
              entries={[
                ["Expected creates", stage.expectedResources],
                ["Confirmed creates", created],
                ["Unconfirmed intents", receipts.length - created],
              ]}
            />
            <p>
              Target cluster · {targetName} /{" "}
              {namespaces.join(", ") || "See submitted scope"}
            </p>
            <p>
              Submitted by · {stage.submittedBy} · Version {stage.version}
            </p>
            <p>
              <strong>{stage.status.replaceAll("_", " ")}</strong> ·{" "}
              {stage.stageId}
            </p>
            <p>Target evidence: {stage.targetEvidenceReference}</p>
            <p>Independent approval: {stage.approvedBy ?? "Pending"}</p>
            <p>
              Staging deadline: {new Date(stage.expiresAt).toLocaleString()}
            </p>

            {staging && current && (
              <>
                {!view && stageControls(detail)}
                {stage.status === "APPROVED" && architectReview && (
                  <p role="status">
                    Staging approved. The Cloud Engineer performs deployment.
                  </p>
                )}
              </>
            )}
            {[
              "RECONCILIATION_REQUIRED",
              "CLEANUP_REQUIRED",
              "VERIFICATION_PENDING",
            ].includes(stage.status) && (
              <p role="alert">
                Do not retry. Review recorded intents and target ownership
                before recovery.
              </p>
            )}
            {observe && !verification && (
              <p>
                No post-expiry observation is available. See the original
                staging report for recorded readiness.
              </p>
            )}
            {observe && verification && (
              <section aria-label="Post-expiry runtime verification">
                <h5>Post-expiry runtime verification</h5>
                {latest ? (
                  <>
                    <p>
                      <strong>
                        {latest.status === "PASSED"
                          ? "Workloads staged — runtime verified"
                          : latest.status}
                      </strong>
                      {" · "}
                      {latest.jobId}
                    </p>
                    {latest.observedAt && (
                      <p>
                        Observed at:{" "}
                        {new Date(latest.observedAt).toLocaleString()}
                      </p>
                    )}
                    {latest.report && (
                      <Facts
                        entries={[
                          [
                            "Ready resources",
                            latest.report.resources.filter(
                              (r) => r.status === "READY",
                            ).length,
                          ],
                          [
                            "Configured resources",
                            latest.report.resources.filter(
                              (r) => r.status === "CONFIGURED",
                            ).length,
                          ],
                          [
                            "Ready claims",
                            latest.report.controllerManagedClaims.filter(
                              (r) =>
                                r.status === "READY" || r.status === "BOUND",
                            ).length +
                              " / " +
                              latest.report.controllerManagedClaims.length,
                          ],
                        ]}
                      />
                    )}
                    {latest.report && (
                      <ul className={admission.evidenceList}>
                        {[
                          ...latest.report.resources,
                          ...latest.report.controllerManagedClaims,
                        ].map((item) => (
                          <li
                            key={`verification/${item.apiVersion}/${item.kind}/${item.namespace}/${item.name}`}
                          >
                            {item.kind} {item.namespace}/{item.name}:{" "}
                            {item.status}
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                ) : (
                  <p>No post-expiry observation recorded.</p>
                )}
                <p>
                  Read-only controller readiness and PVC binding as of the
                  observation. Historical execution status and receipts are
                  unchanged. Claim ownership, application functionality, data
                  migration and traffic cutover are not verified.
                </p>
                {stage.canVerify && canEdit && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void changeStage(detail, "verify")}
                  >
                    Verify staged workloads (read-only)
                  </button>
                )}
                {!verification.eligible &&
                  stage.status === "VERIFICATION_PENDING" && (
                    <p>
                      Current read-only worker readiness and fully confirmed
                      closed-stage evidence are required.
                    </p>
                  )}
              </section>
            )}
            {original && stage.receipts.length > 0 && (
              <details>
                <summary>Resource creation receipts</summary>
                <ul className={admission.evidenceList}>
                  {stage.receipts.map((receipt) => (
                    <li key={receipt.taskId}>
                      <small>
                        {receipt.taskId} · {receipt.resource.apiVersion} · UID{" "}
                        {receipt.uid ?? "Pending"}
                      </small>{" "}
                      {receipt.resource.kind} {receipt.resource.namespace}/
                      {receipt.resource.name}: {receipt.status}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {original && stage.runtimeReport && (
              <>
                <p>
                  Original staging runtime report:{" "}
                  {stage.runtimeReport.status.replaceAll("_", " ")}
                </p>
                <p>
                  Application functional health not tested. Data migration and
                  traffic cutover not performed.
                </p>
                <ul className={admission.evidenceList}>
                  {[
                    ...stage.runtimeReport.resources,
                    ...stage.runtimeReport.controllerManagedClaims,
                  ].map((item) => (
                    <li
                      key={`${item.apiVersion}/${item.kind}/${item.namespace}/${item.name}`}
                    >
                      {item.kind} {item.name}: {item.status}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </>
        )}
      </section>
    );
  }
  function stageControls(detail: z.infer<typeof planSchema>) {
    const stage = detail.stagingExecution;
    if (
      !stage ||
      !detail.stagingPreflightAvailable ||
      detail.status !== "COMPLETED"
    )
      return null;
    return (
      <div className={nav.actions}>
        {stage.nextAction === "approve" && canApprove && (
          <button
            type="button"
            disabled={busy}
            className={flow.primary}
            onClick={() => void changeStage(detail, "approve")}
          >
            Approve workload staging
          </button>
        )}
        {stage.nextAction === "execute" && canEdit && (
          <button
            type="button"
            disabled={busy}
            className={flow.primary}
            onClick={() => {
              if (
                window.confirm(
                  "Create the approved workloads on the target cluster? This is not a dry-run.",
                )
              )
                void changeStage(detail, "execute");
            }}
          >
            Deploy approved workloads
          </button>
        )}
        {stage.canCancel && canEdit && (
          <button
            type="button"
            disabled={busy}
            onClick={() => void changeStage(detail, "cancel")}
          >
            Cancel staging
          </button>
        )}
      </div>
    );
  }
  function decisionFor(plan: z.infer<typeof planSchema>, current: boolean) {
    const action =
      current && (plan.admissionAction === "approve" ? canApprove : canEdit)
        ? plan.admissionAction
        : undefined;
    const awaitingAdmission = ["SUBMITTED", "APPROVED"].includes(plan.status);
    const previousContext =
      plan.context.migrationVersion !== version ||
      plan.context.targetClusterId !== targetId;
    const blocker =
      plan.admissionReadiness?.blocker ??
      (awaitingAdmission && previousContext
        ? "VALIDATION_CONTEXT_CHANGED"
        : undefined) ??
      plan.context.admissionPreparationBlocker;
    const blockerMessage = blocker
      ? (admissionBlockers[blocker] ??
        `Admission blocked: ${blocker.replaceAll("_", " ").toLowerCase()}.`)
      : undefined;

    return { action, blocker, blockerMessage, awaitingAdmission };
  }
  function planControls(plan: z.infer<typeof planSchema>) {
    const { action, blocker } = decisionFor(plan, true);
    return (
      (action || (canEdit && plan.status === "DRAFT")) && (
        <div className={admission.actions}>
          {action && !blocker && (
            <button
              className={flow.primary}
              type="button"
              disabled={busy}
              onClick={() => void changePlan(plan, action)}
            >
              {admissionActionLabels[action]}
            </button>
          )}
          {canEdit && plan.status === "DRAFT" && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void changePlan(plan, "cancel")}
            >
              Cancel draft
            </button>
          )}
        </div>
      )
    );
  }
  function renderPlan(plan: z.infer<typeof planSchema>, current = false) {
    const phase =
      plan.status === "DRAFT"
        ? 0
        : plan.status === "SUBMITTED"
          ? 1
          : ["APPROVED", "QUEUED"].includes(plan.status)
            ? 2
            : 3;
    const { action, awaitingAdmission, blockerMessage } = decisionFor(
      plan,
      current,
    );
    const next =
      {
        DRAFT: architectReview
          ? "Awaiting submission"
          : "Prepare the admission plan",
        SUBMITTED: "Awaiting independent approval",
        APPROVED: architectReview
          ? "Approved · Cloud Engineer handoff"
          : "Approved · dry-run pending",
        QUEUED: "Admission dry-run queued",
        COMPLETED: "Admission dry-run completed",
        FAILED: "Admission dry-run failed",
        CLEANUP_REQUIRED: "Cleanup required",
      }[plan.status] ?? "Admission plan";
    const ActionIcon =
      action === "execute"
        ? Play
        : action === "approve"
          ? ClipboardCheck
          : ShieldCheck;
    const coverage = plan.context.sourcePreparation?.coverage;
    const offlinePreview = plan.context.sourcePreparation?.targetPreview;
    const preparationBlockers = plan.context.preparationBlockers.filter(
      (item) =>
        !plan.planDigest || item === "RESOURCE_TREATMENT_REVIEW_REQUIRED",
    );
    return (
      <div
        key={plan.planId}
        className={current ? admission.plan : admission.historyEntry}
      >
        {current && !showPlan ? (
          <p>
            <strong>{plan.status.replaceAll("_", " ")}</strong> · {plan.planId}
          </p>
        ) : current ? (
          <>
            <div className={admission.planHeader}>
              <span className={admission.status} data-status={plan.status}>
                {plan.status.replaceAll("_", " ")}
              </span>
              <code>{plan.planId}</code>
              <span>Version {plan.version}</span>
              {plan.submittedBy && <span>Submitted by {plan.submittedBy}</span>}
            </div>
            <div
              className={admission.planColumns}
              data-review={architectReview}
            >
              <div className={admission.scope}>
                <h4>{architectReview ? "Submitted scope" : "Plan details"}</h4>
                <dl>
                  <div>
                    <dt>Target cluster</dt>
                    <dd>{targetName}</dd>
                  </div>
                  {namespaces.length > 0 && (
                    <div>
                      <dt>Namespaces</dt>
                      <dd>{namespaces.join(", ")}</dd>
                    </div>
                  )}
                  {workloadCount !== undefined && (
                    <div>
                      <dt>Workloads</dt>
                      <dd>{workloadCount}</dd>
                    </div>
                  )}
                  {claimCount !== undefined && (
                    <div>
                      <dt>Storage claims</dt>
                      <dd>{claimCount}</dd>
                    </div>
                  )}
                  {offlinePreview?.status ===
                    "OFFLINE_TARGET_PACKAGE_SNAPSHOT" && (
                    <div>
                      <dt>Rendered definitions</dt>
                      <dd>{offlinePreview.report.renderedResourceCount}</dd>
                    </div>
                  )}
                </dl>
                {architectReview && coverage && (
                  <p className={admission.scopeNote}>
                    Source evidence covers {coverage.admissionShapeVerified} of{" "}
                    {coverage.selectedResources} selected definitions.
                    {coverage.targetPrerequisiteCount > 0 &&
                      ` Target prerequisites pending: ${coverage.targetPrerequisiteCount}.`}
                  </p>
                )}
              </div>
              <div className={admission.actionCard}>
                <p className={admission.nextLabel}>
                  {architectReview ? "Approval decision" : "Next action"}
                </p>
                <h4>
                  <ActionIcon size={18} aria-hidden="true" />
                  {next}
                </h4>
                {plan.admissionReadiness && (
                  <dl className={admission.deadlines}>
                    <div>
                      <dt>
                        <Clock3 size={14} aria-hidden="true" /> Target evidence
                        expires
                      </dt>
                      <dd>
                        {evidenceDeadline(
                          plan.admissionReadiness.targetEvidenceExpiresAt,
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt>
                        <Clock3 size={14} aria-hidden="true" /> Sealed plan
                        expires
                      </dt>
                      <dd>
                        {evidenceDeadline(
                          plan.admissionReadiness.planExpiresAt,
                        )}
                      </dd>
                    </div>
                  </dl>
                )}
                {blockerMessage && (
                  <p role="alert" className={admission.blocker}>
                    {blockerMessage}
                  </p>
                )}
                {actionError?.planId === plan.planId && (
                  <p className={admission.blocker} role="alert">
                    {actionError.message}
                    {actionError.correlationId && (
                      <> Reference {actionError.correlationId}.</>
                    )}
                  </p>
                )}
                {!view && planControls(plan)}
              </div>
            </div>
            {!architectReview && (
              <ol
                className={admission.progress}
                aria-label="Admission workflow"
              >
                {[
                  "Prepare plan",
                  "Independent approval",
                  "Admission dry-run",
                  "Results",
                ].map((label, index) => (
                  <li
                    key={label}
                    aria-current={phase === index ? "step" : undefined}
                    data-complete={phase > index}
                  >
                    {phase > index && (
                      <CheckCircle2 size={14} aria-hidden="true" />
                    )}
                    {label}
                  </li>
                ))}
              </ol>
            )}
          </>
        ) : (
          <>
            <p>
              <strong>{plan.status.replaceAll("_", " ")}</strong> ·{" "}
              {plan.planId}
            </p>
            <p>Previous plan · retained for reference.</p>
            {awaitingAdmission && blockerMessage && (
              <p role="alert" className={admission.blocker}>
                {blockerMessage}
              </p>
            )}
          </>
        )}
        {current &&
          showRun &&
          !admissionResultStatuses.includes(plan.status) && (
            <p>
              Waiting for the approved admission dry-run. Check the admission
              plan for the next available action.
            </p>
          )}
        {(!current || showRun) &&
          admissionResultStatuses.includes(plan.status) && (
            <button
              type="button"
              onClick={() => {
                if (resultPlanId === plan.planId) {
                  void planDetail.refetch();
                } else {
                  setReviewedPlanId(plan.planId);
                }
              }}
            >
              {resultPlanId === plan.planId
                ? "Refresh target validation results"
                : "View target validation results"}
            </button>
          )}
        {(!current || showRun) && resultPlanId === plan.planId && (
          <section aria-label="Target validation results">
            {planDetail.isFetching && <p>Loading validation results…</p>}
            {planDetail.isError && (
              <p role="alert">{normalizeApiError(planDetail.error).message}</p>
            )}
            {planDetail.isSuccess && (
              <>
                {(!current || !view || view === "results") && (
                  <AdmissionResults run={planDetail.data.validationRun} />
                )}
                {current &&
                  view === "results" &&
                  planDetail.data.stagingPreflight && (
                    <p>
                      Staging preflight ·{" "}
                      {planDetail.data.stagingPreflight.status} · Expires{" "}
                      {new Date(
                        planDetail.data.stagingPreflight.expiresAt,
                      ).toLocaleString()}
                    </p>
                  )}
                {(!current || view !== "results") &&
                  renderStaging(planDetail.data, current)}
                {current &&
                  view &&
                  view !== "results" &&
                  (!planDetail.data.stagingPreflightAvailable ||
                    planDetail.data.status !== "COMPLETED") && (
                    <p>
                      Staging is unavailable for this result. Review the
                      admission findings.
                    </p>
                  )}
              </>
            )}
          </section>
        )}
        {current && showPlan && preparationBlockers.length > 0 && (
          <ul className={admission.evidenceList}>
            {preparationBlockers.map((blocker) => (
              <li key={blocker}>
                {blocker.replaceAll("_", " ").toLowerCase()}
              </li>
            ))}
          </ul>
        )}
        {current &&
          showPlan &&
          plan.context.sourcePreparation &&
          (() => {
            const report = plan.context.sourcePreparation;
            const coverage = report.coverage;
            return (
              <details
                className={admission.evidence}
                open={architectReview || undefined}
              >
                <summary>
                  {architectReview
                    ? "Submitted evidence"
                    : "Source preparation snapshot"}{" "}
                  · {coverage.admissionShapeVerified} /{" "}
                  {coverage.selectedResources} definitions verified
                </summary>
                <p>
                  Export {report.exportId}. Source coverage at draft creation;
                  not a live target readiness decision. Re-create a draft after
                  changes to source mappings or artifacts.
                </p>
                <p>
                  {coverage.targetPrerequisiteCount} target prerequisites
                  require separate review.
                </p>
                {report.targetPreview &&
                  (report.targetPreview.status ===
                  "OFFLINE_TARGET_PACKAGE_BLOCKED" ? (
                    <p className={styles.warning}>
                      Target preview blocked:{" "}
                      {report.targetPreview.reason
                        .replaceAll("_", " ")
                        .toLowerCase()}
                      . {previewNextActions[report.targetPreview.reason]}
                    </p>
                  ) : (
                    <section>
                      <h4>Offline target package snapshot</h4>
                      <p>
                        {report.targetPreview.report.renderedResourceCount}{" "}
                        rendered definitions ·{" "}
                        {
                          report.targetPreview.report
                            .controllerManagedClaimCount
                        }{" "}
                        controller-managed claims ·{" "}
                        {report.targetPreview.report.publicationRequestCount}{" "}
                        image publication requests.
                      </p>
                      {(report.targetPreview.report.controllerManagedClaims
                        ?.length ?? 0) > 0 && (
                        <>
                          <p>
                            These claims are represented by StatefulSet
                            templates. Target storage still needs runtime
                            verification.
                          </p>
                          <ul>
                            {report.targetPreview.report.controllerManagedClaims?.map(
                              (claim) => (
                                <li key={`${claim.namespace}/${claim.name}`}>
                                  {claim.namespace}/{claim.name}
                                </li>
                              ),
                            )}
                          </ul>
                        </>
                      )}
                      <p>
                        Bound to the registered target at draft creation, not a
                        live authenticated cluster session.
                      </p>
                      <ul>
                        {Object.entries(
                          report.targetPreview.report.targetResources.counts,
                        ).map(([action, count]) => (
                          <li key={action}>
                            {action.replaceAll("_", " ").toLowerCase()}: {count}
                          </li>
                        ))}
                      </ul>
                      <ul>
                        {report.targetPreview.report.blockers.map((code) => (
                          <li key={code}>
                            {code.replaceAll("_", " ").toLowerCase()}
                          </li>
                        ))}
                      </ul>
                    </section>
                  ))}
                <ul>
                  {Object.entries(coverage.blockers).map(([code, count]) => (
                    <li key={code}>
                      {code.replaceAll("_", " ").toLowerCase()} ({count})
                    </li>
                  ))}
                </ul>
                <ul>
                  {coverage.resourceFindings
                    .filter((r) => r.blockers.length > 0)
                    .map((r) => (
                      <li
                        key={`${r.apiVersion}/${r.kind}/${r.namespace ?? ""}/${r.name}`}
                      >
                        {r.kind} {r.namespace ? `${r.namespace}/` : ""}
                        {r.name}:{" "}
                        {r.blockers
                          .map((b) => b.replaceAll("_", " ").toLowerCase())
                          .join("; ")}
                      </li>
                    ))}
                </ul>
              </details>
            );
          })()}
      </div>
    );
  }

  return (
    <section
      className={embedded ? admission.embedded : styles.compatibility}
      aria-label={
        architectReview
          ? "Admission plan review"
          : "Target deployment preparation"
      }
    >
      {!embedded && <h3>{migrationName ?? "Target deployment preparation"}</h3>}
      {!enabled ? (
        <p className={styles.warning}>
          Target deployment preparation is not enabled. Existing compatibility
          results remain unchanged.
        </p>
      ) : (
        <>
          {plans.isPending && <p role="status">Loading validation plans…</p>}
          {plans.isError && (
            <p role="alert">
              {normalizeApiError(plans.error).message}{" "}
              <button type="button" onClick={() => void plans.refetch()}>
                Retry
              </button>
            </p>
          )}
          {actionError &&
            (!showPlan || actionError.planId !== currentPlan?.planId) && (
              <p className={admission.blocker} role="alert">
                {actionError.message}
                {actionError.correlationId && (
                  <> Reference {actionError.correlationId}.</>
                )}
              </p>
            )}
          {(showPlan || showRun) &&
            (currentPlan ? (
              <section
                className={admission.current}
                aria-label="Current validation result"
              >
                <h4>
                  {view && showRun
                    ? "Validation results"
                    : architectReview
                      ? "Admission plan review"
                      : "Current validation result"}
                </h4>
                {renderPlan(currentPlan, true)}
              </section>
            ) : (
              plans.isSuccess && (
                <div className={admission.empty} role="status">
                  <h3>
                    {architectReview
                      ? "Awaiting submission"
                      : "Prepare admission plan"}
                  </h3>
                  <p>
                    {architectReview
                      ? "The Cloud Engineer’s submitted plan will appear here for review."
                      : assessmentReady
                        ? "Choose the source export and review the mappings to create a draft."
                        : "Assess the saved target to prepare the admission plan."}
                  </p>
                </div>
              )
            ))}
          {showPackage && canEdit && assessmentReady && (
            <div className={styles.targetGuide}>
              <ol aria-label="Target assessment steps">
                <li>Assess target · Complete</li>
                {[
                  "Source export",
                  "Image mappings",
                  "Storage and claims",
                  "Preview",
                ].map((label, index) => (
                  <li
                    key={label}
                    aria-current={step === index ? "step" : undefined}
                  >
                    {label}
                  </li>
                ))}
              </ol>
              {step === 0 && (
                <fieldset className={styles.deployment} disabled={busy}>
                  <legend>Source export</legend>
                  <label className={styles.field}>
                    Artifact workspace
                    <select
                      value={workspace}
                      onChange={(event) => {
                        setWorkspace(event.target.value);
                        setExportId("");
                        clearMappings();
                      }}
                    >
                      <option value="">
                        Select a current artifact workspace
                      </option>
                      {choices.map((w) => (
                        <option key={w.workspaceId} value={w.workspaceId}>
                          {w.namespaces.join(", ")} · {w.workspaceId}
                        </option>
                      ))}
                    </select>
                  </label>
                  {workspace && (
                    <>
                      {savedChoices.isFetching && (
                        <p role="status">Checking saved exports…</p>
                      )}
                      {savedChoices.isError && (
                        <p role="alert">
                          Saved choices could not be loaded.{" "}
                          {choicesError?.message}{" "}
                          <button
                            type="button"
                            onClick={() => void savedChoices.refetch()}
                          >
                            Retry
                          </button>
                        </p>
                      )}
                      <label className={styles.field}>
                        Eligible source export
                        <select
                          value={selectedExportId}
                          onChange={(event) => chooseExport(event.target.value)}
                        >
                          <option value="">Select a verified export</option>
                          {available?.exports.map((item) => (
                            <option key={item.exportId} value={item.exportId}>
                              {item.createdAt
                                ? new Date(item.createdAt).toLocaleString() +
                                  " · "
                                : ""}
                              {item.exportId}
                            </option>
                          ))}
                        </select>
                      </label>
                      {available?.exports.length === 0 && (
                        <p>
                          Create an export from the completed workspace or enter
                          an existing export ID.
                        </p>
                      )}
                      <details>
                        <summary>Enter an export ID manually</summary>
                        <label className={styles.field}>
                          Existing workspace export ID
                          <input
                            value={exportId}
                            onChange={(event) =>
                              chooseExport(event.target.value)
                            }
                            placeholder="EXP-…"
                            maxLength={36}
                            aria-invalid={!exportValid}
                          />
                        </label>
                      </details>
                      <div className={styles.guideActions}>
                        <button
                          type="button"
                          disabled={
                            !selectedExportId ||
                            !exportValid ||
                            savedChoices.isFetching ||
                            (savedChoices.isError && !manualFallback)
                          }
                          onClick={() => setStep(1)}
                        >
                          Continue to image mappings
                        </button>
                        <button
                          type="button"
                          disabled={
                            !selectedExportId ||
                            !exportValid ||
                            savedChoices.isFetching
                          }
                          onClick={() => void createDraft(false)}
                        >
                          Create source-only draft
                        </button>
                      </div>
                    </>
                  )}
                </fieldset>
              )}
              {step === 1 && (
                <fieldset
                  className={styles.deployment}
                  disabled={busy || savedChoices.isFetching}
                >
                  <legend>Image mappings</legend>
                  {guidedChoices ? (
                    <>
                      <p>
                        Review the destination repository for each collected
                        image.
                      </p>
                      {guidedChoices.images.length === 0 && (
                        <p>
                          No collected images are linked to the selected
                          workloads.
                        </p>
                      )}
                      {resolvedImages.map((image) => (
                        <label key={image.sourceImage} className={styles.field}>
                          <span className={styles.reference}>
                            {image.sourceImage}
                          </span>
                          <select
                            aria-label={`Destination repository for ${image.sourceImage}`}
                            value={image.targetRepository}
                            onChange={(event) =>
                              setImageOverrides((previous) => ({
                                ...previous,
                                [image.sourceImage]: event.target.value,
                              }))
                            }
                          >
                            <option value="">
                              Choose an authorized repository
                            </option>
                            {guidedChoices.repositories.map((repository) => (
                              <option key={repository}>{repository}</option>
                            ))}
                          </select>
                        </label>
                      ))}
                    </>
                  ) : (
                    <>
                      <p>
                        Enter the exact collected source image and an authorized
                        destination repository.
                      </p>
                      {imageRows.map((row, index) => (
                        <div className={styles.guideRow} key={index}>
                          {(["sourceImage", "targetRepository"] as const).map(
                            (field) => (
                              <label className={styles.field} key={field}>
                                {field === "sourceImage"
                                  ? "Source image"
                                  : "Destination repository"}{" "}
                                {index + 1}
                                <input
                                  value={row[field]}
                                  maxLength={
                                    field === "sourceImage" ? 1024 : 512
                                  }
                                  onChange={(event) =>
                                    setImageRows((rows) =>
                                      rows.map((item, i) =>
                                        i === index
                                          ? {
                                              ...item,
                                              [field]: event.target.value,
                                            }
                                          : item,
                                      ),
                                    )
                                  }
                                />
                              </label>
                            ),
                          )}
                          <button
                            type="button"
                            onClick={() =>
                              setImageRows((rows) =>
                                rows.filter((_, i) => i !== index),
                              )
                            }
                          >
                            Remove image mapping
                          </button>
                        </div>
                      ))}
                      <button
                        type="button"
                        disabled={imageRows.length >= 100}
                        onClick={() =>
                          setImageRows((rows) => [
                            ...rows,
                            { sourceImage: "", targetRepository: "" },
                          ])
                        }
                      >
                        Add image mapping
                      </button>
                    </>
                  )}
                  <div className={styles.guideActions}>
                    <button type="button" onClick={() => setStep(0)}>
                      Back to export
                    </button>
                    <button
                      type="button"
                      disabled={!imagesValid}
                      onClick={() => setStep(2)}
                    >
                      Continue to storage and claims
                    </button>
                  </div>
                </fieldset>
              )}
              {step === 2 && (
                <fieldset
                  className={styles.deployment}
                  disabled={busy || savedChoices.isFetching}
                >
                  <legend>Storage and claims</legend>
                  {storageReviewPending > 0 && (
                    <p role="status">
                      Review the {storageReviewPending} pending{" "}
                      <a href="#target-storage-mappings">
                        target storage mappings
                      </a>{" "}
                      before preparing the preview.
                    </p>
                  )}
                  {(available?.claimCandidates.length ?? 0) > 0 && (
                    <label className={styles.field}>
                      Captured StatefulSet claim candidates
                      <select
                        value=""
                        onChange={(event) => {
                          const candidate =
                            event.target.value === ""
                              ? undefined
                              : available?.claimCandidates[
                                  Number(event.target.value)
                                ];
                          if (candidate)
                            setClaimRows((rows) => [
                              ...rows,
                              {
                                namespace: candidate.namespace,
                                statefulSet: candidate.statefulSet,
                                template: candidate.template,
                                sourceClaim: candidate.sourceClaim,
                                ordinal: String(candidate.ordinal),
                              },
                            ]);
                        }}
                      >
                        <option value="">Choose a reviewed claim to add</option>
                        {available?.claimCandidates.map((claim, i) => (
                          <option
                            key={i}
                            value={i}
                            disabled={claimRows.some(
                              (row) =>
                                row.namespace === claim.namespace &&
                                row.sourceClaim === claim.sourceClaim,
                            )}
                          >
                            {claim.namespace}/{claim.sourceClaim} ·{" "}
                            {claim.statefulSet}/{claim.template} · ordinal{" "}
                            {claim.ordinal} · {claim.requestedStorage}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <p>
                    Confirm candidates against the captured controller and claim
                    evidence.
                  </p>
                  {claimRows.map((row, index) => (
                    <div className={styles.guideRow} key={index}>
                      <p>
                        {row.namespace}/{row.sourceClaim} · {row.statefulSet}/
                        {row.template} · ordinal {row.ordinal}
                      </p>
                      <details open={!row.sourceClaim || undefined}>
                        <summary>Edit claim details</summary>
                        {(
                          [
                            ["namespace", "Namespace"],
                            ["statefulSet", "StatefulSet"],
                            ["template", "Template"],
                            ["sourceClaim", "Source claim"],
                            ["ordinal", "Ordinal"],
                          ] as const
                        ).map(([field, label]) => (
                          <label className={styles.field} key={field}>
                            {label} {index + 1}
                            <input
                              value={row[field]}
                              maxLength={field === "ordinal" ? 10 : 253}
                              onChange={(event) =>
                                setClaimRows((rows) =>
                                  rows.map((item, i) =>
                                    i === index
                                      ? { ...item, [field]: event.target.value }
                                      : item,
                                  ),
                                )
                              }
                            />
                          </label>
                        ))}
                      </details>
                      <button
                        type="button"
                        onClick={() =>
                          setClaimRows((rows) =>
                            rows.filter((_, i) => i !== index),
                          )
                        }
                      >
                        Remove claim binding
                      </button>
                    </div>
                  ))}
                  <button
                    type="button"
                    disabled={claimRows.length >= 2000}
                    onClick={() =>
                      setClaimRows((rows) => [
                        ...rows,
                        {
                          namespace: "",
                          statefulSet: "",
                          template: "",
                          sourceClaim: "",
                          ordinal: "0",
                        },
                      ])
                    }
                  >
                    Enter a claim binding manually
                  </button>
                  <div className={styles.guideActions}>
                    <button type="button" onClick={() => setStep(1)}>
                      Back to images
                    </button>
                    <button
                      type="button"
                      disabled={!claimsValid || storageReviewPending > 0}
                      onClick={() => setStep(3)}
                    >
                      Review preview inputs
                    </button>
                  </div>
                </fieldset>
              )}
              {step === 3 && (
                <fieldset className={styles.deployment} disabled={busy}>
                  <legend>Offline preview</legend>
                  <ul>
                    <li>Export {selectedExportId}</li>
                    <li>{resolvedImages.length} image mappings</li>
                    <li>{claimRows.length} StatefulSet claim bindings</li>
                    <li>Retain the selected source namespaces on the target</li>
                  </ul>
                  <div className={styles.guideActions}>
                    <button type="button" onClick={() => setStep(2)}>
                      Back to storage and claims
                    </button>
                    <button
                      className={flow.primary}
                      type="button"
                      disabled={!canCreatePreview}
                      onClick={() => void createDraft(true)}
                    >
                      Create validation draft
                    </button>
                  </div>
                </fieldset>
              )}
            </div>
          )}
          {showPackage && canEdit && !assessmentReady && (
            <p>
              Assess target compatibility to continue preparing the preview.
            </p>
          )}
          {error && <p role="alert">{error}</p>}
          {view === "history" && plans.isSuccess && !history.length && (
            <p>No earlier validation plans for this migration.</p>
          )}
          {showHistory && history.length > 0 && (
            <details
              open={view === "history" || undefined}
              className={admission.history}
            >
              <summary>Validation history ({history.length})</summary>
              {history.map((plan) => renderPlan(plan))}
            </details>
          )}
        </>
      )}
      {view && onView && view !== "target" && (
        <MigrationActions
          back={
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                onView(
                  view === "verification"
                    ? "receipts"
                    : view === "receipts"
                      ? "staging"
                      : view === "staging"
                        ? "results"
                        : view === "results" || view === "history"
                          ? "plan"
                          : "target",
                )
              }
            >
              {view === "verification"
                ? "Back to receipts"
                : view === "receipts"
                  ? "Back to staging"
                  : view === "staging"
                    ? "Back to results"
                    : view === "results" || view === "history"
                      ? "Back to admission"
                      : "Back to target"}
            </button>
          }
          status={
            view === "plan"
              ? "Admission does not create workloads."
              : view === "staging"
                ? "Staging requires separate approval."
                : undefined
          }
        >
          {view === "plan" &&
            enabled &&
            plans.isSuccess &&
            currentPlan &&
            planControls(currentPlan)}
          {view === "staging" &&
            enabled &&
            plans.isSuccess &&
            planDetail.isSuccess &&
            planDetail.data.planId === currentPlan?.planId &&
            stageControls(planDetail.data)}
          {view === "plan" && currentRunPlanId && (
            <button
              type="button"
              className={flow.primary}
              disabled={busy}
              onClick={() => onView("results")}
            >
              Review dry-run results
            </button>
          )}
          {view === "results" &&
            planDetail.data?.status === "COMPLETED" &&
            planDetail.data.stagingPreflightAvailable && (
              <button
                type="button"
                className={flow.primary}
                disabled={busy}
                onClick={() => onView("staging")}
              >
                Review workload staging
              </button>
            )}
          {view === "staging" &&
            !!planDetail.data?.stagingExecution?.receipts.length && (
              <button
                type="button"
                disabled={busy}
                onClick={() => onView("receipts")}
              >
                View creation receipts
              </button>
            )}
          {view === "receipts" && planDetail.data?.stagingExecution && (
            <button
              type="button"
              className={flow.primary}
              disabled={busy}
              onClick={() => onView("verification")}
            >
              View runtime verification
            </button>
          )}
        </MigrationActions>
      )}
    </section>
  );
}
