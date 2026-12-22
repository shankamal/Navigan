"use client";

import {
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  CircleCheck,
  ClipboardCheck,
  ClipboardList,
  Clock3,
  Container,
  Eye,
  FileArchive,
  FileCheck2,
  ListChecks,
  Package,
  Play,
  RefreshCw,
  Rocket,
  Server,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import {
  ImageMappings,
  ClaimBindings,
  reviewClaims,
  type Binding,
} from "./migration-mappings";
import {
  EvidenceTable,
  State,
  Guidance,
  Reference,
  RecordFields,
} from "./migration-evidence";
import ui from "./migration-evidence.module.css";
import { useState, useRef, useEffect, useId, type ReactNode } from "react";
import { Facts, type MigrationView } from "./migration-views";
import { MigrationActions } from "./migration-actions";
import nav from "./migration-navigation.module.css";
import { readPreparationChoices } from "./preparation-choices";
import { runtimeConfig } from "@/shared/config/runtime-config";
import { useQuery, useQueryClient } from "@tanstack/react-query";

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
const reviewedRun = z.object({
  job: z.object({ namespace: z.string(), name: z.string() }),
  parent: z.object({ namespace: z.string(), name: z.string() }),
});
const draftMappings = z.object({
  retainSourceNamespaces: z.literal(true),
  images: z.array(
    z.object({ sourceImage: z.string(), targetRepository: z.string() }),
  ),
  claimBindings: z
    .array(
      z.object({
        namespace: z.string(),
        statefulSet: z.string(),
        template: z.string(),
        sourceClaim: z.string(),
        ordinal: z.number().int(),
      }),
    )
    .default([]),
});
// The server identifies mappings by source, independent of display order.
// Compare all fields without sorting the form rows or the cached API response.
function mappingKey(selection: z.infer<typeof draftMappings>) {
  return JSON.stringify([
    selection.retainSourceNamespaces,
    selection.images
      .map(({ sourceImage, targetRepository }) =>
        JSON.stringify([sourceImage, targetRepository]),
      )
      .sort(),
    selection.claimBindings
      .map(({ namespace, sourceClaim, statefulSet, template, ordinal }) =>
        JSON.stringify([
          namespace,
          sourceClaim,
          statefulSet,
          template,
          ordinal,
        ]),
      )
      .sort(),
  ]);
}
const sourceCoverageSchema = z.object({
  exportId: z.string(),
  status: z.literal("SOURCE_COVERAGE_SNAPSHOT"),
  targetPreview: targetPreviewSchema.optional(),
  coverage: z.object({
    historicalJobExclusions: z.array(reviewedRun).optional(),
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
    targetMappingSelection: draftMappings.nullish(),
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

const previewNextActions: Record<string, string> = {
  MANIFEST_SCOPE_INCOMPLETE:
    "Check the selected workloads against the exported definitions. Review StatefulSet claims against their bindings.",
  DEPLOYMENT_PACKAGE_INCOMPLETE:
    "Review the missing definitions and target prerequisites before preparing a new draft.",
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
  VALIDATION_EXECUTOR_NAMESPACE_SCOPE_INVALID:
    "Check the validator's authorized namespace list.",
  VALIDATION_EXECUTOR_NAMESPACE_SCOPE_MISMATCH:
    "The validator does not cover all selected namespaces.",
  VALIDATION_TARGET_ADAPTER_UNAVAILABLE:
    "A validation adapter is unavailable for this target.",
  VALIDATION_EXECUTOR_REGISTRATION_CHANGED:
    "The target validator registration changed. Review the registration and create a new draft.",
};

function validatorBlocker(code?: string | null) {
  return (
    code?.startsWith("VALIDATION_EXECUTOR_") ||
    code === "VALIDATION_TARGET_ADAPTER_UNAVAILABLE"
  );
}

const stagingChecks = new Map<string, string>([
  [
    "STAGING_EXECUTOR_REQUIRED",
    "Verify the staging executor for this workload set.",
  ],
  [
    "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
    "Confirm that workloads can pull the mapped images.",
  ],
  [
    "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED",
    "Check traffic isolation and data handling before staging.",
  ],
  [
    "TARGET_RESOURCE_REVIEW_REQUIRED",
    "Check the target for existing resources.",
  ],
  [
    "TARGET_PREREQUISITES_REQUIRED",
    "Check namespace and configuration prerequisites.",
  ],
  [
    "TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED",
    "Verify the image digests in the target registry.",
  ],
  [
    "FRESH_STAGING_PREFLIGHT_REQUIRED",
    "Run a fresh preflight for this admission plan.",
  ],
  [
    "ADMISSION_EVIDENCE_NOT_CURRENT",
    "Review the admission evidence and run a current dry run before staging.",
  ],
  [
    "STAGING_SCOPE_REVIEW_REQUIRED",
    "Review the saved scope and target evidence before staging.",
  ],
]);

function stagingCheckLabel(code: string, claims?: number) {
  if (code === "CONTROLLER_MANAGED_CLAIM_REVIEW_REQUIRED") {
    if (claims === 1) return "Review the controller-managed claim.";
    if (claims === 2) return "Review both controller-managed claims.";
    return "Review all controller-managed claims.";
  }
  return stagingChecks.get(code) ?? code.replaceAll("_", " ").toLowerCase();
}

type PlanDetail = z.infer<typeof planSchema>;
function incompleteScope(plan: PlanDetail) {
  const preview = plan.context.sourcePreparation?.targetPreview;
  return (
    plan.status === "DRAFT" &&
    preview?.status === "OFFLINE_TARGET_PACKAGE_BLOCKED" &&
    ["MANIFEST_SCOPE_INCOMPLETE", "DEPLOYMENT_PACKAGE_INCOMPLETE"].includes(
      preview.reason,
    )
  );
}

const admissionSteps = [
  ["Submit plan", "Cloud Engineer"],
  ["Approve plan", "Platform Architect"],
  ["Admission dry-run", "Cloud Engineer"],
  ["Review results", "Cloud Engineer"],
];
const stagingSteps = [
  ["Run preflight", "Cloud Engineer"],
  ["Submit staging", "Cloud Engineer"],
  ["Approve staging", "Platform Architect"],
  ["Deploy workloads", "Cloud Engineer"],
];

function WorkflowSteps({
  staging = false,
  blocked = false,
  phase,
}: {
  staging?: boolean;
  blocked?: boolean;
  phase: number;
}) {
  return (
    <ol
      className={admission.progress}
      aria-label={staging ? "Staging workflow" : "Admission workflow"}
    >
      {(staging ? stagingSteps : admissionSteps).map(([label, role], index) => (
        <li
          key={label}
          aria-current={phase === index ? "step" : undefined}
          data-complete={phase > index}
          data-blocked={blocked && phase === index}
        >
          {blocked && phase === index ? (
            <ShieldAlert size={16} aria-hidden />
          ) : phase > index ? (
            <CheckCircle2 size={16} aria-hidden />
          ) : (
            <span aria-hidden>{index + 1}</span>
          )}
          <div>
            {blocked && phase === index ? "Resolve blockers" : label}
            <small>
              {blocked && phase === index ? "Cloud Engineer" : role}
            </small>
          </div>
        </li>
      ))}
    </ol>
  );
}

function preflightPending(detail: PlanDetail) {
  return ["QUEUED", "RUNNING"].includes(detail.stagingPreflight?.status ?? "");
}

function canRequestStaging(detail: PlanDetail) {
  return (
    detail.status === "COMPLETED" &&
    !detail.stagingExecution &&
    detail.stagingPreflightAvailable &&
    detail.stagingPreflight?.status === "COMPLETED" &&
    detail.stagingExecutionAvailable &&
    detail.stagingCanSubmit
  );
}

function preflightLabel(detail: PlanDetail) {
  if (preflightPending(detail)) return "Waiting for preflight results";
  const status = detail.stagingReadiness?.status;
  if (status === "PREFLIGHT_REQUIRED") return "Preflight required";
  if (status === "PREFLIGHT_OBSERVED_WITH_BLOCKERS")
    return "Preflight found checks that require separate evidence";
  return status?.replaceAll("_", " ") ?? "Not reported";
}

function stagingInstructions(detail: PlanDetail, reviewer: boolean) {
  const stage = detail.stagingExecution;
  if (stage) {
    if (stage.status === "SUBMITTED")
      return reviewer && stage.nextAction === "approve"
        ? "Review the preflight evidence before approving this workload set for deployment."
        : "Waiting for independent Platform Architect approval. Deployment remains locked.";
    if (stage.status === "APPROVED")
      return "Staging approved. The Cloud Engineer reviews the target and confirms deployment.";
    return "Review the staging record and creation receipts before continuing.";
  }
  if (reviewer)
    return "The Cloud Engineer runs preflight and submits the staging request. Review the submitted evidence before approving deployment.";
  if (preflightPending(detail))
    return "Preflight is running. Refresh staging status to check for results.";
  if (canRequestStaging(detail))
    return "The preflight completed. Navigan checks separate operator evidence on submission before sending this request to the Platform Architect.";
  if (detail.stagingPreflight?.status === "COMPLETED")
    return "Review the preflight evidence before requesting workload staging.";
  return "Run preflight to check the target and registry. Then submit workload staging for separate Platform Architect approval.";
}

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
    return (
      <p role="status" className={ui.progress}>
        <Clock3 size={20} aria-hidden /> Admission validation is{" "}
        {run.status.toLowerCase()}. Results appear as the validator reports
        them.
      </p>
    );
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
      <EvidenceTable
        title="Admission checks"
        rows={run.admissionFindings.map(
          ({ taskId, resource, outcome, reason, placement }) => ({
            ...resource,
            key: taskId,
            status: outcome,
            detail: (
              <>
                <strong>
                  {outcome === "PASSED"
                    ? "Admission passed"
                    : (admissionNextActions[reason ?? ""] ??
                      "Review the target admission result.")}
                </strong>
                <p>{reason}</p>
                <small>
                  {resource.apiVersion} · {taskId}
                </small>
                {placement?.scheduling && (
                  <p>{schedulingMessages[placement.scheduling]}</p>
                )}
                {placement?.storage && (
                  <p>{storageMessages[placement.storage]}</p>
                )}
              </>
            ),
          }),
        )}
      />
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
  onPackageStep,
  onReassessTarget,
  preparationTabs,
  onStorage,
  onFiles,
  onScope,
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
  preparationTabs?: (
    index: number,
    back: (n: number) => void,
    loading: boolean,
  ) => ReactNode;
  onStorage?: () => void;
  onPackageStep?: (step: number) => void;
  onReassessTarget?: () => Promise<void>;
  onFiles?: () => void;
  onScope?: () => void;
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
  const validatorDetails = useRef<HTMLDetailsElement>(null);
  const savedPackageHelp = useId();
  const [reviewedPlanId, setReviewedPlanId] = useState("");
  const [exportId, setExportId] = useState(sessionExport?.exportId ?? "");
  const [step, setStep] = useState(0);
  // Re-enter through the export checks while preserving edits for this scope.
  useEffect(() => {
    if (view === "target") setStep(0);
  }, [view]);
  useEffect(() => {
    onPackageStep?.(step);
  }, [step, onPackageStep]);
  const [imageKey, setImageKey] = useState("");
  const [dialog, setDialog] = useState<{
    type: "draft" | "deploy" | "stage";
    record: z.infer<typeof planSchema>;
  } | null>(null);
  const [imageOverrides, setImageOverrides] = useState<Record<string, string>>(
    {},
  );
  const [imageRows, setImageRows] = useState<
    { sourceImage: string; targetRepository: string }[]
  >([]);
  const [claimRows, setClaimRows] = useState<Binding[]>([]);
  const [standaloneReview, setStandaloneReview] = useState("");
  const [mappingExport, setMappingExport] = useState("");
  const [editingPlan, setEditingPlan] = useState("");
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
    setImageKey("");
    setImageOverrides({});
    setImageRows([]);
    setClaimRows([]);
    setStandaloneReview("");
    setEditingPlan("");
    setMappingExport("");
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
  const [reassessing, setReassessing] = useState(false);
  const [recoveryError, setRecoveryError] = useState("");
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
        plansSchema.refine(
          (response) =>
            response.migrationId === migrationId &&
            response.items.every((item) => item.migrationId === migrationId),
        ),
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
        planSchema.refine(
          (item) =>
            item.migrationId === migrationId && item.planId === resultPlanId,
        ),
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
  const savedDraft =
    plans.isSuccess && currentPlan?.status === "DRAFT"
      ? currentPlan
      : undefined;
  const savedWorkspace = choices.find(
    (w) => w.workspaceId === savedDraft?.context.workspaceId,
  );
  const workspace = workspaceSelection
    ? (choices.find((item) => item.workspaceId === workspaceSelection)
        ?.workspaceId ?? "")
    : (savedWorkspace?.workspaceId ??
      (choices.length === 1 ? choices[0].workspaceId : ""));
  const unavailableWorkspace =
    workspaces.isSuccess && !!workspaceSelection && !workspace;
  const savedChoices = useQuery({
    queryKey: [...key, "preparation-choices", workspace, exportId.trim()],
    enabled:
      enabled &&
      showPackage &&
      canEdit &&
      assessmentReady &&
      !!actorKey &&
      !!workspace &&
      exportValid,
    staleTime: 0,
    retry: false,
    queryFn: () =>
      readPreparationChoices(migrationId, workspace, exportId.trim()),
  });
  // A failed refresh can leave a previously successful result in the cache.
  const available = savedChoices.isSuccess ? savedChoices.data : undefined;
  // Prefer the saved draft over a newer suggestion only on first entry.
  // Refetch that exact export before exposing its images or claim candidates.
  const savedExport =
    savedDraft?.context.workspaceId === workspace
      ? savedDraft.context.sourcePreparation?.exportId
      : undefined;
  const preferSaved =
    showPackage &&
    step === 0 &&
    !mappingExport &&
    !exportId &&
    !savedChoices.isFetching &&
    !plans.isFetching &&
    !workspaces.isFetching &&
    savedExport &&
    available?.selectedExportId !== savedExport &&
    available?.exports.some((item) => item.exportId === savedExport);
  useEffect(() => {
    if (preferSaved && savedExport) setExportId(savedExport);
  }, [preferSaved, savedExport]);
  const selectedExportId = exportId.trim() || available?.selectedExportId || "";
  // The default export is the newest eligible one and can change on a refetch.
  // Never carry mappings over to a replacement workspace or export.
  const exportChanged =
    !!mappingExport && !!available && mappingExport !== selectedExportId;
  useEffect(() => {
    if (!showPackage || (!unavailableWorkspace && !exportChanged)) return;
    clearMappings();
    setExportId("");
    setStep(0);
    if (exportChanged)
      setError(
        "The suggested export changed. Review the export before mapping images and claims again.",
      );
  }, [showPackage, unavailableWorkspace, exportChanged]);
  const choicesError = savedChoices.isError
    ? normalizeApiError(savedChoices.error)
    : null;
  const staleTarget = choicesError?.code === "VALIDATION_TARGET_STALE";
  const manualFallback =
    !!exportId.trim() &&
    available === undefined &&
    ["INVALID_RESPONSE", "VALIDATION_CHOICES_TIMEOUT"].includes(
      choicesError?.code ?? "",
    );
  useEffect(() => {
    if (staleTarget || (savedChoices.isError && !manualFallback)) setStep(0);
    else setRecoveryError("");
  }, [staleTarget, savedChoices.isError, manualFallback]);
  async function reassessAndRetry() {
    if (
      !onReassessTarget ||
      !canEdit ||
      !staleTarget ||
      busy ||
      savedChoices.isFetching
    )
      return;
    setBusy(true);
    setReassessing(true);
    setError("");
    setRecoveryError("");
    try {
      await onReassessTarget();
      // Recheck this workspace and export even if the migration version did not change.
      const [result] = await Promise.all([
        savedChoices.refetch(),
        plans.refetch(),
      ]);
      if (
        result.isError &&
        normalizeApiError(result.error).code === "VALIDATION_TARGET_STALE"
      ) {
        setRecoveryError(
          "Target evidence is still out of date. Check the target connector and wait for a fresh inventory report before reassessing.",
        );
      }
    } catch (e) {
      setRecoveryError(normalizeApiError(e).message);
    } finally {
      setReassessing(false);
      setBusy(false);
    }
  }
  const guidedChoices =
    available?.selectedExportId === selectedExportId ? available : undefined;
  const resolvedImages = guidedChoices
    ? guidedChoices.images.map(({ sourceImage, suggestedRepository }) => ({
        sourceImage,
        targetRepository:
          imageOverrides[sourceImage] ?? suggestedRepository ?? "",
      }))
    : imageRows;
  const activeImage =
    step === 1 && guidedChoices
      ? resolvedImages.find((row) => row.sourceImage === imageKey)
      : undefined;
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
  const packageDraft =
    currentPlan?.status === "DRAFT" &&
    currentPlan.context.workspaceId === workspace &&
    currentPlan.context.sourcePreparation?.exportId === selectedExportId
      ? currentPlan
      : undefined;
  const candidates = guidedChoices?.claimCandidates ?? [];
  const claimReview = reviewClaims(claimRows, candidates);
  const missingPVCs =
    packageDraft?.context.sourcePreparation?.coverage.resourceFindings.filter(
      (r) =>
        r.kind === "PersistentVolumeClaim" &&
        r.blockers.includes("SELECTED_DEFINITION_MISSING"),
    ) ?? [];
  const unboundMissing = missingPVCs.filter(
    (r) => !claimReview.bound.has(r.namespace + "/" + r.name),
  );
  // An apparent name match can be a standalone PVC. This acknowledgement
  // never changes API inputs or exempts a claim from server validation.
  const standaloneKey = JSON.stringify([
    key,
    workspace,
    selectedExportId,
    packageDraft?.planId,
    claimReview.pending,
  ]);
  const pendingReview =
    claimReview.pending.length > 0 && standaloneReview !== standaloneKey;
  const needsClaimReview = pendingReview || claimReview.conflicts.size > 0;
  const packageReady =
    plans.isSuccess &&
    workspaces.isSuccess &&
    !!workspace &&
    !exportChanged &&
    !preferSaved &&
    !plans.isFetching &&
    !workspaces.isFetching;
  const canCreatePreview =
    packageReady &&
    (!savedChoices.isError || manualFallback) &&
    !!selectedExportId &&
    exportValid &&
    imagesValid &&
    claimsValid &&
    !needsClaimReview &&
    !unboundMissing.length &&
    !savedChoices.isFetching &&
    storageReviewPending === 0;
  const targetPreview: z.infer<typeof draftMappings> = {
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
  };
  const savedInputs = currentPlan?.context.targetMappingSelection;
  const sameDraft =
    packageDraft &&
    savedInputs &&
    mappingKey(savedInputs) === mappingKey(targetPreview);
  const revisedDraft = packageDraft && savedInputs && !sameDraft;
  const replay = guidedChoices?.replaySummary;
  const recheckExclusions =
    sameDraft &&
    replay &&
    replay.excluded > 0 &&
    !currentPlan.context.sourcePreparation?.coverage.historicalJobExclusions &&
    currentPlan.context.sourcePreparation?.coverage.resourceFindings.some(
      (r) =>
        r.kind === "Job" && r.blockers.includes("SELECTED_DEFINITION_MISSING"),
    );
  // Preserve read-only access to a matching draft even if no candidates
  // can be recovered. Never POST known gaps through the recheck action.
  // Unsealed drafts retain the preparation result. Reading the draft again
  // cannot update that snapshot after a validator has recovered.
  const recheckValidator =
    sameDraft &&
    !packageDraft.planDigest &&
    validatorBlocker(packageDraft.context.admissionPreparationBlocker);
  const recheckExpired =
    sameDraft &&
    packageDraft.admissionReadiness?.blocker === "VALIDATION_PLAN_EXPIRED";
  const openSaved = sameDraft && onView;
  const returnToClaims =
    needsClaimReview || (unboundMissing.length > 0 && !openSaved);
  async function createDraft(preview: boolean) {
    if (
      !enabled ||
      !canEdit ||
      !assessmentReady ||
      !packageReady ||
      busy ||
      staleTarget ||
      savedChoices.isFetching ||
      !exportValid ||
      (preview && !canCreatePreview)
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
              ...(preview ? { targetPreview } : {}),
            },
            { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
          )
        ).data,
      );
      await cache.invalidateQueries({ queryKey: key });
      onView?.("plan");
    } catch (e) {
      const failure = normalizeApiError(e);
      if (failure.code === "VALIDATION_TARGET_STALE") {
        setStep(0);
        const result = await savedChoices.refetch();
        if (result.isSuccess)
          setError(
            "The target evidence changed. Review the export and package again before creating a draft.",
          );
      } else setError(failure.message);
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
    if (action === "submit" && (!canEdit || !canRequestStaging(detail))) return;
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
        <h4 className={ui.heading}>
          {staging ? (
            <Rocket size={18} aria-hidden />
          ) : observe ? (
            <Eye size={18} aria-hidden />
          ) : (
            <FileCheck2 size={18} aria-hidden />
          )}
          {staging
            ? stage
              ? stage.status === "APPROVED" &&
                stage.nextAction === "execute" &&
                canEdit
                ? "Ready for deployment"
                : stage.status === "SUBMITTED" &&
                    stage.nextAction === "approve" &&
                    canApprove
                  ? "Review workload staging"
                  : stage.status === "SUBMITTED"
                    ? "Waiting for staging approval"
                    : stage.status === "RUNNING"
                      ? "Staging workloads"
                      : stage.status === "RECONCILIATION_REQUIRED"
                        ? "Reconcile an uncertain creation"
                        : stage.status === "CLEANUP_REQUIRED"
                          ? "Review required cleanup"
                          : "Workload staging"
              : canEdit && canRequestStaging(detail)
                ? "Submit the staging request"
                : architectReview
                  ? "Awaiting the Cloud Engineer’s staging request"
                  : preflightPending(detail)
                    ? "Staging preflight in progress"
                    : "Check staging prerequisites"
            : observe
              ? latest?.status === "PASSED"
                ? "Runtime verified"
                : latest?.status === "FAILED"
                  ? "Runtime needs attention"
                  : latest
                    ? "Verifying staged workloads"
                    : "Verify staged workloads"
              : "Original staging record"}
        </h4>
        {current &&
          staging &&
          (!stage ||
            ["SUBMITTED", "APPROVED", "QUEUED", "RUNNING"].includes(
              stage.status,
            )) && (
            <WorkflowSteps
              staging
              phase={
                stage
                  ? stage.status === "SUBMITTED"
                    ? 2
                    : 3
                  : preflight?.status === "COMPLETED"
                    ? 1
                    : 0
              }
            />
          )}
        {current && !detail.planDigest && (
          <p role="alert">
            A sealed validation plan is required before continuing.
          </p>
        )}
        {staging &&
          !stage &&
          preflight?.status === "COMPLETED" &&
          canEdit &&
          (!detail.stagingExecutionAvailable || !detail.stagingCanSubmit) && (
            <p role="status">
              Staging submission is unavailable. Review preflight results and
              refresh the current authorization.
            </p>
          )}
        {!stage && !staging && (
          <p>No staging record is available for this plan.</p>
        )}
        {staging && (
          <>
            <p>{stagingInstructions(detail, architectReview)}</p>
            <RecordFields
              items={[
                [
                  "Preflight",
                  preflight ? <State value={preflight.status} /> : "Not run",
                ],
                ["Preflight expires", evidenceDeadline(preflight?.expiresAt)],
                ["Readiness", preflightLabel(detail)],
              ]}
            />
            {preflight && (
              <details>
                <summary>Preflight details</summary>
                <RecordFields
                  items={[
                    ["Job ID", preflight.jobId],
                    ["Plan", detail.planId],
                    [
                      "Target",
                      current ? targetName : detail.context.targetClusterId,
                    ],
                    ["Expires", evidenceDeadline(preflight.expiresAt)],
                  ]}
                />
              </details>
            )}
            {detail.validationRun?.admissionFindings.length ? (
              <details>
                <summary>
                  Inspect {detail.validationRun.admissionFindings.length}{" "}
                  admission resources
                </summary>
                <p>
                  Resources from the dry run. Check creation receipts for actual
                  staging outcomes.
                </p>
                <EvidenceTable
                  title="Admission resources"
                  rows={detail.validationRun.admissionFindings.map((f) => ({
                    ...f.resource,
                    status: f.outcome,
                    key: f.taskId,
                    detail: f.reason,
                  }))}
                />
              </details>
            ) : null}
            {detail.stagingReadiness && !stage && (
              <ul className={admission.evidenceList}>
                {detail.stagingReadiness.blockers.map((blocker) => (
                  <li key={blocker}>
                    {stagingCheckLabel(blocker, claimCount)}
                  </li>
                ))}
              </ul>
            )}
            {!view && current && preflightControls(detail)}
          </>
        )}
        {stage && (
          <>
            <details open={staging || undefined} key={view ?? "all"}>
              <summary>
                {staging
                  ? "Deployment details"
                  : "Original staging authorization and counts"}
              </summary>{" "}
              <Facts
                entries={[
                  ["Expected creates", stage.expectedResources],
                  ["Confirmed creates", created],
                  ["Unconfirmed intents", receipts.length - created],
                ]}
              />
              <RecordFields
                items={[
                  [
                    "Target cluster",
                    current ? targetName : detail.context.targetClusterId,
                  ],
                  [
                    "Namespaces",
                    current
                      ? namespaces.join(", ") || "See submitted scope"
                      : Array.from(
                          new Set(receipts.map((r) => r.resource.namespace)),
                        ).join(", ") || "See historical scope",
                  ],
                  [
                    staging ? "Staging status" : "Original staging status",
                    <State value={stage.status} />,
                  ],
                  ["Submitted by", stage.submittedBy],
                  ["Independent approval", stage.approvedBy ?? "Pending"],
                  ["Staging deadline", evidenceDeadline(stage.expiresAt)],
                ]}
              />
              <details>
                <summary>Staging authorization</summary>
                <RecordFields
                  items={[
                    ["Staging ID", stage.stageId],
                    ["Version", stage.version],
                    ["Target evidence", stage.targetEvidenceReference],
                    [
                      "Digest",
                      <Reference
                        value={stage.stageDigest}
                        label="stage digest"
                      />,
                    ],
                  ]}
                />
              </details>
            </details>{" "}
            {staging && current && !view && stageControls(detail)}
            {[
              "RECONCILIATION_REQUIRED",
              "CLEANUP_REQUIRED",
              "VERIFICATION_PENDING",
            ].includes(stage.status) &&
              (!observe ||
                !latest ||
                stage.status !== "VERIFICATION_PENDING") && (
                <p role="alert">
                  {stage.status === "VERIFICATION_PENDING"
                    ? "Do not retry deployment. The original staging record is unchanged by a later read-only observation."
                    : "Do not retry. Review recorded intents and target ownership before recovery."}
                </p>
              )}
            {observe &&
              verification &&
              !verification.latest &&
              !stage.canVerify && (
                <p role="status">
                  The service has not authorized a new observation. Check the
                  original receipts and refresh verification eligibility.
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
                    <details>
                      <summary>Verification record</summary>
                      <RecordFields
                        items={[
                          ["Requested", evidenceDeadline(latest.requestedAt)],
                          ["Expires", evidenceDeadline(latest.expiresAt)],
                          ["Observed", evidenceDeadline(latest.observedAt)],
                          [
                            "Report digest",
                            latest.reportDigest ? (
                              <Reference
                                value={latest.reportDigest}
                                label="report digest"
                              />
                            ) : (
                              "Pending"
                            ),
                          ],
                        ]}
                      />
                    </details>
                    {latest.status === "FAILED" && (
                      <p role="alert">
                        The latest observation failed. Inspect reported
                        resources and original receipts before considering
                        another check.
                      </p>
                    )}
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
                      <EvidenceTable
                        title="Runtime observations"
                        rows={[
                          ...latest.report.resources,
                          ...latest.report.controllerManagedClaims,
                        ].map((item) => ({
                          ...item,
                          key: JSON.stringify([
                            item.apiVersion,
                            item.kind,
                            item.namespace,
                            item.name,
                          ]),
                          detail: (
                            <RecordFields
                              items={[
                                ["API version", item.apiVersion],
                                [
                                  "Observed",
                                  evidenceDeadline(latest.observedAt),
                                ],
                                ["State", item.status],
                              ]}
                            />
                          ),
                        }))}
                      />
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
                {(!view || !current) && stage.canVerify && canEdit && (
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
                <EvidenceTable
                  title="Creation records"
                  rows={stage.receipts.map((receipt) => ({
                    ...receipt.resource,
                    key: receipt.taskId,
                    status: receipt.status,
                    detail: (
                      <RecordFields
                        items={[
                          ["Task", receipt.taskId],
                          ["API version", receipt.resource.apiVersion],
                          ["UID", receipt.uid ?? "Pending"],
                          [
                            "Receipt",
                            receipt.status === "INTENT"
                              ? "Unconfirmed. Reconcile target ownership before any retry."
                              : "Creation recorded",
                          ],
                        ]}
                      />
                    ),
                  }))}
                />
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
                <EvidenceTable
                  title="Original staging observations"
                  rows={[
                    ...stage.runtimeReport.resources,
                    ...stage.runtimeReport.controllerManagedClaims,
                  ].map((item) => ({
                    ...item,
                    key: JSON.stringify([
                      item.apiVersion,
                      item.kind,
                      item.namespace,
                      item.name,
                    ]),
                    detail: (
                      <small>
                        {item.apiVersion} · {stage.runtimeReport?.healthScope}
                      </small>
                    ),
                  }))}
                />
              </>
            )}
          </>
        )}
      </section>
    );
  }
  function preflightControls(detail: z.infer<typeof planSchema>) {
    if (
      !canEdit ||
      detail.status !== "COMPLETED" ||
      !detail.stagingPreflightAvailable ||
      detail.stagingExecution
    )
      return null;
    const showPreflight = !["QUEUED", "RUNNING", "COMPLETED"].includes(
      detail.stagingPreflight?.status ?? "",
    );
    return (
      <>
        {showPreflight && (
          <button
            type="button"
            className={flow.primary}
            disabled={busy || !detail.planDigest}
            onClick={() => void changeStage(detail, "preflight")}
          >
            <ClipboardCheck size={16} aria-hidden /> Run staging preflight
          </button>
        )}
        {canRequestStaging(detail) && (
          <button
            type="button"
            className={flow.primary}
            disabled={busy || !detail.planDigest}
            onClick={() => void changeStage(detail, "submit")}
          >
            <ClipboardCheck size={16} aria-hidden /> Submit workload staging for
            approval
          </button>
        )}
      </>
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
        {stage.canCancel && canEdit && (
          <button
            type="button"
            disabled={busy || !detail.planDigest}
            onClick={() => setDialog({ type: "stage", record: detail })}
          >
            Cancel staging
          </button>
        )}
        {stage.status === "SUBMITTED" &&
          stage.nextAction === "approve" &&
          canApprove && (
            <button
              type="button"
              disabled={busy || !detail.planDigest}
              className={flow.primary}
              onClick={() => void changeStage(detail, "approve")}
            >
              <ShieldCheck size={16} aria-hidden /> Approve workload staging
            </button>
          )}
        {stage.status === "APPROVED" &&
          stage.nextAction === "execute" &&
          canEdit && (
            <button
              type="button"
              disabled={busy || !detail.planDigest}
              className={flow.primary}
              onClick={() => setDialog({ type: "deploy", record: detail })}
            >
              <Rocket size={16} aria-hidden /> Deploy approved workloads
            </button>
          )}
      </div>
    );
  }
  function decisionFor(plan: z.infer<typeof planSchema>, current: boolean) {
    const expected = {
      DRAFT: "submit",
      SUBMITTED: "approve",
      APPROVED: "execute",
    }[plan.status];
    const preview = plan.context.sourcePreparation?.targetPreview;
    const awaitingAdmission = ["SUBMITTED", "APPROVED"].includes(plan.status);
    const previousContext =
      plan.context.migrationVersion !== version ||
      plan.context.targetClusterId !== targetId;
    const blocker =
      plan.admissionReadiness?.blocker ??
      (awaitingAdmission && previousContext
        ? "VALIDATION_CONTEXT_CHANGED"
        : undefined) ??
      plan.context.admissionPreparationBlocker ??
      (plan.status === "DRAFT" &&
      preview?.status === "OFFLINE_TARGET_PACKAGE_BLOCKED"
        ? preview.reason
        : undefined);
    const action =
      current &&
      !blocker &&
      plan.planDigest &&
      plan.admissionAction === expected &&
      (plan.admissionAction === "approve" ? canApprove : canEdit)
        ? plan.admissionAction
        : undefined;
    const blockerMessage = blocker
      ? (admissionBlockers[blocker] ??
        previewNextActions[blocker] ??
        `Admission blocked: ${blocker.replaceAll("_", " ").toLowerCase()}.`)
      : undefined;

    return { action, blocker, blockerMessage, awaitingAdmission };
  }
  function planControls(plan: z.infer<typeof planSchema>) {
    const { action } = decisionFor(plan, true);
    return (
      (action || (canEdit && plan.status === "DRAFT")) && (
        <div className={admission.actions}>
          {canEdit && plan.status === "DRAFT" && (
            <button
              type="button"
              disabled={busy}
              onClick={() => setDialog({ type: "draft", record: plan })}
            >
              Cancel draft
            </button>
          )}
          {action && (
            <button
              className={flow.primary}
              type="button"
              disabled={busy || plans.isFetching}
              onClick={() => void changePlan(plan, action)}
            >
              {action === "execute" ? (
                <Play size={16} aria-hidden />
              ) : (
                <ShieldCheck size={16} aria-hidden />
              )}
              {action === "submit"
                ? "Submit admission plan for approval"
                : admissionActionLabels[action]}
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
    const { action, awaitingAdmission, blocker, blockerMessage } = decisionFor(
      plan,
      current,
    );
    const next = blockerMessage
      ? "Admission blocked"
      : ({
          DRAFT: architectReview
            ? "Awaiting submission"
            : action === "submit"
              ? "Ready for submission"
              : !plan.planDigest
                ? "Draft requires preparation"
                : "Submission unavailable",
          SUBMITTED:
            action === "approve"
              ? "Review the admission plan"
              : "Awaiting Platform Architect approval",
          APPROVED:
            action === "execute"
              ? "Ready for the admission dry-run"
              : "Awaiting the Cloud Engineer",
          QUEUED: "Admission dry-run queued",
          COMPLETED: "Admission dry-run completed",
          FAILED: "Admission dry-run failed",
          CLEANUP_REQUIRED: "Cleanup required",
        }[plan.status] ?? "Admission plan");
    const ActionIcon = blockerMessage
      ? ShieldAlert
      : action === "execute"
        ? Play
        : action === "approve"
          ? ClipboardCheck
          : ShieldCheck;
    const coverage = plan.context.sourcePreparation?.coverage;
    const missing =
      coverage?.resourceFindings.filter((r) =>
        r.blockers.includes("SELECTED_DEFINITION_MISSING"),
      ) ?? [];
    const offlinePreview = plan.context.sourcePreparation?.targetPreview;
    const representedClaims = new Set(
      offlinePreview?.status === "OFFLINE_TARGET_PACKAGE_SNAPSHOT"
        ? offlinePreview.report.controllerManagedClaims?.map(
            (c) => c.namespace + "/" + c.name,
          )
        : [],
    );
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
          <div className={ui.between}>
            <span>Admission plan · {plan.planId}</span>
            <State value={plan.status} />
          </div>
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
                <h4>
                  {architectReview && plan.status !== "DRAFT"
                    ? "Submitted scope"
                    : "Plan details"}
                </h4>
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
                  {coverage?.historicalJobExclusions?.length &&
                  workloadCount !== undefined ? (
                    <>
                      <div>
                        <dt>Historical Jobs excluded</dt>
                        <dd>{coverage.historicalJobExclusions.length}</dd>
                      </div>
                      <div>
                        <dt>Eligible for replay</dt>
                        <dd>
                          {workloadCount -
                            coverage.historicalJobExclusions.length}
                        </dd>
                      </div>
                    </>
                  ) : null}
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
                <details>
                  <summary>Inspect the admission plan</summary>
                  <RecordFields
                    items={[
                      ["Plan version", plan.version],
                      ["Migration version", plan.context.migrationVersion],
                      ["Workspace", plan.context.workspaceId],
                      ["Target registration", plan.context.targetClusterId],
                      [
                        "Plan digest",
                        plan.planDigest ? (
                          <Reference
                            value={plan.planDigest}
                            label="plan digest"
                          />
                        ) : (
                          "Unavailable"
                        ),
                      ],
                    ]}
                  />
                </details>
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
                  {action === "approve" ? "Approval decision" : "Next action"}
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
                {current && validatorBlocker(blocker) && (
                  <details ref={validatorDetails} key={blocker}>
                    <summary>Target validator checks</summary>
                    <p>
                      Ask the platform operator to verify the validator
                      registration, authorized namespaces, readiness and worker
                      heartbeat for {targetName}.
                    </p>
                    {plan.admissionReadiness?.blocker ? (
                      <p>
                        Check validator readiness again after the worker
                        recovers. This reads the current admission decision
                        without changing the plan.
                      </p>
                    ) : (
                      <p>
                        This result was recorded when this draft was created.
                        Refreshing admission status cannot renew the worker or
                        update the saved result.
                      </p>
                    )}
                  </details>
                )}
                {actionError?.planId === plan.planId && (
                  <p className={admission.blocker} role="alert">
                    {actionError.message}
                    {actionError.correlationId && (
                      <> Reference {actionError.correlationId}.</>
                    )}
                  </p>
                )}
                {!blockerMessage && (
                  <p>
                    {plan.status === "SUBMITTED"
                      ? "An independent Platform Architect approves this plan for a dry-run only."
                      : plan.status === "DRAFT"
                        ? architectReview
                          ? "The Cloud Engineer must submit a prepared plan before you can review it."
                          : action === "submit"
                            ? "Submit this plan to a Platform Architect for an admission dry-run. Staging requires separate approval."
                            : !plan.planDigest
                              ? "This draft has no sealed plan digest. Review the evidence and prepare a target package before submission."
                              : "Refresh the plan and check your permission to submit it."
                        : plan.status === "APPROVED"
                          ? "The Cloud Engineer runs the approved admission check without creating workloads."
                          : "Review the recorded results before continuing."}
                  </p>
                )}
                {incompleteScope(plan) && missing.length > 0 && (
                  <div className={admission.missing}>
                    <strong>Missing source definitions</strong>
                    <ul>
                      {missing.map((r) => (
                        <li
                          key={JSON.stringify([
                            r.apiVersion,
                            r.kind,
                            r.namespace,
                            r.name,
                          ])}
                        >
                          {r.kind} · {r.namespace && r.namespace + "/"}
                          {r.name}
                        </li>
                      ))}
                    </ul>
                    {missing.some((r) => r.kind === "Job") && (
                      <p>
                        Check whether each Job is a historical CronJob run or
                        needs a separate manifest.
                      </p>
                    )}
                    {canEdit &&
                    missing.every((r) => r.kind === "PersistentVolumeClaim") &&
                    plan.context.targetMappingSelection ? (
                      <p>
                        This draft contains{" "}
                        {
                          plan.context.targetMappingSelection.claimBindings
                            .length
                        }{" "}
                        StatefulSet claim bindings.{" "}
                        {editingPlan === plan.planId && revisedDraft
                          ? "Your package edits are still in Preview. Create a revised validation draft to save them."
                          : "Review the missing claims against their StatefulSet templates or source files."}
                      </p>
                    ) : (
                      canEdit &&
                      onScope && (
                        <button
                          type="button"
                          className={ui.link}
                          disabled={busy}
                          onClick={onScope}
                        >
                          <FileCheck2 size={15} aria-hidden /> Review migration
                          scope
                        </button>
                      )
                    )}
                  </div>
                )}
                {!view && planControls(plan)}
              </div>
            </div>
            <WorkflowSteps
              phase={phase}
              blocked={
                Boolean(blockerMessage) ||
                (plan.status === "DRAFT" && !plan.planDigest)
              }
            />
          </>
        ) : (
          <>
            <p>
              <strong>{plan.status.replaceAll("_", " ")}</strong> ·{" "}
              {plan.planId}
            </p>
            <p>Previous plan · retained for reference.</p>
            <details>
              <summary>Inspect historical plan</summary>
              <RecordFields
                items={[
                  ["Plan version", plan.version],
                  ["Migration version", plan.context.migrationVersion],
                  ["Target ID", plan.context.targetClusterId],
                  ["Workspace", plan.context.workspaceId],
                  ["Submitted by", plan.submittedBy],
                  ["Plan digest", plan.planDigest],
                  [
                    "Sealed plan expires",
                    evidenceDeadline(plan.admissionReadiness?.planExpiresAt),
                  ],
                  [
                    "Evidence expires",
                    evidenceDeadline(
                      plan.admissionReadiness?.targetEvidenceExpiresAt,
                    ),
                  ],
                ]}
              />
            </details>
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
        {(!current || (showRun && !(view === "staging" && onView))) &&
          admissionResultStatuses.includes(plan.status) && (
            <button
              className={ui.link}
              type="button"
              onClick={() => {
                if (resultPlanId === plan.planId) {
                  void planDetail.refetch();
                } else {
                  setReviewedPlanId(plan.planId);
                }
              }}
            >
              <RefreshCw size={15} aria-hidden />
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
          <details
            className={admission.evidence}
            open={!blockerMessage || undefined}
          >
            <summary>
              Preparation requirements ({preparationBlockers.length})
            </summary>
            <ul className={admission.evidenceList}>
              {preparationBlockers.map((blocker) => (
                <li key={blocker}>
                  {blocker.replaceAll("_", " ").toLowerCase()}
                </li>
              ))}
            </ul>
          </details>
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
                  {architectReview && plan.status !== "DRAFT"
                    ? "Submitted evidence"
                    : "Source preparation snapshot"}{" "}
                  · {coverage.admissionShapeVerified} /{" "}
                  {coverage.selectedResources -
                    (coverage.historicalJobExclusions?.length ?? 0) -
                    representedClaims.size -
                    coverage.targetPrerequisiteCount}{" "}
                  definitions verified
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
                {coverage.historicalJobExclusions?.map(({ job, parent }) => (
                  <p key={job.namespace + "/" + job.name}>
                    Excluded historical Job {job.namespace}/{job.name} ·
                    Retained CronJob {parent.name}
                  </p>
                ))}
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
                  {Object.entries(coverage.blockers).map(([code, count]) => {
                    const remaining =
                      code === "SELECTED_DEFINITION_MISSING"
                        ? count - representedClaims.size
                        : count;
                    return (
                      remaining > 0 && (
                        <li key={code}>
                          {code.replaceAll("_", " ").toLowerCase()} ({remaining}
                          )
                        </li>
                      )
                    );
                  })}
                </ul>
                <ul>
                  {coverage.resourceFindings
                    .filter(
                      (r) =>
                        r.blockers.length > 0 &&
                        !(
                          r.kind === "PersistentVolumeClaim" &&
                          r.blockers.length === 1 &&
                          r.blockers[0] === "SELECTED_DEFINITION_MISSING" &&
                          representedClaims.has(r.namespace + "/" + r.name)
                        ),
                    )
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

  const runDetail =
    planDetail.data?.planId === currentRunPlanId ? planDetail.data : undefined;
  function restoreMappings(
    planId: string,
    selection: z.infer<typeof draftMappings>,
  ) {
    clearMappings();
    setImageOverrides(
      Object.fromEntries(
        selection.images.map((i) => [i.sourceImage, i.targetRepository]),
      ),
    );
    setImageRows(selection.images);
    setClaimRows(
      selection.claimBindings.map((c) => ({
        ...c,
        ordinal: String(c.ordinal),
      })),
    );
    setEditingPlan(planId);
  }

  function continueToImages() {
    // Resume only an exact draft match on first entry. Back must keep local edits.
    if (
      packageDraft &&
      savedInputs &&
      !editingPlan &&
      !claimRows.length &&
      !imageRows.length &&
      !Object.keys(imageOverrides).length
    ) {
      restoreMappings(packageDraft.planId, savedInputs);
    }
    setWorkspace(workspace);
    setMappingExport(selectedExportId);
    setError("");
    setStep(1);
  }

  function reviewSavedPackage(plan: PlanDetail, destination: number) {
    const selection = plan.context.targetMappingSelection;
    const source = plan.context.sourcePreparation;
    if (
      !canEdit ||
      !onView ||
      !selection ||
      !source ||
      !assessmentReady ||
      busy
    )
      return;
    if (editingPlan !== plan.planId || packageDraft?.planId !== plan.planId) {
      setWorkspace(plan.context.workspaceId);
      setExportId(source.exportId);
      restoreMappings(plan.planId, selection);
    }

    setStep(destination);
    onView("package");
  }
  async function reassessAdmissionTarget() {
    if (!onReassessTarget || !canEdit || busy) return;
    setBusy(true);
    setError("");
    try {
      await onReassessTarget();
      await plans.refetch({ throwOnError: true });
      onView?.("target");
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setBusy(false);
    }
  }
  function recoveryAction(plan: PlanDetail) {
    const reason = decisionFor(plan, true).blocker ?? "";
    if (validatorBlocker(reason)) {
      if (plan.admissionReadiness?.blocker) return;
      return {
        label:
          reason === "VALIDATION_EXECUTOR_EVIDENCE_STALE"
            ? "Review validator readiness"
            : "Review validator registration",
        run: () => {
          const details = validatorDetails.current;
          if (details) {
            details.open = true;
            details.querySelector("summary")?.focus();
          }
        },
      };
    }
    if (reason === "VALIDATION_TARGET_STALE")
      return onReassessTarget && assessmentReady
        ? { label: "Reassess target", run: reassessAdmissionTarget }
        : {
            label: "Review target compatibility",
            run: () => onView?.("target"),
          };
    if (
      [
        "VALIDATION_TARGET_EVIDENCE_CHANGED",
        "VALIDATION_CONTEXT_CHANGED",
        "TARGET_REGISTRATION_CHANGED",
      ].includes(reason)
    )
      return {
        label: "Review target compatibility",
        run: () => onView?.("target"),
      };
    if (reason === "VALIDATION_PLAN_EXPIRED")
      return assessmentReady &&
        plan.context.targetMappingSelection &&
        plan.context.sourcePreparation
        ? {
            label: "Review saved package",
            run: () => reviewSavedPackage(plan, 3),
          }
        : {
            label: "Review target compatibility",
            run: () => onView?.("target"),
          };
    if (plan.status !== "DRAFT") return;
    const missing =
      plan.context.sourcePreparation?.coverage.resourceFindings.filter((r) =>
        r.blockers.includes("SELECTED_DEFINITION_MISSING"),
      ) ?? [];
    const selection = plan.context.targetMappingSelection;
    const source = plan.context.sourcePreparation;
    const legacyJobReview =
      incompleteScope(plan) &&
      !source?.coverage.historicalJobExclusions &&
      missing.some((r) => r.kind === "Job") &&
      missing.every(
        (r) => r.kind === "Job" || r.kind === "PersistentVolumeClaim",
      );
    const needsFiles =
      incompleteScope(plan) &&
      missing.some((r) => r.kind !== "PersistentVolumeClaim");
    if (needsFiles && !legacyJobReview && onFiles)
      return { label: "Resolve missing definitions", run: onFiles };
    if (/STORAGE_MAPPING|PVC_/.test(reason) && onStorage)
      return { label: "Review storage mappings", run: onStorage };
    const claims =
      /^STATEFULSET_/.test(reason) ||
      (incompleteScope(plan) &&
        missing.some((r) => r.kind === "PersistentVolumeClaim"));
    const images = /IMAGE_|^PUBLICATION_DESTINATION/.test(reason);
    if (
      (claims || images || legacyJobReview) &&
      assessmentReady &&
      selection &&
      source &&
      onView
    )
      return {
        label: legacyJobReview
          ? "Review saved package"
          : claims
            ? "Review claim bindings"
            : "Review image mappings",
        run: () => {
          reviewSavedPackage(
            plan,
            legacyJobReview && !claims ? 3 : claims ? 2 : 1,
          );
        },
      };
    if (incompleteScope(plan) && onFiles)
      return { label: "Resolve missing definitions", run: onFiles };
  }
  const recovery = currentPlan && recoveryAction(currentPlan);
  const blocker = currentPlan && decisionFor(currentPlan, true).blocker;
  const liveValidator = validatorBlocker(
    currentPlan?.admissionReadiness?.blocker,
  );
  const savedValidatorDraft =
    view === "plan" &&
    canEdit &&
    assessmentReady &&
    onView &&
    currentPlan?.status === "DRAFT" &&
    validatorBlocker(blocker) &&
    !currentPlan.admissionReadiness?.blocker &&
    currentPlan.context.targetMappingSelection &&
    currentPlan.context.sourcePreparation
      ? currentPlan
      : undefined;
  const needsPackage =
    !currentPlan ||
    (blocker
      ? /^(PUBLICATION_|VALIDATION_|PREPARATION_)?EXPORT_/.test(blocker)
      : currentPlan.status === "DRAFT" && !currentPlan.planDigest);

  function footerHint() {
    if (view === "plan") {
      if (liveValidator)
        return plans.isFetching
          ? "Checking the current admission decision…"
          : "Check again after the platform operator verifies the validator.";
      if (validatorBlocker(blocker))
        return "This draft records the validator status at preparation time.";
      if (blocker) return "Resolve the reported blockers before continuing.";
      if (currentPlan?.status === "DRAFT" && !currentPlan.planDigest)
        return "A prepared admission plan is required for submission.";
      if (currentPlan?.status === "SUBMITTED")
        return decisionFor(currentPlan, true).action === "approve"
          ? "Review the submitted plan before approval."
          : "Waiting for independent admission approval.";
      if (currentPlan?.status === "APPROVED")
        return "The admission dry run checks resources without creating them.";
      if (currentRunPlanId) return "Review the dry-run results before staging.";
      return "Admission does not create workloads.";
    }
    if (
      view === "results" &&
      runDetail?.status === "COMPLETED" &&
      runDetail.stagingPreflightAvailable
    )
      return "Review findings before continuing to workload staging.";
    if (
      view === "staging" &&
      runDetail?.stagingPreflightAvailable &&
      runDetail.status === "COMPLETED"
    ) {
      const stage = runDetail.stagingExecution;
      if (stage?.status === "SUBMITTED")
        return canApprove && stage.nextAction === "approve"
          ? "Review the staging request before approval."
          : "Waiting for independent staging approval.";
      if (stage?.nextAction === "execute" && canEdit)
        return "Confirm the approved workload set before deployment.";
      if (stage?.receipts.length)
        return "Inspect creation receipts before runtime verification.";
      if (stage) return "Check the latest staging status before continuing.";
      if (canEdit && canRequestStaging(runDetail))
        return "Submit staging for separate approval.";
      if (preflightPending(runDetail))
        return "Preflight is in progress. Refresh to check readiness.";
      if (runDetail.stagingPreflight?.status === "COMPLETED")
        return "Review staging readiness and any remaining blockers.";
      return canEdit
        ? "Check staging prerequisites before submitting for approval."
        : "Waiting for the Cloud Engineer to complete preflight.";
    }
    if (view === "receipts" && runDetail?.stagingExecution)
      return "Review the recorded outcomes, then inspect runtime evidence.";
    if (view === "verification") return "Verification is read-only.";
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
      {dialog && (
        <Confirmation
          key={dialog.type}
          title={
            dialog.type === "deploy"
              ? "Confirm workload deployment"
              : dialog.type === "draft"
                ? "Cancel this validation draft?"
                : "Cancel the staging request?"
          }
          close={() => setDialog(null)}
          action={
            dialog.type === "deploy"
              ? "Deploy approved workloads"
              : dialog.type === "draft"
                ? "Cancel validation draft"
                : "Confirm cancellation"
          }
          confirm={() => {
            const { type, record } = dialog;
            setDialog(null);
            if (type === "draft") {
              if (
                enabled &&
                canEdit &&
                plans.isSuccess &&
                currentPlan?.status === "DRAFT" &&
                currentPlan.planId === record.planId &&
                currentPlan.version === record.version
              )
                void changePlan(currentPlan, "cancel");
              else setError("This draft changed. Review the current plan.");
              return;
            }
            const fresh = planDetail.data,
              stage = fresh?.stagingExecution,
              old = record.stagingExecution;
            if (
              !canEdit ||
              !enabled ||
              !plans.isSuccess ||
              !planDetail.isSuccess ||
              !fresh ||
              fresh.status !== "COMPLETED" ||
              !fresh.stagingPreflightAvailable ||
              fresh.planDigest !== record.planDigest ||
              fresh.planId !== currentPlan?.planId ||
              fresh.planId !== record.planId ||
              !stage ||
              !old ||
              stage.stageId !== old.stageId ||
              stage.version !== old.version ||
              stage.stageDigest !== old.stageDigest ||
              stage.status !== old.status ||
              (type === "deploy"
                ? stage.nextAction !== "execute"
                : !stage.canCancel)
            ) {
              setError(
                "Staging changed. Refresh and review the current authorization.",
              );
              return;
            }
            void changeStage(fresh, type === "deploy" ? "execute" : "cancel");
          }}
        >
          <p>
            {dialog.type === "deploy"
              ? "This creates approved workloads on the target cluster. This is not a dry run."
              : dialog.type === "draft"
                ? "The draft will be cancelled. Its validation history will remain available."
                : "This cancels the current staging request. Review the recorded evidence before continuing."}
          </p>
          <RecordFields
            items={[
              ["Target", targetName],
              ["Namespaces", namespaces.join(", ") || "See scope"],
              ["Plan", dialog.record.planId],
              ...(dialog.type !== "draft"
                ? ([
                    ["Staging ID", dialog.record.stagingExecution?.stageId],
                    [
                      "Expected creates",
                      dialog.record.stagingExecution?.expectedResources,
                    ],
                    [
                      "Approved by",
                      dialog.record.stagingExecution?.approvedBy ?? "Pending",
                    ],
                    [
                      "Deadline",
                      evidenceDeadline(
                        dialog.record.stagingExecution?.expiresAt,
                      ),
                    ],
                  ] as [string, ReactNode][])
                : []),
            ]}
          />
        </Confirmation>
      )}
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
          <div
            hidden={view === "package" || view === "target"}
            className={
              view && view !== "package" && view !== "target"
                ? ui.layout
                : ui.stack
            }
          >
            {savedValidatorDraft && (
              <aside
                className={`${ui.card} ${ui.savedPackage}`}
                aria-label="Saved deployment package"
              >
                <h3>
                  <Package size={18} aria-hidden /> Saved deployment package
                </h3>
                <p id={savedPackageHelp}>
                  Review the export, image mappings and claim bindings now
                  without changing this draft.
                </p>
                <button
                  type="button"
                  className={styles.secondary}
                  disabled={busy}
                  aria-describedby={savedPackageHelp}
                  onClick={() => reviewSavedPackage(savedValidatorDraft, 3)}
                >
                  Review saved package <ArrowRight size={16} aria-hidden />
                </button>
                <small>
                  Recheck only after the platform operator confirms the
                  validator is ready. Rechecking can create a new draft.
                </small>
              </aside>
            )}
            <div className={ui.stack}>
              {(showPlan || showRun) &&
                (currentPlan ? (
                  <section
                    className={admission.current}
                    aria-label="Current validation result"
                  >
                    <h4>
                      {view && showRun
                        ? view === "results"
                          ? "Admission dry-run results"
                          : view === "staging"
                            ? "Deployment readiness"
                            : view === "receipts"
                              ? "Creation receipts"
                              : "Runtime evidence"
                        : architectReview
                          ? "Admission plan review"
                          : currentPlan.status === "DRAFT"
                            ? "Validation draft"
                            : currentPlan.status === "SUBMITTED"
                              ? "Waiting for admission approval"
                              : currentPlan.status === "APPROVED"
                                ? "Run the approved dry-run"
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
              {view === "history" && plans.isSuccess && !history.length && (
                <section className={ui.card}>
                  No earlier validation plans for this migration.
                </section>
              )}
              {showHistory && history.length > 0 && view === "history" && (
                <details open className={admission.history}>
                  <summary>Validation history ({history.length})</summary>
                  {history.map((plan) => renderPlan(plan))}
                </details>
              )}
            </div>
            {view && view !== "package" && view !== "target" && (
              <aside
                className={ui.stack}
                aria-label={
                  view === "history" ? "Latest plan" : "Execution record"
                }
              >
                <section className={ui.card}>
                  <h3>
                    <ClipboardList size={18} aria-hidden />{" "}
                    {view === "history" ? "Latest plan" : "Execution record"}
                  </h3>
                  <RecordFields
                    items={[
                      ["Target", targetName],
                      ["Namespaces", namespaces.join(", ") || "See scope"],
                      [
                        "Admission status",
                        currentPlan?.status.replaceAll("_", " ") ??
                          "No current plan",
                      ],
                      ["Migration version", version],
                      ["Workloads", workloadCount],
                      ["Claims", claimCount],
                    ]}
                  />
                </section>
                <Guidance
                  title={
                    view === "history"
                      ? "Historical evidence"
                      : view === "verification"
                        ? "Read-only check"
                        : view === "receipts"
                          ? "Creation evidence"
                          : view === "staging"
                            ? "Deployment approval"
                            : "Admission boundary"
                  }
                >
                  {view === "history"
                    ? "Earlier plans retain their original target and scope. Open a result to inspect its recorded evidence."
                    : view === "verification"
                      ? "Observation checks controller readiness and PVC binding. It cannot verify application functionality, data transfer or traffic cutover."
                      : view === "receipts"
                        ? "Only a creation receipt confirms a resource was created. Reconcile unresolved intents before retrying."
                        : view === "staging"
                          ? "A successful admission dry run does not authorize staging. Check the preflight and independent approval for this exact plan."
                          : "Admission tests definitions on the selected target without creating workloads. Changes to the plan or evidence can require fresh approval."}
                </Guidance>
                {view === "plan" && currentPlan?.context.sourcePreparation && (
                  <section className={ui.card}>
                    <h3>
                      <ListChecks size={18} aria-hidden /> Definition coverage
                    </h3>
                    <RecordFields
                      items={[
                        [
                          "Selected",
                          currentPlan.context.sourcePreparation.coverage
                            .selectedResources,
                        ],
                        [
                          "Verified",
                          currentPlan.context.sourcePreparation.coverage
                            .admissionShapeVerified,
                        ],
                        [
                          "Prerequisites",
                          currentPlan.context.sourcePreparation.coverage
                            .targetPrerequisiteCount,
                        ],
                      ]}
                    />
                  </section>
                )}
              </aside>
            )}
          </div>
          {showPackage && canEdit && assessmentReady && (
            <div className={styles.targetGuide}>
              {preparationTabs ? (
                preparationTabs(step, setStep, busy || savedChoices.isFetching)
              ) : (
                <nav className={ui.steps} aria-label="Target assessment steps">
                  {onView && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onView("target")}
                    >
                      <CircleCheck size={15} aria-hidden /> Target Compatibility
                    </button>
                  )}
                  {[
                    "Source export",
                    "Image mappings",
                    "Storage and claims",
                    "Preview",
                  ].map((text, index) => (
                    <button
                      type="button"
                      key={text}
                      aria-current={index === step ? "step" : undefined}
                      disabled={busy || savedChoices.isFetching || index > step}
                      onClick={() => setStep(index)}
                    >
                      {step > index ? (
                        <CircleCheck size={15} aria-hidden />
                      ) : null}
                      {text}
                    </button>
                  ))}
                </nav>
              )}
              <div className={ui.layout}>
                <div className={ui.card}>
                  {step === 0 && (
                    <fieldset className={ui.form} disabled={busy}>
                      <legend>
                        <FileArchive size={18} aria-hidden /> Select a source
                        export
                      </legend>
                      <p>
                        Choose an export from the current artifact workspace.
                        Only use an export that belongs to the saved scope.
                      </p>
                      {workspaces.isPending && (
                        <p role="status">Loading artifact workspaces…</p>
                      )}
                      {workspaces.isError && (
                        <p role="alert">
                          Unable to load workspaces.{" "}
                          <button
                            type="button"
                            onClick={() => void workspaces.refetch()}
                          >
                            Retry workspaces
                          </button>
                        </p>
                      )}
                      {workspaces.isSuccess && !choices.length && (
                        <p>
                          No current workspace is available. Review files and
                          images to prepare an export.
                        </p>
                      )}
                      {unavailableWorkspace && choices.length > 0 && (
                        <p role="alert">
                          The saved workspace is no longer available. Select a
                          current workspace to continue.
                        </p>
                      )}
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
                          {staleTarget ? (
                            <p className={admission.blocker} role="alert">
                              {recoveryError ||
                                "The saved target assessment is out of date. Reassess the target to check this export again. Changes to the evidence may require fresh approval."}
                            </p>
                          ) : (
                            savedChoices.isError && (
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
                            )
                          )}
                          <label className={styles.field}>
                            Eligible source export
                            <select
                              disabled={staleTarget}
                              value={selectedExportId}
                              onChange={(event) =>
                                chooseExport(event.target.value)
                              }
                            >
                              <option value="">Select a verified export</option>
                              {available?.exports.map((item) => (
                                <option
                                  key={item.exportId}
                                  value={item.exportId}
                                >
                                  {item.createdAt
                                    ? new Date(
                                        item.createdAt,
                                      ).toLocaleString() + " · "
                                    : ""}
                                  {item.exportId}
                                </option>
                              ))}
                            </select>
                          </label>
                          {savedDraft &&
                            available &&
                            !savedChoices.isFetching &&
                            !preferSaved && (
                              <p role="status">
                                {packageDraft
                                  ? "This export matches the saved draft. Continue to review its mappings."
                                  : "This selection differs from the saved draft. Its mappings will not carry over."}
                              </p>
                            )}
                          {available?.exports.length === 0 && (
                            <p>
                              Create an export from the completed workspace or
                              enter an existing export ID.
                            </p>
                          )}
                          <details>
                            <summary>Enter an export ID manually</summary>
                            <label className={styles.field}>
                              Existing workspace export ID
                              <input
                                disabled={staleTarget}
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
                          {!exportValid && (
                            <p role="alert">
                              Use EXP- followed by 32 lowercase hexadecimal
                              characters.
                            </p>
                          )}
                          <details>
                            <summary>Advanced options</summary>
                            <p>
                              A source-only draft checks coverage without
                              preparing a target package. For admission,
                              continue to image mappings.
                            </p>
                            <button
                              type="button"
                              disabled={
                                staleTarget ||
                                !packageReady ||
                                !selectedExportId ||
                                !exportValid ||
                                savedChoices.isFetching
                              }
                              onClick={() => void createDraft(false)}
                            >
                              Create source-only draft
                            </button>
                          </details>
                        </>
                      )}
                    </fieldset>
                  )}
                  {step === 1 && (
                    <fieldset
                      className={ui.form}
                      disabled={busy || savedChoices.isFetching}
                    >
                      <legend className={ui.sr}>Map container images</legend>
                      {guidedChoices ? (
                        resolvedImages.length ? (
                          <ImageMappings
                            selected={imageKey}
                            setSelected={setImageKey}
                            rows={resolvedImages}
                            repositories={guidedChoices.repositories}
                            change={(source, target) =>
                              setImageOverrides((previous) => ({
                                ...previous,
                                [source]: target,
                              }))
                            }
                          />
                        ) : (
                          <p>
                            No collected images are linked to the selected
                            workloads.
                          </p>
                        )
                      ) : (
                        <>
                          <p>
                            Enter the exact collected source image and an
                            authorized destination repository.
                          </p>
                          {imageRows.map((row, index) => (
                            <div className={styles.guideRow} key={index}>
                              {(
                                ["sourceImage", "targetRepository"] as const
                              ).map((field) => (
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
                              ))}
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
                      {!imagesValid && (
                        <p role="status">
                          Every source image must be unique and have an
                          authorized destination.
                        </p>
                      )}
                    </fieldset>
                  )}
                  {step === 2 && (
                    <fieldset
                      className={ui.form}
                      disabled={busy || savedChoices.isFetching}
                    >
                      <legend className={ui.sr}>
                        Confirm controller-managed claims
                      </legend>
                      {storageReviewPending > 0 && (
                        <p role="status">
                          Review the {storageReviewPending} pending{" "}
                          {onView ? (
                            <button
                              type="button"
                              className={ui.link}
                              onClick={onStorage ?? (() => onView("target"))}
                            >
                              target storage mappings
                            </button>
                          ) : (
                            <a href="#target-storage-mappings">
                              target storage mappings
                            </a>
                          )}{" "}
                          before preparing the preview.
                        </p>
                      )}
                      <ClaimBindings
                        rows={claimRows}
                        candidates={candidates}
                        review={claimReview}
                        onChange={(rows) => {
                          setStandaloneReview("");
                          setClaimRows(rows);
                          setEditingPlan(packageDraft?.planId ?? "");
                        }}
                      />
                      {unboundMissing.length > 0 && (
                        <div className={admission.blocker} role="status">
                          The saved draft lacks definitions for{" "}
                          {unboundMissing
                            .map((r) => r.namespace + "/" + r.name)
                            .join(", ")}
                          . Add reviewed bindings for controller-managed claims.
                          For standalone claims, check the source files and
                          export.{" "}
                          {onFiles && (
                            <button
                              type="button"
                              className={ui.link}
                              onClick={onFiles}
                            >
                              Review files and images
                            </button>
                          )}
                        </div>
                      )}
                      {claimReview.pending.length > 0 &&
                        !unboundMissing.length && (
                          <label className={ui.standaloneClaims}>
                            <input
                              type="checkbox"
                              checked={standaloneReview === standaloneKey}
                              onChange={(e) =>
                                setStandaloneReview(
                                  e.target.checked ? standaloneKey : "",
                                )
                              }
                            />
                            I verified that all remaining claims have standalone
                            PVC definitions in this export.
                          </label>
                        )}
                      {!claimsValid && (
                        <p role="alert">
                          Complete all five fields. Use each namespace and
                          source claim once, with a whole-number ordinal from 0
                          to 2147483647.
                        </p>
                      )}
                    </fieldset>
                  )}
                  {step === 3 && (
                    <fieldset className={ui.form} disabled={busy}>
                      <legend>
                        <Package size={18} aria-hidden /> Preview the deployment
                        package
                      </legend>
                      {replay && (
                        <RecordFields
                          items={[
                            ["Selected workloads", replay.selected],
                            ["Historical Jobs excluded", replay.excluded],
                            ["Eligible for replay", replay.eligible],
                          ]}
                        />
                      )}
                      {returnToClaims ? (
                        <p role="alert">
                          Review the remaining claim bindings before preparing a
                          draft.
                        </p>
                      ) : revisedDraft ? (
                        <p role="status">
                          {savedInputs.claimBindings.length !== claimRows.length
                            ? `${savedInputs.claimBindings.length} bindings in the saved draft, ${claimRows.length} bindings in this preview.`
                            : "The preview inputs differ from the saved draft."}{" "}
                          Create a revised validation draft to save your
                          changes. The previous draft remains in validation
                          history.
                        </p>
                      ) : recheckExpired ? (
                        <p role="status">
                          The saved plan expired. Recheck these inputs to
                          prepare a current draft for independent approval.
                        </p>
                      ) : recheckValidator ? (
                        <p role="status">
                          This draft recorded a validator issue. Recheck only
                          after the platform operator confirms the validator is
                          ready. Rechecking can create a new draft. The saved
                          draft stays in validation history.
                        </p>
                      ) : recheckExclusions ? (
                        <p role="status">
                          The saved draft lists historical Jobs as missing.
                          Recheck the verified exclusions and mappings before
                          requesting approval. The original draft stays in
                          validation history.
                        </p>
                      ) : (
                        sameDraft && (
                          <p role="status">
                            These mappings match the current draft. Recheck only
                            if the evidence has changed.
                          </p>
                        )
                      )}
                      <RecordFields
                        items={[
                          ["Export", selectedExportId],
                          [
                            "Storage mappings",
                            storageReviewPending
                              ? `${storageReviewPending} awaiting confirmation`
                              : "No pending mappings",
                          ],
                          ["Image mappings", resolvedImages.length],
                          ["StatefulSet claim bindings", claimRows.length],
                          [
                            "Namespaces",
                            "Retain the selected source namespaces on the target",
                          ],
                        ]}
                      />
                      <details>
                        <summary>Review target prerequisites</summary>
                        <p>
                          Check image access, target namespaces and storage
                          evidence separately. Creating a draft does not deploy
                          resources.
                        </p>
                        {resolvedImages.map((r) => (
                          <p key={r.sourceImage}>
                            {r.sourceImage} → {r.targetRepository}
                          </p>
                        ))}
                        {claimRows.map((r) => (
                          <p key={r.namespace + "/" + r.sourceClaim}>
                            {r.namespace}/{r.sourceClaim} → {r.statefulSet}/
                            {r.template} · ordinal {r.ordinal}
                          </p>
                        ))}
                      </details>
                      {!canCreatePreview && (
                        <p role="status">
                          Review the current workspace, eligible export,
                          mappings and pending claims before creating a draft.
                        </p>
                      )}
                    </fieldset>
                  )}
                </div>
                <aside className={ui.stack}>
                  {activeImage && (
                    <section className={ui.card} key={imageKey}>
                      <h3>
                        <Container size={18} aria-hidden /> Image details
                      </h3>
                      <Reference
                        label="source image"
                        value={activeImage.sourceImage}
                      />
                      {activeImage.sourceImage.includes("@") && (
                        <Reference
                          label="image digest"
                          value={activeImage.sourceImage.split("@")[1]}
                        />
                      )}
                      <strong>
                        <ArrowRight size={14} aria-hidden />{" "}
                        {activeImage.targetRepository ||
                          "Choose an authorized repository"}
                      </strong>
                    </section>
                  )}
                  <section className={ui.card}>
                    <h3>
                      <Server size={18} aria-hidden />{" "}
                      {step ? "Source export" : "Destination"}
                    </h3>
                    <RecordFields
                      items={[
                        ["Target", targetName],
                        ["Namespaces", namespaces.join(", ") || "See scope"],
                        ["Workspace", workspace || "Select a workspace"],
                        [
                          "Export ID",
                          staleTarget
                            ? "Awaiting reassessment"
                            : selectedExportId || "Select an export",
                        ],
                      ]}
                    />
                  </section>
                  <Guidance
                    title={
                      [
                        "Export eligibility",
                        "Mapping only",
                        "Claim evidence",
                        "Offline preview",
                      ][step]
                    }
                  >
                    {
                      [
                        "Use an export from this scope. A manual ID must also belong to the selected workspace.",
                        "Only authorized repositories can be selected. Mapping an image does not publish it or verify pull access.",
                        "Bind claims to StatefulSet templates and ordinals. Volume contents are handled separately.",
                        "Creating a draft checks the package. Submit the prepared admission plan separately for Platform Architect approval.",
                      ][step]
                    }
                  </Guidance>
                  {onFiles && step === 0 && (
                    <button type="button" disabled={busy} onClick={onFiles}>
                      Review files &amp; images
                    </button>
                  )}
                </aside>
              </div>
              <MigrationActions
                back={
                  step ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => setStep(step - 1)}
                    >
                      <ArrowLeft size={16} aria-hidden />
                      {
                        [
                          "",
                          "Back to export",
                          "Back to images",
                          preparationTabs
                            ? "Back to claim bindings"
                            : "Back to storage and claims",
                        ][step]
                      }
                    </button>
                  ) : onView ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={onStorage ?? (() => onView("target"))}
                    >
                      <ArrowLeft size={16} aria-hidden />{" "}
                      {onStorage ? "Back to storage" : "Back to target"}
                    </button>
                  ) : null
                }
                status={
                  reassessing
                    ? "Reassessing the target and checking the export…"
                    : staleTarget
                      ? "Current target evidence is required."
                      : busy
                        ? "Preparing draft…"
                        : savedChoices.isFetching
                          ? "Checking saved choices…"
                          : step === 0 && !selectedExportId
                            ? "Select a verified export to continue."
                            : step === 1 && !imagesValid
                              ? "Complete the missing mappings."
                              : step === 2 && returnToClaims
                                ? "Resolve the outstanding claims to continue."
                                : step === 2 && storageReviewPending
                                  ? "Confirm storage mappings before preview."
                                  : undefined
                }
              >
                {onView &&
                  savedDraft &&
                  (step === 0 ||
                    (step === 3 && (!packageDraft || returnToClaims))) && (
                    <button
                      type="button"
                      disabled={busy || plans.isFetching}
                      onClick={() => onView("plan")}
                    >
                      Open existing validation draft
                    </button>
                  )}
                {step === 3 && openSaved && !returnToClaims && !staleTarget && (
                  <button
                    type="button"
                    className={flow.recheckInputs}
                    disabled={busy || !canCreatePreview}
                    onClick={() => void createDraft(true)}
                  >
                    <RefreshCw size={16} aria-hidden /> Recheck validation
                    inputs
                  </button>
                )}
                {staleTarget && onReassessTarget ? (
                  <button
                    type="button"
                    className={flow.primary}
                    disabled={busy || savedChoices.isFetching}
                    onClick={() => void reassessAndRetry()}
                  >
                    <RefreshCw size={16} aria-hidden /> Reassess target and
                    retry
                  </button>
                ) : (
                  <button
                    type="button"
                    className={flow.primary}
                    disabled={
                      busy ||
                      staleTarget ||
                      savedChoices.isFetching ||
                      [
                        !packageReady ||
                          !selectedExportId ||
                          !exportValid ||
                          (savedChoices.isError && !manualFallback),
                        !imagesValid,
                        !claimsValid ||
                          returnToClaims ||
                          storageReviewPending > 0,
                        !returnToClaims && !openSaved && !canCreatePreview,
                      ][step]
                    }
                    onClick={() =>
                      step === 3
                        ? returnToClaims
                          ? setStep(2)
                          : openSaved
                            ? openSaved("plan")
                            : void createDraft(true)
                        : step === 0
                          ? continueToImages()
                          : setStep(step + 1)
                    }
                  >
                    {
                      [
                        "Continue to image mappings",
                        preparationTabs
                          ? "Review claim bindings"
                          : "Continue to storage and claims",
                        "Review deployment package",
                        returnToClaims
                          ? "Review claim bindings"
                          : revisedDraft
                            ? "Create revised validation draft"
                            : openSaved
                              ? "Open existing validation draft"
                              : "Create validation draft",
                      ][step]
                    }{" "}
                    <ArrowRight size={16} aria-hidden />
                  </button>
                )}
              </MigrationActions>
            </div>
          )}
          {showPackage && canEdit && !assessmentReady && (
            <p>
              Assess target compatibility to continue preparing the preview.
            </p>
          )}
          {error && <p role="alert">{error}</p>}
          {!view && history.length > 0 && (
            <details className={admission.history}>
              <summary>Validation history ({history.length})</summary>
              {history.map((plan) => renderPlan(plan))}
            </details>
          )}
        </>
      )}
      {view &&
        onView &&
        view !== "target" &&
        !(view === "package" && enabled && canEdit && assessmentReady) && (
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
            status={footerHint()}
          >
            {view === "plan" && enabled && plans.isSuccess && (
              <>
                <button
                  type="button"
                  className={liveValidator ? flow.primary : undefined}
                  disabled={busy || plans.isFetching}
                  onClick={() => void plans.refetch()}
                >
                  <RefreshCw size={15} aria-hidden />{" "}
                  {liveValidator
                    ? "Check validator readiness"
                    : "Refresh admission status"}
                </button>
                {currentPlan && planControls(currentPlan)}
                {canEdit &&
                  (recovery ? (
                    <button
                      type="button"
                      className={flow.primary}
                      disabled={busy}
                      onClick={recovery.run}
                    >
                      {recovery.label} <ArrowRight size={16} aria-hidden />
                    </button>
                  ) : (
                    assessmentReady &&
                    needsPackage && (
                      <button
                        type="button"
                        className={flow.primary}
                        disabled={busy}
                        onClick={() => {
                          setStep(0);
                          onView("package");
                        }}
                      >
                        Review source export{" "}
                        <ArrowRight size={16} aria-hidden />
                      </button>
                    )
                  ))}
              </>
            )}
            {view === "verification" && currentRunPlanId && (
              <button
                type="button"
                disabled={busy}
                onClick={() => onView("history")}
              >
                View evidence &amp; history
              </button>
            )}
            {view === "history" && currentRunPlanId && (
              <button
                type="button"
                disabled={busy}
                onClick={() => onView("results")}
              >
                Open latest evidence
              </button>
            )}
            {view === "staging" && enabled && currentRunPlanId && (
              <button
                type="button"
                disabled={busy || planDetail.isFetching}
                onClick={() => void planDetail.refetch()}
              >
                <RefreshCw size={15} aria-hidden /> Refresh staging status
              </button>
            )}
            {view === "staging" &&
              enabled &&
              plans.isSuccess &&
              planDetail.isSuccess &&
              planDetail.data.planId === currentPlan?.planId &&
              preflightControls(planDetail.data)}
            {view === "verification" &&
              enabled &&
              canEdit &&
              plans.isSuccess &&
              planDetail.isSuccess &&
              planDetail.data.planId === currentPlan?.planId &&
              planDetail.data.status === "COMPLETED" &&
              planDetail.data.stagingPreflightAvailable &&
              planDetail.data.stagingExecution?.verification &&
              planDetail.data.stagingExecution.canVerify && (
                <button
                  type="button"
                  className={flow.primary}
                  disabled={busy || !planDetail.data.planDigest}
                  onClick={() => void changeStage(planDetail.data, "verify")}
                >
                  <Eye size={16} aria-hidden /> Verify staged workloads
                  (read-only)
                </button>
              )}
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
              planDetail.isSuccess &&
              runDetail?.status === "COMPLETED" &&
              runDetail.stagingPreflightAvailable && (
                <button
                  type="button"
                  className={flow.primary}
                  disabled={busy}
                  onClick={() => onView("staging")}
                >
                  {architectReview
                    ? "Review workload staging"
                    : !runDetail?.stagingPreflight &&
                        !runDetail?.stagingExecution
                      ? "Continue to staging preflight"
                      : "Review workload staging"}{" "}
                  <ArrowRight size={16} aria-hidden />
                </button>
              )}
            {view === "staging" &&
              !!planDetail.data?.stagingExecution?.receipts.length && (
                <button
                  type="button"
                  disabled={busy}
                  className={flow.primary}
                  onClick={() => onView("receipts")}
                >
                  View creation receipts <ArrowRight size={16} aria-hidden />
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

function Confirmation({
  title,
  action,
  close,
  confirm,
  children,
}: {
  title: string;
  action: string;
  close: () => void;
  confirm: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog ref={ref} aria-label={title} onCancel={close} className={ui.modal}>
      <div className={ui.stack}>
        <h3>
          <ShieldAlert size={19} aria-hidden /> {title}
        </h3>
        {children}
        <div className={ui.between}>
          <button type="button" onClick={close}>
            Go back
          </button>
          <button type="button" className={flow.primary} onClick={confirm}>
            {action}
          </button>
        </div>
      </div>
    </dialog>
  );
}
