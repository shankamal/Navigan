import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import {
  MigrationNavigation,
  reviewSteps,
} from "@/modules/migration-management/migration-navigation";
import { RuntimeValidationPanel } from "@/modules/migration-management/runtime-validation-panel";
import { apiClient } from "@/shared/api/client";
import type { MigrationView } from "@/modules/migration-management/migration-views";
vi.mock("@/shared/config/runtime-config", () => ({
  runtimeConfig: () => ({ migrationTargetPreparation: true }),
}));
afterEach(() => vi.restoreAllMocks());

it("restores platform navigation without remounting the workspace or losing the selected stage", () => {
  const sidebar = document.createElement("aside");
  sidebar.id = "platform-navigation";
  sidebar.innerHTML =
    '<div class="sidebar-navigation"><nav class="sidebar-menu-scroll">Platform modules</nav></div>';
  document.body.appendChild(sidebar);
  try {
    const select = vi.fn();
    const { unmount } = render(
      <MigrationNavigation
        name="Orders"
        active={2}
        labels={reviewSteps}
        select={select}
        available={[1, 2]}
      />,
    );
    const rail = within(sidebar);
    expect(rail.getAllByRole("listitem")).toHaveLength(4);
    expect(
      rail.getByRole("button", { name: "Workload staging" }),
    ).toBeDisabled();
    fireEvent.click(rail.getByRole("button", { name: "Back to Navigan" }));
    expect(rail.queryByRole("list")).toBeNull();
    fireEvent.click(rail.getByRole("button", { name: "Back to migration" }));
    expect(
      rail.getByRole("button", { name: "Admission" }).closest("li"),
    ).toHaveAttribute("aria-current", "step");
    expect(select).not.toHaveBeenCalled();
    unmount();
    expect(sidebar.textContent).toBe("Platform modules");
  } finally {
    sidebar.remove();
  }
});

const plan = {
  migrationId: "MIG-demo",
  planId: "VAL-current",
  planDigest: "admission-digest",
  version: 2,
  status: "COMPLETED",
  executionReady: false,
  context: {
    migrationVersion: 7,
    targetClusterId: "target",
    workspaceId: "AWS-demo",
    preparationBlockers: [],
  },
};
const resource = {
  apiVersion: "apps/v1",
  namespace: "shop",
  kind: "DaemonSet",
  name: "node-agent",
};
const stage = {
  stageId: "STG-original",
  stageDigest: "stage-digest",
  version: 4,
  status: "VERIFICATION_PENDING",
  expiresAt: "2026-12-16T15:28:39Z",
  targetEvidenceReference: "ref",
  submittedBy: "engineer",
  approvedBy: "reviewer",
  expectedResources: 1,
  canCancel: false,
  canVerify: true,
  receipts: [
    { taskId: "task-a", resource, status: "CREATED", uid: "receipt-uid" },
  ],
  runtimeReport: {
    status: "VERIFICATION_PENDING",
    healthScope: "RUNTIME",
    resources: [{ ...resource, status: "PENDING" }],
    controllerManagedClaims: [],
    applicationFunctionalHealth: "UNKNOWN",
    dataMigration: "UNKNOWN",
    trafficCutover: "UNKNOWN",
  },
  verification: {
    eligible: true,
    latest: {
      jobId: "VRF-later",
      status: "PASSED",
      requestedAt: "2026-12-19T11:30:00Z",
      observedAt: "2026-12-19T11:34:53Z",
      expiresAt: "2026-12-19T12:00:00Z",
      reportDigest: "vrf-digest",
      report: {
        status: "PASSED",
        resources: [{ ...resource, status: "READY" }],
        controllerManagedClaims: [],
      },
    },
  },
};
function mount(view: MigrationView, detail: Record<string, unknown>) {
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: detail });
  vi.spyOn(apiClient, "get").mockImplementation(async (path) => ({
    data: path.endsWith("/VAL-current")
      ? detail
      : { migrationId: plan.migrationId, items: [detail] },
  }));
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const onView = vi.fn();
  const ui = (selected: MigrationView) => (
    <QueryClientProvider client={client}>
      <RuntimeValidationPanel
        embedded
        view={selected}
        onView={onView}
        actorKey="reviewer"
        migrationId="MIG-demo"
        version={7}
        targetId="target"
        canEdit={false}
        canApprove
        assessmentReady
        storageReviewPending={0}
      />
    </QueryClientProvider>
  );
  const { rerender } = render(ui(view));
  return { post, change: (v: MigrationView) => rerender(ui(v)) };
}
it("keeps the historical stage distinct from the later read-only observation", async () => {
  const { post, change } = mount("receipts", {
    ...plan,
    stagingPreflightAvailable: true,
    stagingExecution: stage,
  });
  await screen.findByText("Resource creation receipts");
  expect(screen.getByText(/receipt-uid/)).toBeInTheDocument();
  expect(screen.queryByText(/VRF-later/)).toBeNull();
  change("verification");
  expect(await screen.findByText(/VRF-later/)).toBeVisible();
  expect(screen.queryByText("Resource creation receipts")).toBeNull();
  expect(
    screen.queryByRole("button", {
      name: /Verify staged workloads|Deploy approved workloads|Cancel staging/,
    }),
  ).toBeNull();
  expect(post).not.toHaveBeenCalled();
});
it("keeps approval unavailable when a plan has a readiness blocker", async () => {
  const { post } = mount("plan", {
    ...plan,
    status: "SUBMITTED",
    admissionAction: "approve",
    admissionReadiness: {
      planExpiresAt: null,
      targetEvidenceExpiresAt: null,
      blocker: "VALIDATION_CONTEXT_CHANGED",
    },
  });
  await screen.findByText("VAL-current");
  expect(screen.getByRole("alert")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Approve admission plan" }),
  ).toBeNull();
  expect(post).not.toHaveBeenCalled();
});
it("offers a staging approval only on the staging view and posts its stage digest", async () => {
  const { post, change } = mount("results", {
    ...plan,
    stagingPreflightAvailable: true,
    stagingExecutionAvailable: true,
    stagingExecution: {
      ...stage,
      receipts: [],
      verification: undefined,
      nextAction: "approve",
      status: "SUBMITTED",
      approvedBy: null,
      canVerify: false,
      runtimeReport: null,
    },
  });
  await screen.findByText("Review workload staging");
  expect(
    screen.queryByRole("button", { name: "Approve workload staging" }),
  ).toBeNull();
  change("staging");
  fireEvent.click(
    await screen.findByRole("button", { name: "Approve workload staging" }),
  );
  expect(post).toHaveBeenCalledWith(
    "/migrations/MIG-demo/validation-plans/VAL-current/staging-approve",
    expect.objectContaining({ version: 4, planDigest: "stage-digest" }),
    expect.any(Object),
  );
  expect(post).toHaveBeenCalledTimes(1);
});
