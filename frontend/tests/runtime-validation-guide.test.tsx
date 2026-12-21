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
import { apiClient, ApiError } from "@/shared/api/client";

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
    screen.getByRole("button", { name: "Review deployment package" }),
  ).toBeDisabled();
  page.rerender(view(0));
  fireEvent.click(
    screen.getByRole("button", { name: "Review deployment package" }),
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

it.each([
  {
    name: "engineer",
    canEdit: true,
    status: "APPROVED",
    action: "execute",
    label: "Run admission dry-run",
  },
  {
    name: "architect",
    canEdit: false,
    status: "SUBMITTED",
    action: "approve",
    label: "Approve admission plan",
  },
])(
  "shows only the current $name action and explains a rejected transition",
  async ({ canEdit, status, action, label }) => {
    const current = {
      ...plan,
      status,
      admissionAction: action,
      planDigest: "digest",
      admissionReadiness: {
        blocker: null,
        targetEvidenceExpiresAt: "2026-12-14T07:55:00Z",
        planExpiresAt: "2026-12-14T08:15:00Z",
      },
    };
    vi.spyOn(apiClient, "get").mockImplementation(async (path) => ({
      data: path.endsWith("/artifact-workspaces")
        ? { workspaces: [] }
        : {
            migrationId: "MIG-demo",
            items: [
              current,
              {
                ...current,
                planId: "VAL-old",
                status: "APPROVED",
                admissionAction: "execute",
                context: { ...plan.context, migrationVersion: 6 },
              },
            ],
          },
    }));
    const post = vi
      .spyOn(apiClient, "post")
      .mockRejectedValue(
        new ApiError(
          "Collect fresh target-bound assessment evidence first.",
          409,
          "VALIDATION_TARGET_STALE",
          "request-1",
        ),
      );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <RuntimeValidationPanel
          actorKey={canEdit ? "operator" : "reviewer"}
          migrationId="MIG-demo"
          version={7}
          targetId="target"
          canEdit={canEdit}
          canApprove={!canEdit}
          assessmentReady
          storageReviewPending={0}
        />
      </QueryClientProvider>,
    );

    const section = await screen.findByRole("region", {
      name: "Current validation result",
    });
    expect(within(section).getByText("Target evidence expires")).toBeVisible();
    expect(within(section).getByText("Sealed plan expires")).toBeVisible();
    fireEvent.click(screen.getByText("Validation history (1)"));
    const history = screen.getByText("Validation history (1)").parentElement!;
    expect(within(history).getByText(/VAL-old/)).toBeVisible();
    expect(
      within(history).queryByRole("button", { name: "Run admission dry-run" }),
    ).not.toBeInTheDocument();

    fireEvent.click(within(section).getByRole("button", { name: label }));
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Reference request-1.",
    );
    expect(post).toHaveBeenCalledOnce();
    expect(post.mock.calls[0][0]).toBe(
      `/migrations/MIG-demo/validation-plans/VAL-current/${action}`,
    );
  },
);

it("keeps admission completion separate from independent staging approval", async () => {
  const completed = {
    ...plan,
    status: "COMPLETED",
    planDigest: "admission-digest",
  };
  const detail = {
    ...completed,
    stagingPreflightAvailable: true,
    stagingExecutionAvailable: true,
    stagingCanSubmit: false,
    stagingPreflight: {
      jobId: "PRE-example",
      status: "COMPLETED",
      expiresAt: "2026-12-16T08:05:00Z",
    },
    stagingExecution: {
      stageId: "STG-example",
      stageDigest: "stage-digest",
      version: 2,
      status: "SUBMITTED",
      expiresAt: "2026-12-16T08:05:00Z",
      targetEvidenceReference: "operator-receipt",
      submittedBy: "engineer",
      approvedBy: null,
      expectedResources: 17,
      nextAction: "approve",
      canCancel: false,
      receipts: [],
      runtimeReport: null,
    },
  };
  vi.spyOn(apiClient, "get").mockImplementation(async (path) => ({
    data: path.endsWith("/VAL-current")
      ? detail
      : { migrationId: "MIG-demo", items: [completed] },
  }));
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: detail });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RuntimeValidationPanel
        actorKey="reviewer"
        migrationId="MIG-demo"
        version={7}
        targetId="target"
        canEdit={false}
        canApprove
        assessmentReady
        storageReviewPending={0}
      />
    </QueryClientProvider>,
  );

  const staging = await screen.findByRole("region", {
    name: "Workload staging",
  });
  expect(
    within(staging).queryByRole("button", {
      name: "Deploy approved workloads",
    }),
  ).not.toBeInTheDocument();
  fireEvent.click(
    within(staging).getByRole("button", { name: "Approve workload staging" }),
  );
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-demo/validation-plans/VAL-current/staging-approve",
      {
        version: 2,
        planDigest: "stage-digest",
        reason: "Workload staging: approve",
      },
      expect.any(Object),
    ),
  );
});

it("discards stale cached choices and retries the same session export only after assessment", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  let stale = false;
  const recover = vi
    .fn()
    .mockRejectedValueOnce(
      new ApiError(
        "Target inventory could not be read.",
        409,
        "TARGET_NOT_READY",
      ),
    )
    .mockImplementation(async () => {
      stale = false;
    });
  const get = vi
    .spyOn(apiClient, "get")
    .mockImplementation(async (path, config) => {
      if (path.endsWith("/artifact-workspaces"))
        return {
          data: {
            workspaces: [{ workspaceId, namespaces: ["shop"], stale: false }],
          },
        };
      if (config?.params) {
        if (stale)
          throw new ApiError(
            "Refresh evidence",
            409,
            "VALIDATION_TARGET_STALE",
          );
        return {
          data: {
            exports: [{ exportId, createdAt: null }],
            selectedExportId: exportId,
            images: [],
            repositories: [],
            claimCandidates: [],
          },
        };
      }
      return { data: { migrationId: plan.migrationId, items: [] } };
    });
  render(
    <QueryClientProvider client={client}>
      <RuntimeValidationPanel
        actorKey="operator"
        migrationId={plan.migrationId}
        targetId="target"
        version={7}
        view="package"
        canEdit
        assessmentReady
        storageReviewPending={0}
        sessionExport={{ workspaceId, exportId }}
        onReassessTarget={recover}
      />
    </QueryClientProvider>,
  );
  const next = { name: "Continue to image mappings" };
  await waitFor(() => expect(screen.getByRole("button", next)).toBeEnabled());
  fireEvent.click(screen.getByRole("button", next));
  stale = true;
  await client.invalidateQueries();
  const retry = { name: "Reassess target and retry" };
  const button = await screen.findByRole("button", retry);
  expect(recover).not.toHaveBeenCalled();
  expect(screen.getByText("Awaiting reassessment")).toBeVisible();
  expect(screen.queryByRole("button", next)).toBeNull();
  expect(screen.getByText("Create source-only draft")).toBeDisabled();
  fireEvent.click(button);
  expect(
    await screen.findByText("Target inventory could not be read."),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", retry));
  await waitFor(() => expect(screen.getByRole("button", next)).toBeEnabled());
  expect(screen.getByLabelText("Eligible source export")).toHaveValue(exportId);
  expect(
    get.mock.calls
      .filter(([, config]) => config?.params)
      .map(([, config]) => config?.params),
  ).toEqual(Array(3).fill({ workspaceId, exportId }));
});
