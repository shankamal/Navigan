"use client";

import { useState } from "react";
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
const planSchema = z.object({
  planId: z.string(),
  migrationId: z.string(),
  version: z.number().int().positive(),
  status: z.string(),
  executionReady: z.literal(false),
  planDigest: z.string().nullish(),
  admissionAction: z.enum(["submit", "approve", "execute"]).optional(),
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
      <ul>
        {run.admissionFindings.map(
          ({ taskId, resource, outcome, reason, placement }) => (
            <li key={taskId}>
              {resource.kind} {resource.namespace}/{resource.name} ·{" "}
              {outcome === "PASSED"
                ? "Admission passed"
                : (admissionNextActions[reason ?? ""] ??
                  "Review the target admission result.")}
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
}: {
  migrationId: string;
  version: number;
  targetId: string;
  canEdit: boolean;
  actorKey: string;
  assessmentReady: boolean;
  storageReviewPending: number;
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const plans = useQuery({
    queryKey: key,
    enabled: enabled && !!actorKey,
    retry: false,
    queryFn: async () =>
      parseResponse(
        plansSchema,
        (await apiClient.get(`${base}/validation-plans`)).data,
      ),
  });
  const planDetail = useQuery({
    queryKey: [...key, "run", reviewedPlanId],
    enabled: enabled && !!actorKey && !!reviewedPlanId,
    retry: false,
    queryFn: async () =>
      parseResponse(
        planSchema,
        (await apiClient.get(`${base}/validation-plans/${reviewedPlanId}`))
          .data,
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
      (action === "cancel"
        ? !canEdit || plan.status !== "DRAFT"
        : plan.admissionAction !== action || !plan.planDigest)
    )
      return;
    setBusy(true);
    setError("");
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
      await cache.invalidateQueries({ queryKey: key });
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setBusy(false);
    }
  }
  const currentPlan = plans.data?.items.find(
    (plan) =>
      plan.context.migrationVersion === version &&
      plan.context.targetClusterId === targetId &&
      !["CANCELLED", "CANCELED"].includes(plan.status),
  );
  const history =
    plans.data?.items.filter((plan) => plan.planId !== currentPlan?.planId) ??
    [];
  const renderPlan = (plan: z.infer<typeof planSchema>) => (
    <div key={plan.planId}>
      <p>
        <strong>{plan.status.replaceAll("_", " ")}</strong> · {plan.planId}
      </p>
      {["QUEUED", "COMPLETED", "FAILED", "CLEANUP_REQUIRED"].includes(
        plan.status,
      ) && (
        <button
          type="button"
          onClick={() => {
            if (reviewedPlanId === plan.planId) {
              void planDetail.refetch();
            } else {
              setReviewedPlanId(plan.planId);
            }
          }}
        >
          {reviewedPlanId === plan.planId
            ? "Refresh target validation results"
            : "View target validation results"}
        </button>
      )}
      {reviewedPlanId === plan.planId && (
        <section aria-label="Target validation results">
          {planDetail.isFetching && <p>Loading validation results…</p>}
          {planDetail.isError && (
            <p role="alert">{normalizeApiError(planDetail.error).message}</p>
          )}
          {planDetail.isSuccess && (
            <AdmissionResults run={planDetail.data.validationRun} />
          )}
        </section>
      )}
      {plan.context.migrationVersion !== version ||
      plan.context.targetClusterId !== targetId ? (
        <p>Previous scope or target — not current evidence.</p>
      ) : (
        <ul>
          {plan.context.preparationBlockers.map((blocker) => (
            <li key={blocker}>{blocker.replaceAll("_", " ").toLowerCase()}</li>
          ))}
        </ul>
      )}
      {plan.context.migrationVersion === version &&
        plan.context.targetClusterId === targetId &&
        plan.context.sourcePreparation &&
        (() => {
          const report = plan.context.sourcePreparation;
          const coverage = report.coverage;
          return (
            <details open={plan.planId === currentPlan?.planId || undefined}>
              <summary>
                Source preparation snapshot · {coverage.admissionShapeVerified}{" "}
                / {coverage.selectedResources} definitions verified
              </summary>
              <p>
                Export {report.exportId}. Source coverage at draft creation; not
                a live target readiness decision. Re-create a draft after
                changes to source mappings or artifacts.
              </p>
              <p>
                {coverage.targetPrerequisiteCount} target prerequisites require
                separate review.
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
                      {report.targetPreview.report.controllerManagedClaimCount}{" "}
                      controller-managed claims ·{" "}
                      {report.targetPreview.report.publicationRequestCount}{" "}
                      image publication requests.
                    </p>
                    {(report.targetPreview.report.controllerManagedClaims
                      ?.length ?? 0) > 0 && (
                      <>
                        <p>
                          These claims are represented by StatefulSet templates.
                          Target storage still needs runtime verification.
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
      {canEdit && plan.status === "DRAFT" && (
        <button disabled={busy} onClick={() => void changePlan(plan, "cancel")}>
          Cancel draft
        </button>
      )}
      {plan.context.admissionPreparationBlocker && (
        <p>
          Admission preparation blocked:{" "}
          {plan.context.admissionPreparationBlocker
            .replaceAll("_", " ")
            .toLowerCase()}
          .
        </p>
      )}
      {plan.admissionAction && (
        <button
          disabled={busy}
          onClick={() =>
            plan.admissionAction && void changePlan(plan, plan.admissionAction)
          }
        >
          {admissionActionLabels[plan.admissionAction]}
        </button>
      )}
    </div>
  );

  return (
    <section
      className={styles.compatibility}
      aria-label="Target deployment preparation"
    >
      <h3>Target deployment preparation</h3>
      <p>
        Read-only assessment does not establish admission, storage, scheduling,
        identity, registry or network readiness.
      </p>
      {!enabled ? (
        <p className={styles.warning}>
          Target deployment preparation is not enabled. Existing compatibility
          results remain unchanged.
        </p>
      ) : (
        <>
          <p className={styles.warning}>
            Draft preparation only. Trusted target rendering and an authorized
            executor are required before submission or execution.
          </p>
          {canEdit && assessmentReady && (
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
          {canEdit && !assessmentReady && (
            <p>
              Assess target compatibility to continue preparing the preview.
            </p>
          )}
          {error && <p role="alert">{error}</p>}
          {plans.isPending && <p role="status">Loading validation plans…</p>}
          {plans.isError && (
            <p role="alert">
              {normalizeApiError(plans.error).message}{" "}
              <button onClick={() => void plans.refetch()}>Retry</button>
            </p>
          )}
          {plans.data?.items.length === 0 && <p>No validation drafts yet.</p>}
          {currentPlan && (
            <section aria-label="Current validation result">
              <h4>Current validation result</h4>
              {renderPlan(currentPlan)}
            </section>
          )}
          {history.length > 0 && (
            <details>
              <summary>Validation history ({history.length})</summary>
              {history.map(renderPlan)}
            </details>
          )}
        </>
      )}
    </section>
  );
}
