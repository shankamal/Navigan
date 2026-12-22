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
import { apiClient, ApiError } from "@/shared/api/client";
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
  view: "package" | "staging" | "plan" | "verification" | "results",
  initial: Record<string, unknown>,
  {
    reviewer = false,
    claimCount,
    guided = false,
    replay = false,
    candidates = [],
    stale = false,
    workspaceStale = false,
    eligible,
    mismatch = false,
    otherWorkspace,
    selected = () => exportId,
  }: {
    reviewer?: boolean;
    claimCount?: number;
    guided?: boolean;
    replay?: boolean;
    candidates?: typeof claimOptions;
    stale?: boolean;
    workspaceStale?: boolean;
    eligible?: string[];
    mismatch?: boolean;
    otherWorkspace?: string;
    selected?: () => string;
  } = {},
) {
  let detail = initial;
  const reassess = vi.fn(async () => {
    stale = false;
  });
  const onScope = vi.fn(),
    onFiles = vi.fn(),
    onView = vi.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: initial });
  vi.spyOn(apiClient, "get").mockImplementation(async (path, config) => {
    if (stale && config?.params)
      throw new ApiError("Stale", 409, "VALIDATION_TARGET_STALE");
    return {
      data: path.endsWith("/artifact-workspaces")
        ? {
            workspaces: [
              ...(otherWorkspace
                ? [
                    {
                      workspaceId: otherWorkspace,
                      namespaces: ["shop"],
                      stale: false,
                    },
                  ]
                : []),
              { workspaceId, namespaces: ["shop"], stale: workspaceStale },
            ],
          }
        : config?.params
          ? {
              exports: (eligible ?? [selected()]).map((id) => ({
                exportId: id,
                createdAt: null,
              })),
              selectedExportId: mismatch
                ? selected()
                : ((config.params as { exportId?: string }).exportId ??
                  selected()),
              ...(replay
                ? { replaySummary: { selected: 9, excluded: 2, eligible: 7 } }
                : {}),
              claimCandidates: candidates,
              repositories: ["registry.test/pay", "registry.test/web"],
              images: [
                {
                  sourceImage: source,
                  suggestedRepository: "registry.test/pay",
                },
                { sourceImage: "web:v1", suggestedRepository: null },
              ],
            }
          : path.endsWith("/VAL-test")
            ? detail
            : { migrationId: plan.migrationId, items: [detail] },
    };
  });
  const panel = (screenView: typeof view) => (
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
        view={screenView}
        onView={onView}
        onReassessTarget={reassess}
        onScope={onScope}
        onFiles={onFiles}
        storageReviewPending={0}
      />
    </QueryClientProvider>
  );
  const mounted = render(panel(view));
  return {
    reassess,
    navigate: (next: typeof view) => mounted.rerender(panel(next)),
    onScope,
    onFiles,
    onView,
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
  expect(btn("Review deployment package")).toBeEnabled();
  fireEvent.click(btn("Review deployment package"));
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

it("keeps the source-only draft behind Advanced options and opens mappings without creating a draft", async () => {
  const { post } = open("package", plan, { guided: true });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  const advanced = screen.getByText("Advanced options");
  expect(advanced.closest("details")).not.toHaveAttribute("open");
  expect(screen.getByText("Create source-only draft")).not.toBeVisible();
  fireEvent.click(advanced);
  expect(btn("Create source-only draft")).toBeVisible();
  fireEvent.click(btn("Continue to image mappings"));
  expect(btn("Review claim bindings")).toBeDisabled();
  expect(post).not.toHaveBeenCalled();
});

it("submits only the sealed admission plan, then waits for an independent approval before offering dry-run", async () => {
  const draft = { ...plan, status: "DRAFT", admissionAction: "submit" };
  const { post, refresh } = open("plan", draft);
  const submit = await screen.findByRole("button", {
    name: "Submit admission plan for approval",
  });
  expect(screen.getByLabelText("Admission workflow")).toHaveTextContent(
    "Platform Architect",
  );
  fireEvent.click(submit);
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-test/validation-plans/VAL-test/submit",
      { version: 4, planDigest: "plan", reason: "Submit admission plan" },
      expect.any(Object),
    ),
  );
  await refresh({ ...plan, status: "SUBMITTED", admissionAction: "approve" });
  expect(
    screen.getByText("Awaiting Platform Architect approval"),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", {
      name: /Submit admission|Approve admission|Run admission/,
    }),
  ).toBeNull();
  fireEvent.click(btn("Refresh admission status"));
  await refresh({ ...plan, status: "APPROVED", admissionAction: "execute" });
  await waitFor(() => expect(btn("Run admission dry-run")).toBeEnabled());
  expect(post).toHaveBeenCalledTimes(1);
});

