import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  within,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { RuntimeValidationPanel } from "@/modules/migration-management/runtime-validation-panel";
import { apiClient } from "@/shared/api/client";
import { EvidenceTable } from "@/modules/migration-management/migration-evidence";

vi.mock("@/shared/config/runtime-config", () => ({
  runtimeConfig: () => ({ migrationTargetPreparation: true }),
}));
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const workspaceId = "AWS-" + "b".repeat(32),
  exportId = "EXP-" + "c".repeat(32);
const digest = "sha256:" + "0123456789abcdef".repeat(4);
const source = "source.test:5000/shop/payment@" + digest;
const plan = {
  migrationId: "MIG-test",
  planId: "VAL-test",
  version: 4,
  executionReady: false,
  status: "COMPLETED",
  planDigest: "plan",
  context: {
    migrationVersion: 8,
    targetClusterId: "target",
    workspaceId,
    preparationBlockers: [],
  },
  stagingPreflightAvailable: true,
};
const stage = {
  stageId: "STG-test",
  stageDigest: "stage-one",
  version: 3,
  status: "APPROVED",
  expiresAt: "2036-12-04T15:02:00Z",
  targetEvidenceReference: "obs-test",
  submittedBy: "requester",
  approvedBy: "reviewer",
  expectedResources: 4,
  nextAction: "execute",
  canCancel: false,
  receipts: [],
  runtimeReport: null,
};
function open(
  view: "package" | "staging" | "plan" | "verification",
  initial: Record<string, unknown>,
  {
    reviewer = false,
    claimCount,
    guided = false,
  }: { reviewer?: boolean; claimCount?: number; guided?: boolean } = {},
) {
  let detail = initial;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: initial });
  vi.spyOn(apiClient, "get").mockImplementation(async (path, config) => ({
    data: path.endsWith("/artifact-workspaces")
      ? { workspaces: [{ workspaceId, namespaces: ["shop"], stale: false }] }
      : config?.params
        ? {
            exports: [{ exportId, createdAt: null }],
            selectedExportId: exportId,
            claimCandidates: [],
            repositories: ["registry.test/pay", "registry.test/web"],
            images: [
              { sourceImage: source, suggestedRepository: "registry.test/pay" },
              { sourceImage: "web:v1", suggestedRepository: null },
            ],
          }
        : path.endsWith("/VAL-test")
          ? detail
          : { migrationId: plan.migrationId, items: [detail] },
  }));
  render(
    <QueryClientProvider client={client}>
      <RuntimeValidationPanel
        actorKey={reviewer ? "architect" : "engineer"}
        version={8}
        migrationId="MIG-test"
        canEdit={!reviewer}
        canApprove={reviewer}
        claimCount={claimCount}
        preparationTabs={guided ? () => null : undefined}
        assessmentReady
        targetId="target"
        view={view}
        onView={vi.fn()}
        storageReviewPending={0}
      />
    </QueryClientProvider>,
  );
  return {
    post,
    refresh: async (next: Record<string, unknown>) => {
      detail = next;
      await act(async () => {
        await client.invalidateQueries();
      });
    },
  };
}
const btn = (name: string) => screen.getByRole("button", { name });
function mockModal() {
  const proto = HTMLDialogElement.prototype;
  const modal = Object.create(proto);
  Object.defineProperties(modal, {
    showModal: {
      value: function (this: HTMLDialogElement) {
        this.open = true;
      },
    },
    close: {
      value: function (this: HTMLDialogElement) {
        this.open = false;
      },
    },
  });
  // jsdom has no native modal implementation. Keep the platform methods intact outside this test.
  const ref = vi.spyOn(document, "createElement");
  const create = Document.prototype.createElement.bind(document);
  ref.mockImplementation((tag: string) => {
    const el = create(tag);
    if (tag === "dialog") Object.setPrototypeOf(el, modal);
    return el;
  });
}
it("preserves the full source digest and checks all images even when the unmapped row is filtered out", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal(
    "navigator",
    Object.create(navigator, { clipboard: { value: { writeText } } }),
  );
  const { post } = open("package", plan);
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  fireEvent.click(btn("Continue to image mappings"));
  expect(screen.getByText("1 of 2 mapped")).toBeVisible();
  fireEvent.change(screen.getByLabelText("Find image"), {
    target: { value: "payment" },
  });
  expect(btn("Continue to storage and claims")).toBeDisabled();
  fireEvent.click(btn("payment"));
  fireEvent.click(btn("Copy image digest"));
  await screen.findByText("Copied");
  expect(writeText).toHaveBeenCalledWith(digest);
  fireEvent.change(screen.getByLabelText("Find image"), {
    target: { value: "" },
  });
  fireEvent.change(screen.getByLabelText("Destination repository for web:v1"), {
    target: { value: "registry.test/web" },
  });
  expect(btn("Continue to storage and claims")).toBeEnabled();
  expect(screen.getByText("2 of 2 mapped")).toBeVisible();
  expect(post).not.toHaveBeenCalled();
});
it("filters uncertain creations without changing their receipt state", () => {
  render(
    <EvidenceTable
      title="Receipts"
      rows={["INTENT", "CREATED"].map((status, i) => ({
        key: String(i),
        name: "app-" + i,
        namespace: "shop",
        kind: "Deployment",
        status,
        detail: "task-" + i,
      }))}
    />,
  );
  fireEvent.change(screen.getByRole("combobox"), {
    target: { value: "INTENT" },
  });
  expect(screen.getByText("app-0")).toBeVisible();
  expect(screen.queryByText("app-1")).toBeNull();
  fireEvent.click(screen.getByText("app-0"));
  expect(screen.getByText("task-0")).toBeVisible();
});
it("cancels the dialog without submitting, then deploys only the confirmed stage version and digest", async () => {
  mockModal();
  const { post } = open("staging", { ...plan, stagingExecution: stage });
  fireEvent.click(
    await screen.findByRole("button", { name: "Deploy approved workloads" }),
  );
  fireEvent.click(btn("Go back"));
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(btn("Deploy approved workloads"));
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Deploy approved workloads",
    }),
  );
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post).toHaveBeenCalledWith(
    "/migrations/MIG-test/validation-plans/VAL-test/staging-execute",
    {
      version: 3,
      planDigest: "stage-one",
      reason: "Workload staging: execute",
    },
    expect.any(Object),
  );
});
it("refuses a stale deployment confirmation when refreshed evidence changes the approved stage", async () => {
  mockModal();
  const { refresh, post } = open("staging", {
    ...plan,
    stagingExecution: stage,
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Deploy approved workloads" }),
  );
  await refresh({
    ...plan,
    stagingExecution: {
      ...stage,
      version: 4,
      stageDigest: "stage-two",
      nextAction: undefined,
      status: "RUNNING",
    },
  });
  await screen.findByText("Staging workloads");
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Deploy approved workloads",
    }),
  );
  expect(await screen.findByText(/Staging changed/)).toBeVisible();
  expect(post).not.toHaveBeenCalled();
});
it("requires explicit draft cancellation and uses the plan version", async () => {
  mockModal();
  const { post } = open("plan", {
    ...plan,
    status: "DRAFT",
    admissionAction: "submit",
  });
  fireEvent.click(await screen.findByRole("button", { name: "Cancel draft" }));
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(btn("Cancel validation draft"));
  expect(post).toHaveBeenCalledWith(
    "/migrations/MIG-test/validation-plans/VAL-test/cancel",
    { version: 4, reason: "Cancel runtime validation draft" },
    expect.any(Object),
  );
});
it("uses verification authorization without exposing a deployment control", async () => {
  const { post } = open("verification", {
    ...plan,
    stagingExecution: {
      ...stage,
      status: "VERIFICATION_PENDING",
      nextAction: undefined,
      canVerify: true,
      verification: { eligible: true, latest: null },
    },
  });
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Verify staged workloads (read-only)",
    }),
  );
  expect(
    screen.queryByRole("button", { name: "Deploy approved workloads" }),
  ).toBeNull();
  expect(post).toHaveBeenCalledWith(
    "/migrations/MIG-test/validation-plans/VAL-test/staging-verify",
    { version: 3, planDigest: "stage-one", reason: "Workload staging: verify" },
    expect.any(Object),
  );
});

