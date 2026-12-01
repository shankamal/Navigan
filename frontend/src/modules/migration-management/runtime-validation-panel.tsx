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
}: {
  migrationId: string;
  version: number;
  targetId: string;
  canEdit: boolean;
  actorKey: string;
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
  const [workspace, setWorkspace] = useState("");
  const [reviewedPlanId, setReviewedPlanId] = useState("");
  const [exportId, setExportId] = useState("");
  const [preview, setPreview] = useState(false);
  const [retainNamespaces, setRetainNamespaces] = useState(false);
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
  const mappingsValid =
    !preview ||
    (!!exportId.trim() &&
      exportValid &&
      retainNamespaces &&
      imageRows.every(
        (r) => r.sourceImage.trim() && r.targetRepository.trim(),
      ) &&
      new Set(imageRows.map((r) => r.sourceImage.trim())).size ===
        imageRows.length &&
      claimRows.every(
        (r) =>
          r.namespace.trim() &&
          r.statefulSet.trim() &&
          r.template.trim() &&
          r.sourceClaim.trim() &&
          /^\d+$/.test(r.ordinal) &&
          Number(r.ordinal) <= 2147483647,
      ) &&
      new Set(
        claimRows.map((r) => `${r.namespace.trim()}/${r.sourceClaim.trim()}`),
      ).size === claimRows.length);
  function clearMappings() {
    setPreview(false);
    setRetainNamespaces(false);
    setImageRows([]);
    setClaimRows([]);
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
  async function createDraft() {
    if (
      !enabled ||
      !canEdit ||
      busy ||
      !exportValid ||
      !mappingsValid ||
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
              ...(exportId.trim() ? { exportId: exportId.trim() } : {}),
              ...(preview
                ? {
                    targetPreview: {
                      retainSourceNamespaces: true,
                      images: imageRows.map((r) => ({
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
          {canEdit && (
            <>
              <label className={styles.field}>
                Artifact workspace
                <select
                  value={workspace}
                  onChange={(e) => {
                    setWorkspace(e.target.value);
                    setExportId("");
                    clearMappings();
                  }}
                  disabled={busy || workspaces.isPending}
                >
                  <option value="">Select a current artifact workspace</option>
                  {choices.map((w) => (
                    <option key={w.workspaceId} value={w.workspaceId}>
                      {w.namespaces.join(", ")} · {w.workspaceId}
                    </option>
                  ))}
                </select>
              </label>
              <label className={styles.field}>
                Existing workspace export ID (optional)
                <input
                  value={exportId}
                  onChange={(e) => {
                    setExportId(e.target.value);
                    clearMappings();
                  }}
                  disabled={busy || !workspace}
                  placeholder="EXP-…"
                  maxLength={36}
                  aria-invalid={!exportValid}
                />
              </label>
              {sessionExport?.workspaceId === workspace &&
                /^EXP-[a-f0-9]{32}$/.test(sessionExport.exportId) &&
                sessionExport.exportId !== exportId && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setExportId(sessionExport.exportId);
                      clearMappings();
                    }}
                  >
                    Use export from this session
                  </button>
                )}
              <p>
                Use the export ID from the selected workspace export to inspect
                saved source definitions. No artifact recollection or target
                writes are performed.
              </p>
              <label>
                <input
                  type="checkbox"
                  checked={preview}
                  disabled={busy || !exportId.trim() || !exportValid}
                  onChange={(e) => setPreview(e.target.checked)}
                />{" "}
                Prepare offline target package preview
              </label>
              {preview && (
                <fieldset disabled={busy}>
                  <legend>Target mapping selections</legend>
                  <p>
                    Use the reviewed storage mappings already saved in this
                    migration. Destination repositories must be authorized by
                    platform configuration. A preview never publishes images,
                    creates resources or approves execution.
                  </p>
                  <label>
                    <input
                      type="checkbox"
                      checked={retainNamespaces}
                      onChange={(e) => setRetainNamespaces(e.target.checked)}
                    />{" "}
                    Retain the selected source namespaces on the target
                  </label>
                  <h4>Image destinations</h4>
                  <p>
                    Enter the exact configured source image and destination
                    registry/repository (without tag or digest). Navigan
                    resolves the collected digest.
                  </p>
                  {imageRows.map((r, i) => (
                    <div key={i}>
                      <label className={styles.field}>
                        Source image {i + 1}
                        <input
                          value={r.sourceImage}
                          maxLength={1024}
                          onChange={(e) =>
                            setImageRows((rows) =>
                              rows.map((v, j) =>
                                j === i
                                  ? { ...v, sourceImage: e.target.value }
                                  : v,
                              ),
                            )
                          }
                        />
                      </label>
                      <label className={styles.field}>
                        Destination repository {i + 1}
                        <input
                          value={r.targetRepository}
                          maxLength={512}
                          onChange={(e) =>
                            setImageRows((rows) =>
                              rows.map((v, j) =>
                                j === i
                                  ? { ...v, targetRepository: e.target.value }
                                  : v,
                              ),
                            )
                          }
                        />
                      </label>
                      <button
                        type="button"
                        onClick={() =>
                          setImageRows((rows) => rows.filter((_, j) => j !== i))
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
                  <h4>StatefulSet claim bindings (if applicable)</h4>
                  <p>
                    Review the captured claim and controller template evidence
                    before selecting a binding. Naming alone is not proof of
                    ownership.
                  </p>
                  {claimRows.map((r, i) => (
                    <div key={i}>
                      {(
                        [
                          "namespace",
                          "statefulSet",
                          "template",
                          "sourceClaim",
                          "ordinal",
                        ] as const
                      ).map((field) => (
                        <label className={styles.field} key={field}>
                          {field} {i + 1}
                          <input
                            value={r[field]}
                            maxLength={field === "ordinal" ? 10 : 253}
                            onChange={(e) =>
                              setClaimRows((rows) =>
                                rows.map((v, j) =>
                                  j === i
                                    ? { ...v, [field]: e.target.value }
                                    : v,
                                ),
                              )
                            }
                          />
                        </label>
                      ))}
                      <button
                        type="button"
                        onClick={() =>
                          setClaimRows((rows) => rows.filter((_, j) => j !== i))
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
                    Add claim binding
                  </button>
                </fieldset>
              )}
              {workspaces.isError && (
                <p role="alert">
                  {normalizeApiError(workspaces.error).message}
                </p>
              )}
              <button
                className={flow.primary}
                disabled={
                  busy ||
                  !exportValid ||
                  !mappingsValid ||
                  !choices.some((w) => w.workspaceId === workspace)
                }
                onClick={() => void createDraft()}
              >
                Create validation draft
              </button>
            </>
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
          {plans.data?.items.map((plan) => (
            <div key={plan.planId}>
              <p>
                <strong>{plan.status.replaceAll("_", " ")}</strong> ·{" "}
                {plan.planId}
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
                    <p role="alert">
                      {normalizeApiError(planDetail.error).message}
                    </p>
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
                    <li key={blocker}>
                      {blocker.replaceAll("_", " ").toLowerCase()}
                    </li>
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
                    <details>
                      <summary>
                        Source preparation snapshot ·{" "}
                        {coverage.admissionShapeVerified} /{" "}
                        {coverage.selectedResources} definitions verified
                      </summary>
                      <p>
                        Export {report.exportId}. Source coverage at draft
                        creation; not a live target readiness decision.
                        Re-create a draft after changes to source mappings or
                        artifacts.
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
                            .
                          </p>
                        ) : (
                          <section>
                            <h4>Offline target package snapshot</h4>
                            <p>
                              {
                                report.targetPreview.report
                                  .renderedResourceCount
                              }{" "}
                              rendered definitions ·{" "}
                              {
                                report.targetPreview.report
                                  .controllerManagedClaimCount
                              }{" "}
                              controller-managed claims ·{" "}
                              {
                                report.targetPreview.report
                                  .publicationRequestCount
                              }{" "}
                              image publication requests.
                            </p>
                            {(report.targetPreview.report
                              .controllerManagedClaims?.length ?? 0) > 0 && (
                              <>
                                <p>
                                  These claims are represented by StatefulSet
                                  templates. Target storage still needs runtime
                                  verification.
                                </p>
                                <ul>
                                  {report.targetPreview.report.controllerManagedClaims?.map(
                                    (claim) => (
                                      <li
                                        key={`${claim.namespace}/${claim.name}`}
                                      >
                                        {claim.namespace}/{claim.name}
                                      </li>
                                    ),
                                  )}
                                </ul>
                              </>
                            )}
                            <p>
                              Bound to the registered target at draft creation,
                              not a live authenticated cluster session.
                            </p>
                            <ul>
                              {Object.entries(
                                report.targetPreview.report.targetResources
                                  .counts,
                              ).map(([action, count]) => (
                                <li key={action}>
                                  {action.replaceAll("_", " ").toLowerCase()}:{" "}
                                  {count}
                                </li>
                              ))}
                            </ul>
                            <ul>
                              {report.targetPreview.report.blockers.map(
                                (code) => (
                                  <li key={code}>
                                    {code.replaceAll("_", " ").toLowerCase()}
                                  </li>
                                ),
                              )}
                            </ul>
                          </section>
                        ))}
                      <ul>
                        {Object.entries(coverage.blockers).map(
                          ([code, count]) => (
                            <li key={code}>
                              {code.replaceAll("_", " ").toLowerCase()} ({count}
                              )
                            </li>
                          ),
                        )}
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
                                .map((b) =>
                                  b.replaceAll("_", " ").toLowerCase(),
                                )
                                .join("; ")}
                            </li>
                          ))}
                      </ul>
                    </details>
                  );
                })()}
              {canEdit && plan.status === "DRAFT" && (
                <button
                  disabled={busy}
                  onClick={() => void changePlan(plan, "cancel")}
                >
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
                    plan.admissionAction &&
                    void changePlan(plan, plan.admissionAction)
                  }
                >
                  {admissionActionLabels[plan.admissionAction]}
                </button>
              )}
            </div>
          ))}
        </>
      )}
    </section>
  );
}
