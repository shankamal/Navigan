import { z } from "zod";
import { apiClient, parseResponse } from "@/shared/api/client";

const planItem = z.object({
  id: z.string(),
  name: z.string(),
  status: z.string(),
  version: z.number(),
});
const offboardPlanSchema = z.object({
  environments: z.array(planItem),
  clusters: z.array(planItem),
  blockers: z.array(z.string()),
  digest: z.string(),
  revocation: z
    .object({
      discoveryRoleArn: z.string(),
      provisioningRoleArns: z.array(z.string()),
      regions: z.array(z.string()),
    })
    .optional(),
});
export type OffboardPlan = z.infer<typeof offboardPlanSchema>;
export const accountPlanSchema = z.object({
  type: z.enum(["FREE", "PAID", "UNVERIFIED"]),
  status: z.enum(["ACTIVE", "EXPIRED", "NOT_STARTED", "UNVERIFIED"]),
  observedAt: z.string().optional(),
  expiresAt: z.string().optional(),
  acknowledgedBy: z.string().optional(),
  acknowledgedAt: z.string().nullable().optional(),
});
export type AccountPlan = z.infer<typeof accountPlanSchema>;
export type CapacityEligibility = {
  status: "OBSERVED" | "UNVERIFIED";
  accountPlan: AccountPlan;
  eligibleInstanceTypes: string[];
  availabilityZones?: string[];
};
const connectionSchema = z.object({
  accountPlan: accountPlanSchema.optional(),
  reonboarding: z.boolean().optional(),
  connectionId: z.string(),
  customerId: z.string(),
  cloudProvider: z.literal("AWS"),
  accountId: z.string(),
  roleArn: z.string(),
  defaultRegion: z.string(),
  status: z.enum([
    "PENDING",
    "VERIFIED",
    "OFFBOARD_REQUESTED",
    "OFFBOARDING",
    "OFFBOARDED",
  ]),
  offboarding: z
    .object({
      plan: offboardPlanSchema,
      requestedBy: z.string(),
      reason: z.string(),
      approvedBy: z.string().optional(),
      completedBy: z.string().optional(),
    })
    .optional(),
  verifiedAt: z.string().nullable(),
});
const setupSchema = connectionSchema.extend({
  setup: z
    .object({
      discoveryExternalId: z.string(),
      naviganDiscoveryPrincipalArn: z.string(),
      authorization: z
        .object({
          template: z.string(),
          stackName: z.string(),
          launchUrl: z.string().optional(),
          expiresInSeconds: z.number().int().positive().optional(),
        })
        .optional(),
    })
    .optional(),
});
export type CloudConnection = z.infer<typeof connectionSchema>;
const legacyCandidateSchema = z.object({
  customerId: z.string(),
  accountId: z.string(),
  cloudProvider: z.literal("AWS"),
  defaultRegion: z.string(),
  regions: z.array(z.string()),
  environmentCount: z.number().int().positive(),
});
export type LegacyCloudCandidate = z.infer<typeof legacyCandidateSchema>;
const inventorySchema = z.object({
  items: z.array(connectionSchema),
  legacyCandidates: z.array(legacyCandidateSchema).default([]),
});
const base = "/environments/cloud-connections";
async function inventory(customerId: string) {
  return parseResponse(
    inventorySchema,
    (await apiClient.get(base, { params: { customerId } })).data,
  );
}
export const cloudConnections = {
  inventory,
  list: async (customerId: string) => (await inventory(customerId)).items,
  create: async (input: {
    customerId: string;
    accountId: string;
    region: string;
    mode: "GUIDED" | "ADOPT";
    externalId?: string;
    acknowledgeFreePlan?: boolean;
  }) => parseResponse(setupSchema, (await apiClient.post(base, input)).data),
  offboard: async (
    customerId: string,
    connectionId: string,
    input: {
      action: "PREVIEW" | "REQUEST" | "APPROVE" | "REJECT" | "COMPLETE";
      planDigest?: string;
      reason?: string;
      revocationConfirmed?: boolean;
    },
  ) =>
    parseResponse(
      z.object({
        connection: connectionSchema,
        plan: offboardPlanSchema.optional(),
      }),
      (
        await apiClient.post(`${base}/${connectionId}/offboard`, {
          customerId,
          ...input,
        })
      ).data,
    ),
  verify: async (
    customerId: string,
    connectionId: string,
    acknowledgeFreePlan = false,
  ) =>
    parseResponse(
      connectionSchema,
      (
        await apiClient.post(`${base}/${connectionId}/verify`, {
          customerId,
          ...(acknowledgeFreePlan ? { acknowledgeFreePlan } : {}),
        })
      ).data,
    ),
};
export const awsRegions = [
  "ap-south-1",
  "ap-southeast-1",
  "eu-west-1",
  "us-east-1",
  "us-west-2",
];