it("guides the engineer from preflight to a separate submission without triggering a write on refresh", async () => {
  const preflight = {
    jobId: "PRE-1",
    status: "RUNNING",
    expiresAt: "2036-12-04T15:02:00Z",
  };
  const { post, refresh } = open("staging", {
    ...plan,
    stagingPreflight: preflight,
  });
  await screen.findByText(/Preflight is in progress/);
  const footer = within(
    screen.getByRole("navigation", { name: "Migration step actions" }),
  );
  fireEvent.click(
    footer.getByRole("button", { name: "Refresh staging status" }),
  );
  expect(
    footer.queryByRole("button", { name: /Submit workload staging/ }),
  ).toBeNull();
  await refresh({
    ...plan,
    stagingPreflight: { ...preflight, status: "COMPLETED" },
    stagingExecutionAvailable: true,
    stagingCanSubmit: true,
  });
  expect(
    await footer.findByRole("button", { name: /Submit workload staging/ }),
  ).toBeEnabled();
  expect(
    footer.queryByRole("button", { name: "Deploy approved workloads" }),
  ).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("keeps claim bindings behind the last image mapping in the guided package", async () => {
  const { post } = open("package", plan, { guided: true });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  fireEvent.click(btn("Continue to image mappings"));
  expect(btn("Review claim bindings")).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Destination repository for web:v1"), {
    target: { value: "registry.test/web" },
  });
  fireEvent.click(btn("Review claim bindings"));
  expect(btn("Review preview inputs")).toBeEnabled();
  fireEvent.click(btn("Review preview inputs"));
  expect(btn("Create validation draft")).toBeEnabled();
  expect(post).not.toHaveBeenCalled();
});