it("shows missing definitions for an incomplete preview and offers read-only recovery instead of submission", async () => {
  const blocked = {
    ...plan,
    status: "DRAFT",
    admissionAction: "submit",
    planDigest: null,
    context: {
      ...plan.context,
      sourcePreparation: {
        exportId,
        status: "SOURCE_COVERAGE_SNAPSHOT",
        targetPreview: {
          status: "OFFLINE_TARGET_PACKAGE_BLOCKED",
          reason: "MANIFEST_SCOPE_INCOMPLETE",
        },
        coverage: {
          selectedResources: 24,
          admissionShapeVerified: 17,
          targetPrerequisiteCount: 3,
          missingByKind: { Job: 2, PersistentVolumeClaim: 2 },
          targetReady: false,
          blockers: { SELECTED_DEFINITION_MISSING: 4 },
          resourceFindings: [
            {
              kind: "Job",
              name: "periodic-check-29962970",
              apiVersion: "batch/v1",
              namespace: "shop",
              preparationStatus: "MISSING",
              blockers: ["SELECTED_DEFINITION_MISSING"],
            },
          ],
        },
      },
    },
  };
  const { onScope, onFiles, post, refresh } = open("plan", blocked);
  await screen.findByText("Admission blocked");
  expect(screen.getByLabelText("Admission workflow")).toHaveTextContent(
    "Resolve blockers",
  );
  expect(screen.getByText(/historical CronJob run/)).toBeVisible();
  expect(screen.getByText("Job · shop/periodic-check-29962970")).toBeVisible();
  expect(screen.queryByRole("button", { name: /Submit admission/ })).toBeNull();
  fireEvent.click(btn("Resolve missing definitions"));
  fireEvent.click(btn("Review migration scope"));
  expect(onScope).toHaveBeenCalledOnce();
  expect(onFiles).toHaveBeenCalledOnce();
  await refresh({ ...blocked, planDigest: "inconsistent" });
  expect(screen.queryByRole("button", { name: /Submit admission/ })).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("navigates from completed admission to preflight without starting a job", async () => {
  const { post, onView } = open("results", plan);
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Continue to staging preflight",
    }),
  );
  expect(onView).toHaveBeenCalledWith("staging");
  expect(post).not.toHaveBeenCalled();
});

it("runs preflight only on request and keeps approval and deployment locked", async () => {
  const { post } = open("staging", plan);
  fireEvent.click(
    await screen.findByRole("button", { name: "Run staging preflight" }),
  );
  expect(screen.getByLabelText("Staging workflow")).toHaveTextContent(
    "Approve stagingPlatform Architect",
  );
  expect(
    screen.queryByRole("button", {
      name: /Submit workload staging|Approve workload staging|Deploy approved/,
    }),
  ).toBeNull();
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-test/validation-plans/VAL-test/staging-preflight",
      { version: 4, planDigest: "plan", reason: "Workload staging: preflight" },
      expect.any(Object),
    ),
  );
  expect(post).toHaveBeenCalledTimes(1);
});

