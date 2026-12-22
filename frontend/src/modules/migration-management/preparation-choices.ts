import { z } from "zod";
import { ApiError, apiClient, parseResponse } from "@/shared/api/client";

const choicesSchema = z.object({
  replaySummary: z
    .object({
      selected: z.number().int().nonnegative(),
      excluded: z.number().int().nonnegative(),
      eligible: z.number().int().nonnegative(),
    })
    .nullish(),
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

// The server validates the workspace, target, scope and export manifests.
// A failed lookup must never be interpreted as an empty list.
export async function readPreparationChoices(
  migrationId: string,
  workspaceId: string,
  exportId?: string,
  signal?: AbortSignal,
) {
  const { data } = await apiClient.get(
    `/migrations/${migrationId}/validation-plans`,
    {
      params: { workspaceId, exportId: exportId || undefined },
      ...(signal && { signal }),
    },
  );
  const result = parseResponse(choicesSchema, data);
  const selected = result.selectedExportId;
  if (
    (exportId && selected !== exportId) ||
    (selected === null
      ? result.exports.length > 0
      : !result.exports.some((item) => item.exportId === selected))
  ) {
    throw new ApiError(
      "The export selection could not be verified. Refresh the saved choices.",
      409,
      "VALIDATION_EXPORT_UNAVAILABLE",
    );
  }
  return result;
}
