import type { CapacityEligibility } from "./cloud-connections";
import {
  apiClient,
  parseResponse,
  writeHeaders,
  type WriteOptions,
} from "@/shared/api/client";
import { resourceSummary } from "@/shared/api/summary";
import {
  environmentSchema,
  listSchema,
  metadataSchema,
  recordsSchema,
  type EnvironmentInput,
  type Filters,
  type Action,
  type ActionInput,
  type HistoryKind,
  type ConfigurationSchema,
  type AwsDiscoveryInput,
  awsDiscoverySchema,
  blueprintReadinessSchema,
  bootstrapRemediationSchema,
  bootstrapRemediationListSchema,
  type BootstrapRemediationInput,
  type BootstrapRemediationFilters,
  type BootstrapRemediationDecisionInput,
  type BootstrapRemediationVerificationInput,
} from "../model/types";
const base = "/environments";
export const environments = {
  list: async (filters: Filters, signal?: AbortSignal) =>
    parseResponse(
      listSchema,
      (await apiClient.get(base, { params: filters, signal })).data,
    ),
  summary: (signal?: AbortSignal) =>
    resourceSummary(
      "environments",
      ["ACTIVE", "SUBMITTED", "UNDER_REVIEW", "DRAFT", "APPROVED", "REJECTED"],
      ["AWS", "AZURE", "GCP", "OCI"],
      async (status, cloudProvider, requestSignal) =>
        (
          await environments.list(
            {
              page: 0,
              pageSize: 1,
              sort: "createdAt,desc",
              status,
              cloudProvider,
            },
            requestSignal,
          )
        ).pagination.totalElements,
      signal,
    ),
  get: async (id: string) =>
    parseResponse(
      environmentSchema,
      (await apiClient.get(`${base}/${id}`)).data,
    ),
  provisioningOptions: async (id: string) =>
    (
      await apiClient.get<{
        provisioningSecrets: Array<{ name: string; arn: string }>;
        capacityEligibility?: CapacityEligibility;
        environmentApprovedVersion?: number;
      }>(`${base}/${id}/provisioning-options`)
    ).data,
  metadata: async () =>
    parseResponse(
      metadataSchema,
      (await apiClient.get(`${base}/metadata`)).data,
    ),
  schema: async (
    distribution: string,
    version: string,
  ): Promise<ConfigurationSchema> =>
    (
      await apiClient.get<ConfigurationSchema>(
        `${base}/configuration-schemas/${distribution}/${version}`,
      )
    ).data,
  discoverAws: async (
    input:
      | AwsDiscoveryInput
      | {
          customerId: string;
          connectionId: string;
          regions: string[];
          inventoryOnly?: true;
        },
  ) =>
    parseResponse(
      awsDiscoverySchema,
      (await apiClient.post(`${base}/discover/aws`, input)).data,
    ),
  validateBlueprints: async (
    kubernetesDistribution: string,
    configuration: EnvironmentInput["configuration"],
  ) =>
    parseResponse(
      blueprintReadinessSchema,
      (
        await apiClient.post(`${base}/blueprint-readiness`, {
          kubernetesDistribution,
          configuration,
        })
      ).data,
    ),
  requestBootstrapRemediation: async (
    input: BootstrapRemediationInput,
    options: WriteOptions,
  ) =>
    parseResponse(
      bootstrapRemediationSchema,
      (
        await apiClient.post(`${base}/bootstrap-remediations`, input, {
          headers: writeHeaders(options),
        })
      ).data,
    ),
  listBootstrapRemediations: async (filters: BootstrapRemediationFilters) =>
    parseResponse(
      bootstrapRemediationListSchema,
      (
        await apiClient.get(`${base}/bootstrap-remediations`, {
          params: filters,
        })
      ).data,
    ),
  getBootstrapRemediation: async (requestId: string) =>
    parseResponse(
      bootstrapRemediationSchema,
      (await apiClient.get(`${base}/bootstrap-remediations/${requestId}`)).data,
    ),
  decideBootstrapRemediation: async (
    requestId: string,
    decision: "approve" | "reject",
    input: BootstrapRemediationDecisionInput,
    options: WriteOptions,
  ) =>
    parseResponse(
      bootstrapRemediationSchema,
      (
        await apiClient.post(
          `${base}/bootstrap-remediations/${requestId}/${decision}`,
          input,
          { headers: writeHeaders(options) },
        )
      ).data,
    ),
  verifyBootstrapRemediation: async (
    requestId: string,
    input: BootstrapRemediationVerificationInput,
    options: WriteOptions,
  ) =>
    parseResponse(
      bootstrapRemediationSchema,
      (
        await apiClient.post(
          `${base}/bootstrap-remediations/${requestId}/verify`,
          input,
          { headers: writeHeaders(options) },
        )
      ).data,
    ),
  create: async (input: EnvironmentInput, options: WriteOptions) =>
    parseResponse(
      environmentSchema,
      (await apiClient.post(base, input, { headers: writeHeaders(options) }))
        .data,
    ),
  update: async (
    id: string,
    input: EnvironmentInput,
    options: WriteOptions,
  ) => {
    const { customerId, cloudProvider, kubernetesDistribution, ...editable } =
      input;
    void customerId;
    void cloudProvider;
    void kubernetesDistribution;
    return parseResponse(
      environmentSchema,
      (
        await apiClient.put(
          `${base}/${id}`,
          { ...editable, version: options.version },
          { headers: writeHeaders(options) },
        )
      ).data,
    );
  },
  action: async (
    id: string,
    action: Action,
    input: ActionInput,
    options: WriteOptions,
  ) =>
    parseResponse(
      environmentSchema,
      (
        await apiClient.post(`${base}/${id}/${action}`, input, {
          headers: writeHeaders(options),
        })
      ).data,
    ),
  records: async (id: string, kind: HistoryKind, page: number) =>
    parseResponse(
      recordsSchema,
      (
        await apiClient.get(`${base}/${id}/${kind}`, {
          params: { page, pageSize: 10 },
        })
      ).data,
    ),
  version: async (id: string, version: number) =>
    parseResponse(
      environmentSchema,
      (await apiClient.get(`${base}/${id}/versions/${version}`)).data,
    ),
};