function savedBlockedDraft(kind: string, checked = false) {
  return {
    ...plan,
    status: "DRAFT",
    planDigest: null,
    context: {
      ...plan.context,
      targetMappingSelection: {
        retainSourceNamespaces: true,
        images: [
          { sourceImage: source, targetRepository: "registry.test/pay" },
          { sourceImage: "web:v1", targetRepository: "registry.test/web" },
        ],
        claimBindings: [
          {
            namespace: "shop",
            statefulSet: "cache",
            template: "data",
            sourceClaim: "data-cache-0",
            ordinal: 0,
          },
        ],
      },
      sourcePreparation: {
        exportId,
        status: "SOURCE_COVERAGE_SNAPSHOT",
        targetPreview: {
          status: "OFFLINE_TARGET_PACKAGE_BLOCKED",
          reason: "MANIFEST_SCOPE_INCOMPLETE",
        },
        coverage: {
          selectedResources: 24,
          admissionShapeVerified: 17,
          targetPrerequisiteCount: 3,
          ...(checked ? { historicalJobExclusions: [] } : {}),
          missingByKind: { [kind]: 1 },
          targetReady: false,
          blockers: { SELECTED_DEFINITION_MISSING: 1 },
          resourceFindings: [
            {
              kind,
              name: "resource",
              apiVersion: kind === "Job" ? "batch/v1" : "v1",
              namespace: "shop",
              preparationStatus: "PENDING_EVIDENCE",
              blockers: ["SELECTED_DEFINITION_MISSING"],
            },
          ],
        },
      },
    },
  };
}

it("rechecks a legacy blocked draft with its original export and mappings after verified exclusions", async () => {
  const saved = savedBlockedDraft("Job");
  const { navigate, onView, post, onScope } = open("plan", saved, {
    guided: true,
    replay: true,
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Review saved package" }),
  );
  expect(onView).toHaveBeenCalledWith("package");
  navigate("package");
  await waitFor(() => expect(btn("Recheck validation inputs")).toBeEnabled());
  expect(
    screen.getByText("Historical Jobs excluded").nextElementSibling,
  ).toHaveTextContent("2");
  expect(
    screen.getByText("Eligible for replay").nextElementSibling,
  ).toHaveTextContent("7");
  expect(onScope).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(btn("Recheck validation inputs"));
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      "/migrations/MIG-test/validation-plans",
      {
        version: 8,
        workspaceId,
        exportId,
        targetPreview: saved.context.targetMappingSelection,
      },
      expect.anything(),
    ),
  );
});

it("takes a claim gap to bindings and opens the unchanged draft without another POST", async () => {
  const { navigate, onView, post } = open(
    "plan",
    savedBlockedDraft("PersistentVolumeClaim"),
    { guided: true },
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Review claim bindings" }),
  );
  navigate("package");
  expect(await screen.findByText("shop/data-cache-0")).toBeVisible();
  await waitFor(() => expect(btn("Review deployment package")).toBeEnabled());
  fireEvent.click(btn("Review deployment package"));
  const actions = screen.getByRole("navigation", {
    name: "Migration step actions",
  });
  const recheck = btn("Recheck validation inputs");
  const existing = btn("Open existing validation draft");
  expect(within(actions).getAllByRole("button")).toEqual([
    btn("Back to claim bindings"),
    recheck,
    existing,
  ]);
  expect(recheck).toBeDisabled();
  fireEvent.click(existing);
  expect(onView).toHaveBeenLastCalledWith("plan");
  expect(post).not.toHaveBeenCalled();
});

it("keeps a checked but unreviewed Job blocked and sends the engineer to collection", async () => {
  const { onFiles, post } = open("plan", savedBlockedDraft("Job", true));
  fireEvent.click(
    await screen.findByRole("button", { name: "Resolve missing definitions" }),
  );
  expect(onFiles).toHaveBeenCalledOnce();
  expect(post).not.toHaveBeenCalled();
});

const claimOptions = ["north", "south"].map((namespace) => ({
  namespace,
  statefulSet: "ledger",
  template: "logs",
  sourceClaim: "logs-ledger-3",
  ordinal: 3,
  requestedStorage: "20Gi",
}));

function emptyClaimDraft() {
  const saved = savedBlockedDraft("PersistentVolumeClaim", true);
  saved.context.targetMappingSelection.claimBindings = [];
  const prep = saved.context.sourcePreparation;
  prep.targetPreview.reason = "DEPLOYMENT_PACKAGE_INCOMPLETE";
  prep.coverage.resourceFindings = claimOptions.map(
    ({ namespace, sourceClaim }) => ({
      ...prep.coverage.resourceFindings[0],
      namespace,
      name: sourceClaim,
    }),
  );
  prep.coverage.blockers.SELECTED_DEFINITION_MISSING = 2;
  return saved;
}

