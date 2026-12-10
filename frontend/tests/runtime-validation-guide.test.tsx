import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { RuntimeValidationPanel } from "@/modules/migration-management/runtime-validation-panel";
import { apiClient } from "@/shared/api/client";

vi.mock("@/shared/config/runtime-config", () => ({
  runtimeConfig: () => ({ migrationTargetPreparation: true }),
}));

afterEach(() => vi.restoreAllMocks());

const exportId = "EXP-" + "a".repeat(32);
const workspaceId = "AWS-" + "b".repeat(32);
const image = "source.example/team/api@sha256:" + "1".repeat(64);
const suggested = "target.example/team/api";
const alternate = "target.example/apps/api";
const plan = {
  planId: "VAL-current",
  migrationId: "MIG-demo",
  version: 1,
  status: "DRAFT",
  executionReady: false,
  context: {
    migrationVersion: 7,
    targetClusterId: "target",
    workspaceId,
    preparationBlockers: [],
  },
};

it("loads the saved export, preselects an authorized image destination and submits reviewed claim bindings", async () => {
  const get = vi
    .spyOn(apiClient, "get")
    .mockImplementation(async (path, config) => {
      if (path.endsWith("/artifact-workspaces"))
        return {
          data: {
            workspaces: [{ workspaceId, stale: false, namespaces: ["apps"] }],
          },
        };
      if (
        (config?.params as { workspaceId?: string } | undefined)
          ?.workspaceId === workspaceId
      )
        return {
          data: {
            exports: [{ exportId, createdAt: null }],
            selectedExportId: exportId,
            repositories: [suggested, alternate],
            images: [{ sourceImage: image, suggestedRepository: suggested }],
            claimCandidates: [
              {
                namespace: "apps",
                statefulSet: "postgres",
                template: "data",
                sourceClaim: "data-postgres-0",
                ordinal: 0,
                requestedStorage: "8Gi",
              },
            ],
          },
        };
      return {
        data: {
          migrationId: "MIG-demo",
          items: [
            plan,
            {
              ...plan,
              planId: "VAL-old",
              context: { ...plan.context, migrationVersion: 6 },
            },
          ],
        },
      };
    });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: plan });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = (storageReviewPending: number) => (
    <QueryClientProvider client={client}>
      <RuntimeValidationPanel
        actorKey="operator"
        migrationId="MIG-demo"
        targetId="target"
        version={7}
        canEdit
        assessmentReady
        storageReviewPending={storageReviewPending}
      />
    </QueryClientProvider>
  );

  const page = render(view(1));
  await waitFor(() => {
    expect(screen.getByLabelText("Eligible source export")).toHaveValue(
      exportId,
    );
  });
  expect(get).toHaveBeenCalledWith("/migrations/MIG-demo/validation-plans", {
    params: { workspaceId, exportId: undefined },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Continue to image mappings" }),
  );
  const destination = screen.getByLabelText(
    "Destination repository for " + image,
  );
  expect(destination).toHaveValue(suggested);
  fireEvent.change(destination, { target: { value: alternate } });
  fireEvent.click(
    screen.getByRole("button", { name: "Continue to storage and claims" }),
  );
  fireEvent.change(
    screen.getByLabelText("Captured StatefulSet claim candidates"),
    { target: { value: "0" } },
  );
  expect(
    screen.getByRole("button", { name: "Review preview inputs" }),
  ).toBeDisabled();
  page.rerender(view(0));
  fireEvent.click(
    screen.getByRole("button", { name: "Review preview inputs" }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Create validation draft" }),
  );

  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-demo/validation-plans",
      {
        version: 7,
        workspaceId,
        exportId,
        targetPreview: {
          retainSourceNamespaces: true,
          images: [{ sourceImage: image, targetRepository: alternate }],
          claimBindings: [
            {
              namespace: "apps",
              statefulSet: "postgres",
              template: "data",
              sourceClaim: "data-postgres-0",
              ordinal: 0,
            },
          ],
        },
      },
      expect.any(Object),
    ),
  );
  expect(
    within(
      screen.getByRole("region", { name: "Current validation result" }),
    ).getByText(/VAL-current/),
  ).toBeVisible();
  expect(
    screen.getByText("Validation history (1)").parentElement,
  ).not.toHaveAttribute("open");
});