const observedPreflight = {
  ...plan,
  stagingExecutionAvailable: true,
  stagingCanSubmit: true,
  stagingPreflight: {
    jobId: "PRE-test",
    status: "COMPLETED",
    expiresAt: "2036-12-04T15:02:00Z",
  },
  stagingReadiness: {
    status: "PREFLIGHT_OBSERVED_WITH_BLOCKERS",
    executionReady: false,
    blockers: [
      "STAGING_EXECUTOR_REQUIRED",
      "WORKLOAD_PULL_AUTHORIZATION_REQUIRED",
      "STAGING_TRAFFIC_AND_DATA_REVIEW_REQUIRED",
    ],
  },
};
it("explains separate operator evidence and sends only the requested staging submission", async () => {
  const { post } = open("staging", observedPreflight);
  await screen.findByText(/Navigan checks separate operator evidence/);
  expect(
    screen.getByText("Preflight found checks that require separate evidence"),
  ).toBeVisible();
  expect(screen.getByText(/Verify the staging executor/)).toBeVisible();
  expect(screen.getByText(/Confirm that workloads can pull/)).toBeVisible();
  expect(screen.getByText(/Check traffic isolation/)).toBeVisible();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(btn("Submit workload staging for approval"));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post).toHaveBeenCalledWith(
    "/migrations/MIG-test/validation-plans/VAL-test/staging-submit",
    { version: 4, planDigest: "plan", reason: "Workload staging: submit" },
    expect.any(Object),
  );
});
it.each(["QUEUED", "RUNNING", "FAILED", "STALE"])(
  "keeps staging submission unavailable with a %s preflight despite a mismatched submit flag",
  async (status) => {
    const { post } = open("staging", {
      ...observedPreflight,
      stagingPreflight: { ...observedPreflight.stagingPreflight, status },
    });
    await screen.findByRole("region", { name: "Workload staging" });
    expect(
      screen.queryByRole("button", { name: /Submit workload staging/ }),
    ).toBeNull();
    if (["RUNNING", "QUEUED"].includes(status)) {
      expect(screen.getByText("Waiting for preflight results")).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Run staging preflight" }),
      ).toBeNull();
    } else expect(btn("Run staging preflight")).toBeEnabled();
    expect(post).not.toHaveBeenCalled();
  },
);
it.each([
  [1, "Review the controller-managed claim."],
  [2, "Review both controller-managed claims."],
  [5, "Review all controller-managed claims."],
] as const)(
  "uses the current scope for %i claims and keeps unknown evidence visible",
  async (claimCount, label) => {
    const { post } = open(
      "staging",
      {
        ...plan,
        stagingReadiness: {
          status: "PREFLIGHT_REQUIRED",
          executionReady: false,
          blockers: [
            "CONTROLLER_MANAGED_CLAIM_REVIEW_REQUIRED",
            "NEW_TARGET_EVIDENCE_REQUIRED",
          ],
        },
      },
      { claimCount },
    );
    await screen.findByText(label);
    expect(screen.getByText("new target evidence required")).toBeVisible();
    expect(btn("Run staging preflight")).toBeEnabled();
    expect(post).not.toHaveBeenCalled();
  },
);
it("keeps both independent approvals separate for the architect and withholds deployment", async () => {
  const { post, refresh } = open("staging", observedPreflight, {
    reviewer: true,
  });
  await screen.findByRole("region", { name: "Workload staging" });
  expect(
    screen.queryByRole("button", {
      name: /Submit workload staging|Run staging preflight/,
    }),
  ).toBeNull();
  const submitted = {
    ...observedPreflight,
    stagingCanSubmit: false,
    stagingExecution: {
      ...stage,
      status: "SUBMITTED",
      approvedBy: null,
      nextAction: "approve",
    },
  };
  await refresh(submitted);
  fireEvent.click(
    await screen.findByRole("button", { name: "Approve workload staging" }),
  );
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-test/validation-plans/VAL-test/staging-approve",
      {
        version: 3,
        planDigest: "stage-one",
        reason: "Workload staging: approve",
      },
      expect.any(Object),
    ),
  );
  await refresh({ ...submitted, stagingExecution: stage });
  expect(
    screen.queryByRole("button", {
      name: /Deploy approved workloads|Approve workload staging/,
    }),
  ).toBeNull();
  expect(post).toHaveBeenCalledTimes(1);
});
it("allows the architect to approve the submitted admission plan without running the dry run", async () => {
  const { post, refresh } = open(
    "plan",
    {
      ...plan,
      status: "SUBMITTED",
      admissionAction: "approve",
      submittedBy: "engineer",
    },
    { reviewer: true },
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Approve admission plan" }),
  );
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-test/validation-plans/VAL-test/approve",
      expect.objectContaining({ version: 4, planDigest: "plan" }),
      expect.any(Object),
    ),
  );
  await refresh({ ...plan, status: "APPROVED", admissionAction: "execute" });
  expect(
    screen.queryByRole("button", {
      name: /Run admission dry-run|Approve admission plan/,
    }),
  ).toBeNull();
  expect(post).toHaveBeenCalledTimes(1);
});