it("recovers a blocked zero-binding draft, keeps pending edits across review and posts both reviewed namespaces once", async () => {
  const draft = emptyClaimDraft();
  const { navigate, post } = open("plan", draft, {
    guided: true,
    replay: true,
    candidates: claimOptions,
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Review claim bindings" }),
  );
  navigate("package");
  await screen.findByLabelText("Captured StatefulSet claim candidates");
  expect(btn("Review deployment package")).toBeDisabled();
  fireEvent.click(btn("Add reviewed bindings (2)"));
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(btn("Review deployment package"));
  expect(screen.getByText(/2 bindings in this preview/)).toBeVisible();
  navigate("plan");
  expect(
    await screen.findByText(/Your package edits are still in Preview/),
  ).toBeVisible();
  fireEvent.click(btn("Review claim bindings"));
  navigate("package");
  await waitFor(() => expect(btn("Review deployment package")).toBeEnabled());
  fireEvent.click(btn("Review deployment package"));
  fireEvent.click(btn("Create revised validation draft"));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post).toHaveBeenCalledWith(
    "/migrations/MIG-test/validation-plans",
    {
      version: 8,
      workspaceId,
      exportId,
      targetPreview: {
        ...draft.context.targetMappingSelection,
        claimBindings: claimOptions.map(
          ({ requestedStorage, ...binding }) => binding,
        ),
      },
    },
    expect.anything(),
  );
});

it("requires explicit review on a new migration and catches partial or removed bindings", async () => {
  const { post } = open("package", plan, {
    guided: true,
    candidates: claimOptions,
  });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  fireEvent.click(btn("Continue to image mappings"));
  fireEvent.change(screen.getByLabelText("Destination repository for web:v1"), {
    target: { value: "registry.test/web" },
  });
  fireEvent.click(btn("Review claim bindings"));
  expect(btn("Review deployment package")).toBeDisabled();
  fireEvent.change(
    screen.getByLabelText("Captured StatefulSet claim candidates"),
    { target: { value: "0" } },
  );
  expect(btn("Review deployment package")).toBeDisabled();
  fireEvent.click(btn("Add reviewed bindings (1)"));
  expect(btn("Review deployment package")).toBeEnabled();
  fireEvent.click(
    screen.getAllByRole("button", { name: "Remove claim binding" })[0],
  );
  expect(btn("Review deployment package")).toBeDisabled();
  expect(post).not.toHaveBeenCalled();
});

it("reassesses stale choices without creating a draft and restores the saved export for claim review", async () => {
  const { navigate, post, reassess } = open("plan", emptyClaimDraft(), {
    guided: true,
    candidates: claimOptions,
    stale: true,
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Review claim bindings" }),
  );
  navigate("package");
  fireEvent.click(
    await screen.findByRole("button", { name: "Reassess target and retry" }),
  );
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  expect(screen.getByLabelText("Eligible source export")).toHaveValue(exportId);
  expect(reassess).toHaveBeenCalledTimes(1);
  fireEvent.click(btn("Continue to image mappings"));
  fireEvent.click(btn("Review claim bindings"));
  expect(btn("Review deployment package")).toBeDisabled();
  expect(btn("Add reviewed bindings (2)")).toBeEnabled();
  expect(post).not.toHaveBeenCalled();
});
it("keeps ambiguous owners out of bulk review and checks the chosen ordinal", async () => {
  const duplicate = { ...claimOptions[0], statefulSet: "ledger-alt" };
  const { navigate, post } = open("plan", emptyClaimDraft(), {
    guided: true,
    candidates: [...claimOptions, duplicate],
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Review claim bindings" }),
  );
  navigate("package");
  fireEvent.click(
    await screen.findByRole("button", { name: "Add reviewed bindings (1)" }),
  );
  expect(btn("Review deployment package")).toBeDisabled();
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.change(
    screen.getByLabelText("Captured StatefulSet claim candidates"),
    { target: { value: "0" } },
  );
  expect(btn("Review deployment package")).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Ordinal 2"), {
    target: { value: "4" },
  });
  expect(btn("Review deployment package")).toBeDisabled();
  expect(post).not.toHaveBeenCalled();
});
it("preserves separately defined claims and never submits inferred bindings", async () => {
  const { post } = open("package", plan, {
    guided: true,
    candidates: claimOptions,
  });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  fireEvent.click(btn("Continue to image mappings"));
  fireEvent.change(screen.getByLabelText("Destination repository for web:v1"), {
    target: { value: "registry.test/web" },
  });
  fireEvent.click(btn("Review claim bindings"));
  fireEvent.click(screen.getByRole("checkbox", { name: /standalone PVC/ }));
  fireEvent.click(btn("Review deployment package"));
  fireEvent.click(btn("Create validation draft"));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post.mock.calls[0][1]).toMatchObject({
    targetPreview: { claimBindings: [] },
  });
});

