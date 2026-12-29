import { apiClient, parseResponse, writeHeaders } from "@/shared/api/client";
import { resourceSummary } from "@/shared/api/summary";
import {
  bootstrapAccessSchema,
  clusterListSchema,
  clusterSchema,
  executionLogsSchema,
  clusterAuditLogSchema,
  kubernetesAccessAssignmentSchema,
  kubernetesAccessSchema,
  identitySubjectsSchema,
  clusterNamespaceInventorySchema,
  connectorInstallationSchema,
  platformComponentInventorySchema,
  eksUpgradeReadinessSchema,
  eksUpgradePlanSchema,
  upgradeOptionsSchema,
  utilityUpgradeOptionsSchema,
  eksUpgradePlanListSchema,
  clusterToolAccessSchema,
  clusterToolSessionSchema,
  clusterNodeGroupRequestSchema,
  clusterNodeGroupRequestsSchema,
  type ClusterFilters,
  type ClusterInput,
  type ClusterNodeGroupInput,
} from "./model";

const base = "/clusters";
export const clusters = {
  list: async (filters: ClusterFilters = {}, signal?: AbortSignal) =>
    parseResponse(
      clusterListSchema,
      (
        await apiClient.get(base, {
          params: { page: 0, pageSize: 20, ...filters },
          signal,
        })
      ).data,
    ),
  summary: (signal?: AbortSignal) =>
    resourceSummary(
      "clusters",
      [
        "ACTIVE",
        "DRAFT",
        "SUBMITTED",
        "UNDER_REVIEW",
        "PLAN_READY",
        "APPLYING",
        "FAILED",
      ],
      [],
      async (status, _provider, requestSignal) =>
        (await clusters.list({ page: 0, pageSize: 1, status }, requestSignal))
          .pagination.totalElements,
      signal,
    ),
  get: async (id: string) =>
    parseResponse(clusterSchema, (await apiClient.get(base + "/" + id)).data),
  executionLogs: async (id: string) =>
    parseResponse(
      executionLogsSchema,
      (await apiClient.get(base + "/" + id + "/execution-logs")).data,
    ),
  nodeGroupExecutionLogs: async (id: string, requestId: string) =>
    parseResponse(
      executionLogsSchema,
      (
        await apiClient.get(
          `${base}/${id}/node-groups/${requestId}/execution-logs`,
        )
      ).data,
    ),
  auditLog: async (id: string) =>
    parseResponse(
      clusterAuditLogSchema,
      (await apiClient.get(`${base}/${id}/audit-log`)).data,
    ),
  access: async (id: string) =>
    parseResponse(
      kubernetesAccessSchema,
      (await apiClient.get(base + "/" + id + "/access")).data,
    ),
  accessSubjects: async (id: string) =>
    parseResponse(
      identitySubjectsSchema,
      (await apiClient.get(base + "/" + id + "/access/subjects")).data,
    ),
  accessNamespaces: async (id: string) =>
    parseResponse(
      clusterNamespaceInventorySchema,
      (await apiClient.get(base + "/" + id + "/access/namespaces")).data,
    ),
  bootstrapAccess: async (id: string) =>
    parseResponse(
      bootstrapAccessSchema,
      (await apiClient.get(base + "/" + id + "/bootstrap-access")).data,
    ),
  installConnector: async (id: string, version: number, reason: string) =>
    parseResponse(
      connectorInstallationSchema,
      (
        await apiClient.post(
          base + "/" + id + "/connector/install",
          { version, reason },
          {
            headers: writeHeaders({
              version,
              key: crypto.randomUUID(),
            }),
          },
        )
      ).data,
    ),
  prepareStorageGitOps: async (id: string, version: number) =>
    parseResponse(
      clusterSchema,
      (
        await apiClient.post(
          `${base}/${id}/storage-gitops`,
          { version },
          { headers: writeHeaders({ version, key: crypto.randomUUID() }) },
        )
      ).data,
    ),
  platformComponents: async (id: string) =>
    parseResponse(
      platformComponentInventorySchema,
      (await apiClient.get(`${base}/${id}/platform-components`)).data,
    ),
  utilityUpgradeOptions: async (id: string, utility: string) =>
    parseResponse(
      utilityUpgradeOptionsSchema,
      (
        await apiClient.get(`${base}/${id}/utility-upgrade-options`, {
          params: { utility },
        })
      ).data,
    ),
  createUtilityUpgradePlan: async (
    id: string,
    input: {
      utilityCode: string;
      targetVersion: string;
      scheduledFor?: string;
      changeReason: string;
    },
  ) =>
    parseResponse(
      eksUpgradePlanSchema,
      (
        await apiClient.post(`${base}/${id}/upgrade-plans`, input, {
          headers: writeHeaders({ key: crypto.randomUUID() }),
        })
      ).data,
    ),
  upgradeReadiness: async (id: string) =>
    parseResponse(
      eksUpgradeReadinessSchema,
      (await apiClient.get(`${base}/${id}/upgrade-readiness`)).data,
    ),
  upgradePlans: async (id: string) =>
    parseResponse(
      eksUpgradePlanListSchema,
      (await apiClient.get(`${base}/${id}/upgrade-plans`)).data,
    ),
  upgradePlan: async (id: string, planId: string) =>
    parseResponse(
      eksUpgradePlanSchema,
      (await apiClient.get(`${base}/${id}/upgrade-plans/${planId}`)).data,
    ),
  upgradeOptions: async (id: string) =>
    parseResponse(
      upgradeOptionsSchema,
      (await apiClient.get(`${base}/${id}/upgrade-options`)).data,
    ),
  createScopedUpgradePlan: async (
    id: string,
    input: {
      upgradeScope: "CLUSTER" | "CONTROL_PLANE" | "NODES" | "ADDONS";
      targetVersion?: string;
      nodeGroups?: string[];
      addons?: Record<string, string>;
      hopWindows: { scheduledFor: string; durationMinutes: number }[];
      changeReason: string;
    },
  ) =>
    parseResponse(
      eksUpgradePlanSchema,
      (
        await apiClient.post(`${base}/${id}/upgrade-plans`, input, {
          headers: writeHeaders({ key: crypto.randomUUID() }),
        })
      ).data,
    ),
  createUpgradePlan: async (
    id: string,
    input: {
      targetVersion: string;
      strategy: "PROVIDER_MANAGED_ROLLING";
      scheduledFor?: string;
      changeReason: string;
    },
  ) =>
    parseResponse(
      eksUpgradePlanSchema,
      (
        await apiClient.post(`${base}/${id}/upgrade-plans`, input, {
          headers: writeHeaders({ key: crypto.randomUUID() }),
        })
      ).data,
    ),
  changeUpgradePlan: async (
    id: string,
    planId: string,
    action:
      | "submit"
      | "approve"
      | "reject"
      | "cancel"
      | "execute"
      | "refresh"
      | "continue"
      | "reschedule"
      | "reconcile"
      | "refresh-reconciliation"
      | "apply-reconciliation",
    version: number,
    reason?: string,
    scheduledFor?: string,
    hopWindows?: { scheduledFor: string; durationMinutes: number }[],
  ) =>
    parseResponse(
      eksUpgradePlanSchema,
      (
        await apiClient.post(
          `${base}/${id}/upgrade-plans/${planId}/${action}`,
          {
            version,
            ...(reason ? { reason } : {}),
            ...(scheduledFor ? { scheduledFor } : {}),
            ...(hopWindows ? { hopWindows } : {}),
          },
          { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
        )
      ).data,
    ),
  tools: async (id: string) =>
    parseResponse(
      clusterToolAccessSchema,
      (await apiClient.get(`${base}/${id}/tools`)).data,
    ),
  createToolSession: async (
    id: string,
    toolCode: "HEADLAMP" | "GRAFANA" | "PROMETHEUS" | "ARGOCD" | "WEBKUBECTL",
  ) =>
    parseResponse(
      clusterToolSessionSchema,
      (
        await apiClient.post(
          `${base}/${id}/tools/${toolCode.toLowerCase()}/sessions`,
          { toolCode },
          { headers: writeHeaders({ key: crypto.randomUUID() }) },
        )
      ).data,
    ),
  nodeGroupRequests: async (id: string) =>
    parseResponse(
      clusterNodeGroupRequestsSchema,
      (await apiClient.get(base + "/" + id + "/node-groups")).data,
    ),
  createNodeGroupRequest: async (
    id: string,
    nodeGroup: {
      name: string;
      purpose: "APPLICATION";
      instanceTypes: string[];
      capacityType: "ON_DEMAND" | "SPOT";
      minSize: number;
      desiredSize: number;
      maxSize: number;
      diskSizeGiB: number;
    },
    reason: string,
  ) =>
    parseResponse(
      clusterNodeGroupRequestSchema,
      (
        await apiClient.post(
          base + "/" + id + "/node-groups",
          { nodeGroup, reason },
          { headers: writeHeaders({ key: crypto.randomUUID() }) },
        )
      ).data,
    ),
  nodeGroupAction: async (
    id: string,
    requestId: string,
    action: "submit" | "approve" | "reject" | "apply" | "retry",
    version: number,
    comments = "",
  ) =>
    parseResponse(
      clusterNodeGroupRequestSchema,
      (
        await apiClient.post(
          `${base}/${id}/node-groups/${requestId}/${action}`,
          {
            version,
            comments,
            ...(["reject"].includes(action) ? { reason: comments } : {}),
          },
          { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
        )
      ).data,
    ),
  assignAccess: async (
    id: string,
    input: {
      subjectType: "USER" | "GROUP";
      subjectId: string;
      profileCode: string;
      namespace?: string;
      reason: string;
    },
  ) =>
    parseResponse(
      kubernetesAccessAssignmentSchema,
      (
        await apiClient.post(base + "/" + id + "/access/assignments", input, {
          headers: writeHeaders({ key: crypto.randomUUID() }),
        })
      ).data,
    ),
  revokeAccess: async (id: string, assignmentId: string, reason: string) =>
    parseResponse(
      kubernetesAccessAssignmentSchema,
      (
        await apiClient.post(
          base + "/" + id + "/access/assignments/" + assignmentId + "/revoke",
          { reason },
          { headers: writeHeaders({ key: crypto.randomUUID() }) },
        )
      ).data,
    ),
  create: async (input: ClusterInput) =>
    parseResponse(
      clusterSchema,
      (
        await apiClient.post(base, input, {
          headers: writeHeaders({ key: crypto.randomUUID() }),
        })
      ).data,
    ),
  correctInitialRequest: async (
    id: string,
    version: number,
    correctionInstanceType: string,
    environmentApprovedVersion: number,
    changeReason: string,
  ) =>
    parseResponse(
      clusterSchema,
      (
        await apiClient.put(
          `${base}/${id}`,
          {
            version,
            correctionInstanceType,
            environmentApprovedVersion,
            changeReason,
          },
          { headers: writeHeaders({ version, key: crypto.randomUUID() }) },
        )
      ).data,
    ),
  beginGitHubAuthorization: async (id: string, version: number) =>
    (
      await apiClient.post(
        `${base}/${id}/github/authorize`,
        { version },
        { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
      )
    ).data as {
      authorizationUrl: string;
      ownerState?: string;
      ownerAuthorizationUrl?: string;
      installationId?: number;
      state: string;
      expiresInSeconds: number;
      organization: string;
      repositoryName: string;
    },
  prepareGitHubRepository: async (id: string, version: number) =>
    parseResponse(
      clusterSchema,
      (
        await apiClient.post(
          `${base}/${id}/github/authorize`,
          { version, prepareRepository: true },
          { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
        )
      ).data,
    ),
  completeGitHubAuthorization: async (
    id: string,
    version: number,
    state: string,
    installationId: number,
    code: string,
  ) =>
    (
      await apiClient.post(
        `${base}/${id}/github/complete`,
        { version, state, installationId, code },
        { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
      )
    ).data,
  migrateSystemNodeGroup: async (
    id: string,
    version: number,
    legacyNodeGroupName: string,
    targetNodeGroup: ClusterNodeGroupInput,
    reason: string,
  ) =>
    parseResponse(
      clusterSchema,
      (
        await apiClient.post(
          `${base}/${id}/migrate-system-node-group`,
          { version, legacyNodeGroupName, targetNodeGroup, reason },
          { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
        )
      ).data,
    ),
  action: async (
    id: string,
    action:
      | "submit"
      | "review"
      | "approve"
      | "reject"
      | "plan"
      | "apply"
      | "stop"
      | "start"
      | "delete",
    version: number,
    comments = "",
    options?:
      | { storageAction: "enable" | "cancel" }
      | { storagePlanSha256: string }
      | { recoveryInstanceType: string }
      | { recoveryPlanSha256: string },
  ) =>
    parseResponse(
      clusterSchema,
      (
        await apiClient.post(
          base + "/" + id + "/" + action,
          {
            version,
            comments,
            ...(["reject", "delete"].includes(action) ||
            (options && "storageAction" in options)
              ? { reason: comments }
              : {}),
            ...options,
          },
          { headers: writeHeaders({ key: crypto.randomUUID(), version }) },
        )
      ).data,
    ),
};
