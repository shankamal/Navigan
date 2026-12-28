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
const connectionSchema = z.object({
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
    })
    .optional(),
});
export type CloudConnection = z.infer<typeof connectionSchema>;
const base = "/environments/cloud-connections";
export const cloudConnections = {
  list: async (customerId: string) =>
    parseResponse(
      z.object({ items: z.array(connectionSchema) }),
      (await apiClient.get(base, { params: { customerId } })).data,
    ).items,
  create: async (input: {
    customerId: string;
    accountId: string;
    region: string;
    mode: "GUIDED" | "ADOPT";
    externalId?: string;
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
  verify: async (customerId: string, connectionId: string) =>
    parseResponse(
      connectionSchema,
      (await apiClient.post(`${base}/${connectionId}/verify`, { customerId }))
        .data,
    ),
};
export const awsRegions = [
  "ap-south-1",
  "ap-southeast-1",
  "eu-west-1",
  "us-east-1",
  "us-west-2",
];