it("requires claim review when an older draft also has excluded Job findings", async () => {
  const legacy = savedBlockedDraft("Job");
  const draft = emptyClaimDraft();
  const coverage = draft.context.sourcePreparation.coverage;
  delete coverage.historicalJobExclusions;
  coverage.resourceFindings.push(
    ...legacy.context.sourcePreparation.coverage.resourceFindings,
  );
  const { navigate, post } = open("plan", draft, {
    guided: true,
    replay: true,
    candidates: claimOptions,
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Review saved package" }),
  );
  navigate("package");
  const add = await screen.findByRole("button", {
    name: "Add reviewed bindings (2)",
  });
  expect(
    screen.queryByRole("button", { name: "Recheck validation inputs" }),
  ).toBeNull();
  expect(btn("Review deployment package")).toBeDisabled();
  fireEvent.click(add);
  fireEvent.click(btn("Review deployment package"));
  expect(btn("Create revised validation draft")).toBeEnabled();
  expect(post).not.toHaveBeenCalled();
});

const staleValidator = "VALIDATION_EXECUTOR_EVIDENCE_STALE";
function validatorDraft(reason = staleValidator) {
  const saved = savedBlockedDraft("PersistentVolumeClaim", true);
  return {
    ...saved,
    context: {
      ...saved.context,
      admissionPreparationBlocker: reason,
      sourcePreparation: {
        ...saved.context.sourcePreparation,
        targetPreview: {
          status: "OFFLINE_TARGET_PACKAGE_SNAPSHOT",
          report: {
            renderedResourceCount: 17,
            controllerManagedClaimCount: 1,
            publicationRequestCount: 2,
            blockers: [],
            executionReady: false,
            targetReady: false,
            targetResources: { counts: {} },
          },
        },
        coverage: {
          ...saved.context.sourcePreparation.coverage,
          resourceFindings: [],
          blockers: {},
          missingByKind: {},
        },
      },
    },
  };
}
const liveBlock = (blocker: string) => ({
  planExpiresAt: null,
  targetEvidenceExpiresAt: null,
  blocker,
});
it("shows saved package guidance in the admission sidebar before expanding validator checks", async () => {
  const { post, onView, navigate, reassess } = open("plan", validatorDraft(), {
    guided: true,
  });
  await screen.findByText("Admission blocked");
  const checks = screen
    .getByText("Target validator checks")
    .closest("details")!;
  expect(checks.open).toBe(false);
  const sidebar = screen.getByRole("complementary", {
    name: "Saved deployment package",
  });
  const review = within(sidebar).getByRole("button", {
    name: "Review saved package",
  });
  expect(review).toBeVisible();
  expect(review).toHaveAccessibleDescription(/without changing this draft/i);
  expect(
    within(sidebar).getByText(/only after the platform operator confirms/i),
  ).toBeVisible();
  expect(within(sidebar).getAllByRole("heading")[0]).toHaveTextContent(
    "Saved deployment package",
  );
  fireEvent.click(review);
  expect(onView).toHaveBeenCalledWith("package");
  navigate("package");
  await screen.findByRole("button", { name: "Recheck validation inputs" });
  expect(screen.getByText(/rechecking can create a new draft/i)).toBeVisible();
  expect(post).not.toHaveBeenCalled();
  expect(reassess).not.toHaveBeenCalled();
});

it("hides the saved package shortcut for live blockers, missing mappings and unrelated screens", async () => {
  const saved = validatorDraft();
  const { refresh, navigate, post } = open("plan", {
    ...saved,
    admissionReadiness: liveBlock(staleValidator),
  });
  await screen.findByText("Admission blocked");
  expect(screen.queryByText("Review saved package")).toBeNull();
  await refresh({
    ...saved,
    context: { ...saved.context, targetMappingSelection: undefined },
  });
  expect(screen.getByText("Admission blocked")).toBeVisible();
  expect(screen.queryByText("Review saved package")).toBeNull();
  await refresh(saved);
  expect(btn("Review saved package")).toBeVisible();
  navigate("results");
  expect(screen.queryByText("Review saved package")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("keeps a validator-blocked draft on admission and rechecks saved mappings only on explicit request", async () => {
  const saved = validatorDraft();
  const { post, onView, navigate, reassess } = open("plan", saved, {
    guided: true,
  });
  await screen.findByText("Admission blocked");
  expect(screen.queryByText("Review source export")).toBeNull();
  fireEvent.click(btn("Review validator readiness"));
  expect(
    screen.getByText(/recorded when this draft was created/i),
  ).toBeVisible();
  expect(onView).not.toHaveBeenCalled();
  expect(reassess).not.toHaveBeenCalled();
  fireEvent.click(btn("Review saved package"));
  expect(onView).toHaveBeenCalledWith("package");
  navigate("package");
  const recheck = await screen.findByRole("button", {
    name: "Recheck validation inputs",
  });
  await waitFor(() => expect(recheck).toBeEnabled());
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(recheck);
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post.mock.calls[0][1]).toEqual({
    version: 8,
    workspaceId,
    exportId,
    targetPreview: saved.context.targetMappingSelection,
  });
});
it.each(["DRAFT", "SUBMITTED", "APPROVED"])(
  "refreshes live %s validator evidence without opening the export or mutating a plan",
  async (status) => {
    const { post, onView, reassess } = open(
      "plan",
      {
        ...plan,
        status,
        admissionReadiness: liveBlock(staleValidator),
        admissionAction: "submit",
      },
      { reviewer: status === "SUBMITTED" },
    );
    await screen.findByText("Admission blocked");
    expect(screen.queryByText("Review source export")).toBeNull();
    const reads = vi.mocked(apiClient.get).mock.calls.length;
    fireEvent.click(btn("Check validator readiness"));
    await waitFor(() =>
      expect(vi.mocked(apiClient.get).mock.calls.length).toBeGreaterThan(reads),
    );
    expect(vi.mocked(apiClient.get).mock.calls.at(-1)?.[0]).toBe(
      "/migrations/MIG-test/validation-plans",
    );
    expect(onView).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
    expect(reassess).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", {
        name: /Submit admission|Approve admission|Run admission/,
      }),
    ).toBeNull();
  },
);
it("prioritizes stale assessment over older package findings", async () => {
  const { reassess, post, onView } = open("plan", {
    ...emptyClaimDraft(),
    admissionReadiness: liveBlock("VALIDATION_TARGET_STALE"),
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Reassess target" }),
  );
  await waitFor(() => expect(onView).toHaveBeenCalledWith("target"));
  expect(reassess).toHaveBeenCalledTimes(1);
  expect(post).not.toHaveBeenCalled();
});
it("shows reassessment failures on admission without restarting the export", async () => {
  const { reassess, onView, post } = open(
    "plan",
    validatorDraft("VALIDATION_TARGET_STALE"),
  );
  reassess.mockRejectedValueOnce(
    new ApiError("Target unavailable", 409, "TARGET_NOT_READY"),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Reassess target" }),
  );
  expect(await screen.findByText("Target unavailable")).toBeVisible();
  expect(onView).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
});
it("does not offer source export for registration or unknown blockers, but keeps genuine export recovery", async () => {
  const { refresh, onView, post } = open(
    "plan",
    validatorDraft("VALIDATION_EXECUTOR_NOT_ENABLED"),
  );
  await screen.findByText("Admission blocked");
  expect(screen.queryByText("Review source export")).toBeNull();
  expect(btn("Review validator registration")).toBeEnabled();
  await refresh(validatorDraft("UNRECOGNIZED_GATE"));
  expect(screen.queryByText("Review source export")).toBeNull();
  await refresh(validatorDraft("PUBLICATION_EXPORT_BINDING_MISMATCH"));
  fireEvent.click(btn("Review source export"));
  expect(onView).toHaveBeenCalledWith("package");
  expect(post).not.toHaveBeenCalled();
});
it("returns an expired plan to saved package review instead of source selection", async () => {
  const { onView, navigate, post } = open(
    "plan",
    {
      ...validatorDraft(),
      planDigest: "expired",
      admissionReadiness: liveBlock("VALIDATION_PLAN_EXPIRED"),
    },
    { guided: true },
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Review saved package" }),
  );
  expect(onView).toHaveBeenCalledWith("package");
  navigate("package");
  await waitFor(() => expect(btn("Recheck validation inputs")).toBeEnabled());
  expect(screen.queryByText("Review source export")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});
it("keeps saved validator recovery read-only for an architect", async () => {
  const { post, reassess } = open("plan", validatorDraft(), { reviewer: true });
  await screen.findByText("Admission blocked");
  fireEvent.click(screen.getByText("Target validator checks"));
  expect(
    screen.queryByRole("button", {
      name: /Review saved package|Review source export|Approve admission|Cancel draft|Reassess target/,
    }),
  ).toBeNull();
  expect(reassess).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
});

it("resumes the matching saved images and bindings from source export without discarding edits on Back", async () => {
  const saved = savedBlockedDraft("PersistentVolumeClaim", true);
  saved.context.sourcePreparation.coverage.resourceFindings[0].name =
    "data-cache-0";
  const { post, onView } = open("package", saved, { guided: true });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  fireEvent.click(btn("Continue to image mappings"));
  const web = () => screen.getByLabelText("Destination repository for web:v1");
  expect(web()).toHaveValue("registry.test/web");
  fireEvent.change(web(), { target: { value: "registry.test/pay" } });
  fireEvent.click(btn("Back to export"));
  fireEvent.click(btn("Continue to image mappings"));
  expect(web()).toHaveValue("registry.test/pay");
  fireEvent.click(btn("Review claim bindings"));
  expect(screen.getByText("shop/data-cache-0")).toBeVisible();
  fireEvent.click(btn("Review deployment package"));
  expect(btn("Create revised validation draft")).toBeEnabled();
  expect(onView).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
});

it("opens a saved draft when the same image destinations arrive in a different order", async () => {
  const saved = savedBlockedDraft("PersistentVolumeClaim", true);
  saved.context.targetMappingSelection.images.reverse();
  const { navigate, post, onView } = open("plan", saved, { guided: true });
  fireEvent.click(
    await screen.findByRole("button", { name: "Review claim bindings" }),
  );
  navigate("package");
  await waitFor(() => expect(btn("Review deployment package")).toBeEnabled());
  fireEvent.click(btn("Review deployment package"));
  expect(btn("Recheck validation inputs")).toBeDisabled();
  fireEvent.click(btn("Open existing validation draft"));
  expect(onView).toHaveBeenLastCalledWith("plan");
  expect(post).not.toHaveBeenCalled();
});

it("rejects a foreign assessment plan even for the same version and cluster", async () => {
  const saved = savedBlockedDraft("PersistentVolumeClaim", true);
  const { post } = open("plan", { ...saved, migrationId: "MIG-other" });
  await waitFor(() => expect(apiClient.get).toHaveBeenCalled());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    /incompatible response/i,
  );
  expect(screen.queryByText("VAL-test")).toBeNull();
  expect(screen.queryByText("Review claim bindings")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("sends a stale saved workspace to Source export instead of a preview with an unusable action", async () => {
  const { post, navigate } = open(
    "plan",
    savedBlockedDraft("PersistentVolumeClaim"),
    { guided: true, workspaceStale: true },
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Review claim bindings" }),
  );
  navigate("package");
  expect(
    await screen.findByText(/No current workspace is available/),
  ).toBeVisible();
  expect(btn("Continue to image mappings")).toBeDisabled();
  expect(screen.queryByText("Review deployment package")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("requires an export review if the suggested export changes while editing", async () => {
  let selectedId = exportId;
  const { post, refresh } = open("package", plan, {
    guided: true,
    selected: () => selectedId,
  });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  fireEvent.click(btn("Continue to image mappings"));
  fireEvent.change(screen.getByLabelText("Destination repository for web:v1"), {
    target: { value: "registry.test/web" },
  });
  selectedId = "EXP-" + "d".repeat(32);
  await refresh(plan);
  expect(await screen.findByLabelText("Eligible source export")).toHaveValue(
    selectedId,
  );
  fireEvent.click(btn("Continue to image mappings"));
  expect(
    screen.getByLabelText("Destination repository for web:v1"),
  ).toHaveValue("");
  expect(post).not.toHaveBeenCalled();
});

it("reopens a validator-blocked draft from an older eligible export across multiple workspaces without writing", async () => {
  const newer = "EXP-" + "a".repeat(32);
  const { post, onView, reassess } = open("package", validatorDraft(), {
    guided: true,
    otherWorkspace: "AWS-" + "d".repeat(32),
    eligible: [newer, exportId],
    selected: () => newer,
  });
  await waitFor(() => expect(btn("Continue to image mappings")).toBeEnabled());
  expect(screen.getByLabelText("Artifact workspace")).toHaveValue(workspaceId);
  expect(screen.getByLabelText("Eligible source export")).toHaveValue(exportId);
  expect(apiClient.get).toHaveBeenCalledWith(
    "/migrations/MIG-test/validation-plans",
    { params: { workspaceId, exportId } },
  );
  fireEvent.click(btn("Continue to image mappings"));
  expect(
    screen.getByLabelText("Destination repository for web:v1"),
  ).toHaveValue("registry.test/web");
  fireEvent.click(btn("Review claim bindings"));
  expect(screen.getByText("shop/data-cache-0")).toBeVisible();
  fireEvent.click(btn("Review deployment package"));
  expect(btn("Recheck validation inputs")).toBeEnabled();
  fireEvent.click(btn("Open existing validation draft"));
  expect(onView).toHaveBeenCalledWith("plan");
  expect(post).not.toHaveBeenCalled();
  expect(reassess).not.toHaveBeenCalled();
});
it.each([true, false])(
  "keeps a different export isolated and leaves the draft accessible (saved export eligible %s)",
  async (eligible) => {
    const newer = "EXP-" + "e".repeat(32);
    const { post, onView } = open("package", validatorDraft(), {
      guided: true,
      eligible: eligible ? [newer, exportId] : [newer],
      selected: () => newer,
    });
    await waitFor(() =>
      expect(btn("Continue to image mappings")).toBeEnabled(),
    );
    if (eligible)
      fireEvent.change(screen.getByLabelText("Eligible source export"), {
        target: { value: newer },
      });
    await screen.findByText(/selection differs from the saved draft/i);
    expect(screen.getByLabelText("Eligible source export")).toHaveValue(newer);
    fireEvent.click(btn("Continue to image mappings"));
    expect(
      screen.getByLabelText("Destination repository for web:v1"),
    ).toHaveValue("");
    fireEvent.click(btn("Back to export"));
    fireEvent.click(btn("Open existing validation draft"));
    expect(onView).toHaveBeenCalledWith("plan");
    expect(post).not.toHaveBeenCalled();
  },
);

it("blocks a conflicting server selection on the exact saved export lookup", async () => {
  const newer = "EXP-" + "4".repeat(32);
  const { onView, post } = open("package", validatorDraft(), {
    guided: true,
    eligible: [newer, exportId],
    selected: () => newer,
    mismatch: true,
  });
  expect(
    await screen.findByText(/export selection could not be verified/),
  ).toBeVisible();
  expect(btn("Continue to image mappings")).toBeDisabled();
  fireEvent.click(btn("Open existing validation draft"));
  expect(onView).toHaveBeenCalledWith("plan");
  expect(post).not.toHaveBeenCalled();
});
