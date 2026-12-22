import { useMemo } from "react";
import {
  useQueries,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { z } from "zod";
import { apiClient, parseResponse } from "@/shared/api/client";
import type { Identity } from "@/shared/auth/claims";
import { hasPermission } from "@/shared/auth/permissions";
import { runtimeConfig } from "@/shared/config/runtime-config";
import type { MigrationSummary } from "./model";
import { migrations } from "./service";

const id = z.string().trim().min(1);
const resource = z.object({
  apiVersion: id,
  kind: id,
  namespace: id,
  name: id,
});
const observed = resource.extend({ status: id });
const report = z.object({
  healthScope: z.literal("CONTROLLER_READINESS_AND_PVC_BINDING"),
  status: z.literal("HEALTHY"),
  observedAt: z.iso.datetime({ offset: true }),
  resources: z.array(observed),
  controllerManagedClaims: z.array(observed),
});
const plan = z.object({
  migrationId: id,
  planId: id,
  version: z.number().int().positive(),
  status: id,
  context: z.object({
    migrationVersion: z.number().int().positive(),
    targetClusterId: id,
  }),
});
const plans = z.object({ migrationId: id, items: z.array(plan) });
const completed = plan.extend({
  status: z.literal("COMPLETED"),
  context: plan.shape.context.extend({
    sourcePreparation: z.object({
      targetPreview: z.object({
        status: z.literal("OFFLINE_TARGET_PACKAGE_SNAPSHOT"),
        report: z.object({
          controllerManagedClaimCount: z.number().int().nonnegative(),
          controllerManagedClaims: z.array(resource).optional(),
        }),
      }),
    }),
  }),
  stagingExecution: z.object({
    stageId: id,
    admissionPlanId: id,
    status: z.enum(["STAGED", "VERIFICATION_PENDING"]),
    expectedResources: z.number().int().positive(),
    receipts: z.array(
      z.object({ taskId: id, resource, status: z.literal("CREATED"), uid: id }),
    ),
    runtimeReport: z.unknown(),
    verification: z
      .object({
        latest: z
          .object({
            jobId: id,
            status: z.literal("PASSED"),
            observedAt: z.iso.datetime({ offset: true }),
            reportDigest: z.string().regex(/^[0-9a-f]{64}$/),
            report,
          })
          .nullable(),
      })
      .optional(),
  }),
});

function key(r: z.infer<typeof resource>) {
  return JSON.stringify([r.apiVersion, r.kind, r.namespace, r.name]);
}
function sameResources(
  expected: z.infer<typeof resource>[],
  actual: z.infer<typeof resource>[],
) {
  const keys = new Set(expected.map(key));
  return (
    keys.size === expected.length &&
    actual.length === keys.size &&
    actual.every((r) => keys.delete(key(r)))
  );
}
const needsReady = new Set([
  "Deployment",
  "DaemonSet",
  "StatefulSet",
  "Job",
  "PersistentVolumeClaim",
]);

// Keep the observation separate from the migration's approval and action state.
// A later successful read-only observation can resolve a historical pending report.
export function runtimeEvidence(current: z.infer<typeof plan>, data: unknown) {
  const result = completed.safeParse(data);
  if (!result.success) return null;
  const p = result.data;
  const stage = p.stagingExecution;
  if (
    current.status !== "COMPLETED" ||
    p.planId !== current.planId ||
    p.migrationId !== current.migrationId ||
    p.version !== current.version ||
    p.context.migrationVersion !== current.context.migrationVersion ||
    p.context.targetClusterId !== current.context.targetClusterId ||
    stage.admissionPlanId !== p.planId
  )
    return null;
  const latest = stage.verification?.latest;
  const snapshot =
    latest?.report ??
    (stage.status === "STAGED"
      ? report.safeParse(stage.runtimeReport).data
      : undefined);
  if (
    !snapshot ||
    (latest &&
      Date.parse(latest.observedAt) !== Date.parse(snapshot.observedAt))
  )
    return null;
  const receipts = stage.receipts;
  const claims = p.context.sourcePreparation.targetPreview.report;
  if (
    receipts.length !== stage.expectedResources ||
    new Set(receipts.map((r) => r.taskId)).size !== receipts.length ||
    new Set(receipts.map((r) => r.uid)).size !== receipts.length ||
    !sameResources(
      receipts.map((r) => r.resource),
      snapshot.resources,
    ) ||
    !snapshot.resources.every(
      (r) => r.status === (needsReady.has(r.kind) ? "READY" : "CONFIGURED"),
    ) ||
    snapshot.controllerManagedClaims.length !==
      claims.controllerManagedClaimCount ||
    !sameResources(
      claims.controllerManagedClaims ?? [],
      snapshot.controllerManagedClaims,
    ) ||
    !snapshot.controllerManagedClaims.every(
      (r) => r.kind === "PersistentVolumeClaim" && r.status === "READY",
    )
  )
    return null;
  return {
    stageId: stage.stageId,
    jobId: latest?.jobId,
    observedAt: snapshot.observedAt,
    resources: receipts.length,
    claims: snapshot.controllerManagedClaims.length,
  };
}

const resumableStatuses = new Set(["DRAFT", "SUBMITTED", "APPROVED", "QUEUED"]);

async function readRuntime(
  item: MigrationSummary,
  client: QueryClient,
  signal: AbortSignal,
  canResume: boolean,
) {
  const base = `/migrations/${encodeURIComponent(item.migrationId)}/validation-plans`;
  const list = parseResponse(
    plans,
    (await apiClient.get(base, { signal })).data,
  );
  if (
    list.migrationId !== item.migrationId ||
    list.items.some((p) => p.migrationId !== item.migrationId)
  )
    return null;
  const matching = list.items.filter(
    (p) =>
      p.context.migrationVersion === item.version &&
      !["CANCELLED", "CANCELED"].includes(p.status),
  );
  if (
    signal.aborted ||
    !matching.some(
      (p) =>
        p.status === "COMPLETED" ||
        (canResume && resumableStatuses.has(p.status)),
    )
  )
    return null;
  // Reuse the detail read used by ClusterPath. Only the current target can qualify.
  const detail = await client.fetchQuery({
    queryKey: ["migrations", item.migrationId],
    queryFn: ({ signal }) => migrations.get(item.migrationId, signal),
    retry: false,
    staleTime: 5000,
  });
  if (
    signal.aborted ||
    detail.migrationId !== item.migrationId ||
    detail.customerId !== item.customerId ||
    detail.version !== item.version ||
    detail.status !== item.status
  )
    return null;
  // Same newest-first selection as the validation workspace. Never scan back for a pass.
  const current = matching.find(
    (p) => p.context.targetClusterId === detail.targetConfiguration.clusterId,
  );
  if (!current) return null;
  if (current.status !== "COMPLETED") {
    const draft = detail.planningDraft;
    return canResume &&
      ["ASSESSMENT_READY", "REJECTED"].includes(detail.status) &&
      resumableStatuses.has(current.status) &&
      draft?.schemaVersion === 1 &&
      draft.workflow === "SOURCE_FIRST" &&
      Array.isArray(draft.resources) &&
      draft.resources.length
      ? { resume: true as const }
      : null;
  }
  return runtimeEvidence(
    current,
    (
      await apiClient.get(`${base}/${encodeURIComponent(current.planId)}`, {
        signal,
      })
    ).data,
  );
}

export function useDashboardRuntime(
  items: MigrationSummary[],
  actor: Identity | null,
  updatedAt: number,
  sourceFirst: boolean,
) {
  const client = useQueryClient();
  const enabled =
    !!actor?.subject &&
    hasPermission(actor, "migration.view") &&
    runtimeConfig().migrationTargetPreparation === true;
  const canResume =
    enabled && sourceFirst && hasPermission(actor, "migration.edit");
  const candidates = enabled
    ? items.filter((m) =>
        [
          "ASSESSMENT_READY",
          "APPROVED",
          "SUBMITTED",
          "UNDER_REVIEW",
          "REJECTED",
        ].includes(m.status),
      )
    : [];
  // Bound extra reads even on a large portfolio. Cache only the small summary
  // per identity and list refresh. Filters and board switches never trigger reads.
  const lanes = useMemo(() => [Promise.resolve(), Promise.resolve()], []);
  const results = useQueries({
    queries: candidates.map((item, index) => ({
      queryKey: [
        "migration-dashboard-runtime",
        actor?.subject,
        actor?.authorizationRevision,
        canResume,
        updatedAt,
        item.customerId,
        item.migrationId,
        item.version,
        item.status,
      ],
      staleTime: Infinity,
      gcTime: 0,
      retry: false,
      queryFn: ({ signal }: { signal: AbortSignal }) => {
        const i = index % lanes.length;
        const task = lanes[i].then(() =>
          signal.aborted ? null : readRuntime(item, client, signal, canResume),
        );
        lanes[i] = task.then(
          () => undefined,
          () => undefined,
        );
        return task;
      },
    })),
  });
  const evidence = new Map<
    string,
    NonNullable<ReturnType<typeof runtimeEvidence>>
  >();
  const resumable = new Set<string>();
  results.forEach((result, i) => {
    if (!result.isSuccess || !result.data) return;
    const id = candidates[i].migrationId;
    if ("resume" in result.data) resumable.add(id);
    else evidence.set(id, result.data);
  });
  return { evidence, resumable };
}
