import { apiClient } from "@/shared/api/client";
import * as config from "@/shared/config/runtime-config";
import { runtimeEvidence } from "@/modules/migration-management/dashboard-runtime";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { onTestFinished, afterEach, beforeEach, expect, it, vi } from "vitest";
import { MigrationManagementPage } from "@/modules/migration-management";

const api = vi.hoisted(() => ({
  list: vi.fn(),
  get: vi.fn(),
  sources: vi.fn(),
  action: vi.fn(),
  identity: { subject: "engineer", roles: ["CLOUD_ENGINEER"] },
}));
vi.mock("@/shared/auth/auth-provider", () => ({
  useAuth: () => ({ identity: api.identity }),
}));
vi.mock("@/modules/migration-management/service", () => ({
  migrations: { list: api.list, get: api.get, action: api.action },
  sourceClusters: { list: api.sources },
}));

const rows = [
  "DRAFT",
  "ASSESSMENT_READY",
  "UNDER_REVIEW",
  "FAILED",
  "APPROVED",
  "CANCELLED",
  "NEW_STATE",
].map((status, i) => ({
  migrationId: "MIG-" + i,
  customerName: "Example",
  customerId: "CUS-1",
  name: "Project " + i,
  sourcePlatform: "SELF_MANAGED_KUBERNETES",
  targetPlatform: "EKS",
  status,
  createdBy: i === 1 ? "other" : "engineer",
  version: 1,
  executionMode: "ASSESSMENT_ONLY",
  updatedAt: "2026-12-19T09:00:00Z",
}));
const openDashboard = (sourceFirst = true) =>
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { staleTime: 60_000 } } })
      }
    >
      <MigrationManagementPage sourceFirst={sourceFirst} />
    </QueryClientProvider>,
  );
const table = () => within(screen.getByRole("table"));
const click = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));
beforeEach(() => {
  vi.resetAllMocks();
  api.identity.roles = ["CLOUD_ENGINEER"];
  api.list.mockResolvedValue({ items: rows, pagination: { totalPages: 1 } });
  api.get.mockImplementation(async (id: string) => ({
    ...rows.find((r) => r.migrationId === id),
    sourceConfiguration: { sourceClusterId: "SRC-1" },
    targetConfiguration: { clusterName: "target-east" },
  }));
  api.sources.mockResolvedValue({
    items: [
      {
        sourceClusterId: "SRC-1",
        customerId: "CUS-other",
        name: "wrong-customer",
      },
      { sourceClusterId: "SRC-1", customerId: "CUS-1", name: "source-west" },
    ],
  });
});

it("loads names only for visible rows, shares the customer query and preserves report navigation", async () => {
  openDashboard();
  await screen.findAllByText("source-west");
  expect(api.get).toHaveBeenCalledTimes(5);
  expect(api.sources).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("wrong-customer")).toBeNull();
  expect(screen.getAllByText("target-east")).toHaveLength(5);
  expect(
    table().getAllByRole("link", { name: "View report" })[0],
  ).toHaveAttribute("href", "/migrations/MIG-1#assessment-report-title");
  click("Next page");
  expect(table().getByText("Project 6")).toBeInTheDocument();
  expect(screen.getByText("6–7 of 7 records")).toBeInTheDocument();
  click("My work");
  expect(table().getByText("Project 0")).toBeInTheDocument();
  expect(table().queryByText("Project 1")).toBeNull();
  expect(table().queryByText("Project 5")).toBeNull();
  expect(api.action).not.toHaveBeenCalled();
});

it("scopes the queues, stage and status filters, and keeps the chart independent of the list", async () => {
  openDashboard();
  await screen.findByText("Project 0");
  click("Ready for me 1");
  expect(table().getAllByRole("row")).toHaveLength(2);
  click("Awaiting review");
  expect(table().getByText("Project 2")).toBeInTheDocument();
  click("Needs attention 1");
  expect(table().getByText("Project 3")).toBeInTheDocument();
  click("Archived");
  expect(table().getByText("Project 5")).toBeInTheDocument();
  click("All assessments");
  fireEvent.change(screen.getByLabelText("Stage"), {
    target: { value: "Review & approval" },
  });
  expect(table().getAllByRole("row")).toHaveLength(3);
  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "APPROVED" },
  });
  expect(table().getAllByRole("row")).toHaveLength(2);
  expect(table().getByText("Project 4")).toBeInTheDocument();
  expect(screen.getByRole("img", { name: /Total: 7/ })).toBeInTheDocument();
  click("Filter platforms");
  expect(screen.getByLabelText("Target platform")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Search migrations"), {
    target: { value: "nonexistent" },
  });
  click("Reset filters");
  click("Board");
  expect(screen.getByText("Project 6")).toBeInTheDocument();
  expect(api.action).not.toHaveBeenCalled();
});

it("falls back to platforms for inaccessible, stale or unrelated details", async () => {
  api.list.mockResolvedValue({ items: rows.slice(0, 3) });
  api.get
    .mockRejectedValueOnce(new Error("Unavailable"))
    .mockResolvedValueOnce({
      ...rows[1],
      version: 2,
      targetConfiguration: { clusterName: "stale" },
    })
    .mockResolvedValueOnce({
      ...rows[2],
      customerId: "other",
      targetConfiguration: { clusterName: "private" },
    });
  openDashboard();
  await screen.findByText("Project 0");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  expect(table().getAllByText("Amazon EKS")).toHaveLength(3);
  expect(screen.queryByText(/private|stale/)).toBeNull();
  expect(api.sources).not.toHaveBeenCalled();
});

it("keeps the existing overview and permission checks for architects", async () => {
  api.identity.roles = ["PLATFORM_ARCHITECT"];
  openDashboard();
  await screen.findByText("Project 0");
  expect(
    screen.getByRole("heading", { name: "Migration Overview" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("New migration assessment")).toBeNull();
  expect(screen.queryByLabelText("Assessment views")).toBeNull();
  expect(api.get).not.toHaveBeenCalled();
});

it("shows an error instead of misleading counts and refreshes to an empty portfolio", async () => {
  api.list
    .mockRejectedValueOnce(new Error("Unavailable"))
    .mockResolvedValue({ items: [] });
  openDashboard();
  expect(screen.getByText(/Loading migration assessments/)).toBeInTheDocument();
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to load");
  expect(screen.queryByText("Assessment status")).toBeNull();
  click("Refresh migration assessments");
  await screen.findByText("No migration assessments yet");
  expect(api.list).toHaveBeenCalledTimes(2);
  expect(api.get).not.toHaveBeenCalled();
});

it("keeps assessments after the first API page reachable", async () => {
  api.list
    .mockResolvedValueOnce({ items: rows, pagination: { totalPages: 2 } })
    .mockResolvedValueOnce({
      items: [{ ...rows[0], migrationId: "MIG-101", name: "Later project" }],
      pagination: { totalPages: 2 },
    });
  openDashboard();
  await screen.findByText("Project 0");
  click("Next group");
  await screen.findByText("Later project");
  expect(api.list).toHaveBeenLastCalledWith(expect.anything(), 1);
  expect(screen.getByRole("button", { name: "Next group" })).toBeDisabled();
});

it("honors explicit view-only grants and an unselected destination", async () => {
  api.list.mockResolvedValue({ items: [rows[0]] });
  api.get.mockResolvedValue({
    ...rows[0],
    sourceConfiguration: {},
    targetConfiguration: {},
  });
  Object.assign(api.identity, { privileges: ["migration.view"] });
  try {
    openDashboard();
    await screen.findByText("Not selected");
    expect(screen.queryByText("New migration assessment")).toBeNull();
    fireEvent.click(screen.getByLabelText("Actions for Project 0"));
    expect(screen.queryByText("Delete assessment")).toBeNull();
    expect(screen.queryByText(/Cancel and archive/i)).toBeNull();
    expect(api.sources).not.toHaveBeenCalled();
  } finally {
    Reflect.deleteProperty(api.identity, "privileges");
  }
});

it("applies both platform filters and searches the displayed platform labels", async () => {
  api.list.mockResolvedValue({
    items: [
      rows[0],
      { ...rows[1], sourcePlatform: "GKE", targetPlatform: "AKS" },
      { ...rows[2], targetPlatform: "AKS" },
    ],
  });
  openDashboard();
  await screen.findByText("Project 0");
  click("Filter platforms");
  fireEvent.change(screen.getByLabelText("Source platform"), {
    target: { value: "SELF_MANAGED_KUBERNETES" },
  });
  fireEvent.change(screen.getByLabelText("Target platform"), {
    target: { value: "AKS" },
  });
  expect(table().getAllByRole("row")).toHaveLength(2);
  expect(table().getByText("Project 2")).toBeInTheDocument();
  click("All assessments");
  fireEvent.change(screen.getByLabelText("Search migrations"), {
    target: { value: "amazon eks" },
  });
  expect(table().getAllByRole("row")).toHaveLength(2);
  expect(table().getByText("Project 0")).toBeInTheDocument();
});

function verifiedPlan(migrationId = "MIG-1") {
  const deployment = {
    kind: "Deployment",
    apiVersion: "apps/v1",
    name: "store",
    namespace: "shop",
  };
  const service = { ...deployment, apiVersion: "v1", kind: "Service" };
  const claim = { ...service, kind: "PersistentVolumeClaim", name: "cache-0" };
  const observedAt = "2026-12-19T11:34:53.127642+00:00";
  const report = {
    status: "HEALTHY",
    observedAt,
    healthScope: "CONTROLLER_READINESS_AND_PVC_BINDING",
    resources: [
      { ...service, status: "CONFIGURED" },
      { ...deployment, status: "READY" },
    ],
    controllerManagedClaims: [{ ...claim, status: "READY" }],
  };
  return {
    migrationId,
    planId: "VAL-current",
    version: 3,
    status: "COMPLETED",
    context: {
      migrationVersion: 1,
      targetClusterId: "east",
      sourcePreparation: {
        targetPreview: {
          status: "OFFLINE_TARGET_PACKAGE_SNAPSHOT",
          report: {
            controllerManagedClaimCount: 1,
            controllerManagedClaims: [claim],
          },
        },
      },
    },
    stagingPreflight: { status: "STALE" },
    stagingExecution: {
      stageId: "STG-original",
      admissionPlanId: "VAL-current",
      status: "VERIFICATION_PENDING",
      expectedResources: 2,
      receipts: [deployment, service].map((resource, i) => ({
        taskId: "task-" + i,
        uid: "uid-" + i,
        resource,
        status: "CREATED",
      })),
      runtimeReport: { status: "VERIFICATION_PENDING" },
      verification: {
        eligible: false,
        latest: {
          status: "PASSED",
          jobId: "VRF-check",
          observedAt,
          reportDigest: "a".repeat(64),
          report,
        },
      },
    },
  };
}

it("accepts a healthy original stage without a later check, including workloads without claims", () => {
  const p = verifiedPlan();
  const { verification, ...stage } = p.stagingExecution;
  const report = { ...verification.latest.report, controllerManagedClaims: [] };
  p.context.sourcePreparation.targetPreview.report = {
    controllerManagedClaimCount: 0,
    controllerManagedClaims: [],
  };
  const healthy = { ...stage, status: "STAGED", runtimeReport: report };
  expect(runtimeEvidence(p, { ...p, stagingExecution: healthy })).toMatchObject(
    { resources: 2, claims: 0 },
  );
  expect(
    runtimeEvidence(p, {
      ...p,
      stagingExecution: {
        ...healthy,
        verification: { latest: { status: "FAILED" } },
      },
    }),
  ).toBeNull();
});

it.each([
  "QUEUED",
  "RUNNING",
  "FAILED",
  "wrong stage",
  "missing receipt",
  "intent",
  "duplicate uid",
  "mismatched resource",
  "missing claim",
  "pending claim",
  "wrong readiness",
  "bad timestamp",
  "bad digest",
  "incomplete plan",
  "cleanup",
  "missing report",
])("does not promote %s evidence", (reason) => {
  const p = verifiedPlan();
  const s = p.stagingExecution;
  const latest = s.verification.latest;
  const r = latest.report;
  switch (reason) {
    case "wrong stage":
      s.admissionPlanId = "VAL-old";
      break;
    case "missing receipt":
      s.receipts.pop();
      break;
    case "intent":
      s.receipts[0].status = "INTENT";
      break;
    case "duplicate uid":
      s.receipts[0].uid = s.receipts[1].uid;
      break;
    case "mismatched resource":
      r.resources[1].namespace = "other";
      break;
    case "missing claim":
      r.controllerManagedClaims = [];
      break;
    case "pending claim":
      r.controllerManagedClaims[0].status = "PENDING";
      break;
    case "wrong readiness":
      r.resources[1].status = "CONFIGURED";
      break;
    case "bad timestamp":
      latest.observedAt = "invalid";
      break;
    case "bad digest":
      latest.reportDigest = "";
      break;
    case "incomplete plan":
      p.status = "APPROVED";
      break;
    case "cleanup":
      s.status = "CLEANUP_REQUIRED";
      break;
    case "missing report":
      Reflect.deleteProperty(latest, "report");
      break;
    default:
      latest.status = reason;
  }
  expect(runtimeEvidence(verifiedPlan(), p)).toBeNull();
});

afterEach(() => vi.restoreAllMocks());

function withEvidence() {
  vi.spyOn(config, "runtimeConfig").mockReturnValue({
    ...config.runtimeConfig(),
    migrationTargetPreparation: true,
  });
  api.get.mockImplementation(async (id: string) => ({
    ...rows.find((m) => m.migrationId === id),
    targetConfiguration: { clusterId: "east", clusterName: "target-east" },
  }));
  return vi.spyOn(apiClient, "get").mockImplementation(async (url) => {
    const id = url.split("/")[2];
    const p = verifiedPlan(id);
    if (id === "MIG-2") throw new Error("denied");
    return {
      data: url.endsWith("/validation-plans")
        ? { migrationId: id, items: [p] }
        : p,
    };
  });
}

it("shows verified outcomes across assessments, queues, filters and board without changing governance actions", async () => {
  const reads = withEvidence();
  // jsdom lacks native dialog methods.
  const open = vi.fn(function (this: HTMLDialogElement) {
    this.open = true;
  });
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { value: open, configurable: true },
    close: { value: vi.fn(), configurable: true },
  });
  onTestFinished(() => {
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
    Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
  });
  api.list.mockResolvedValue({
    items: rows.map((r) => ({ ...r, createdBy: "engineer" })),
  });
  openDashboard();
  await screen.findByRole("img", { name: /Workloads Migrated: 2.*Total: 7/ });
  expect(table().getAllByText("Runtime verified")).toHaveLength(2);
  expect(table().getAllByText("Workloads Migrated")).toHaveLength(2);
  expect(table().getByText("under review")).toBeInTheDocument();
  const row = within(table().getByText("Project 1").closest("tr")!);
  expect(row.getByText("Workload migration")).toBeInTheDocument();
  expect(row.getByText("View feasibility report")).toHaveAttribute(
    "href",
    "/migrations/MIG-1#assessment-report-title",
  );
  expect(row.getByText("Cancel and archive")).toBeInTheDocument();
  fireEvent.click(row.getByText("View verification"));
  expect(open).toHaveBeenCalled();
  const dialog = within(screen.getByRole("dialog"));
  expect(row.getByText(/^Verified$/).querySelector("time")).toHaveAttribute(
    "datetime",
  );
  expect(dialog.getByText("Resources confirmed")).toBeVisible();
  const technical = dialog.getByText("Technical details");
  expect(technical.parentElement).not.toHaveAttribute("open");
  fireEvent.click(technical);
  expect(technical.parentElement).toHaveAttribute("open");
  expect(dialog.getByText("VRF-check")).toBeInTheDocument();
  expect(dialog.getByText("STG-original")).toBeInTheDocument();
  expect(dialog.getByText(/Open target/)).toHaveAttribute(
    "href",
    "/migrations/MIG-1/plan",
  );
  click("Close dialog");
  click("Ready for me 1");
  expect(table().queryByText("Project 1")).toBeNull();
  click("All assessments");
  fireEvent.change(screen.getByLabelText("Stage"), {
    target: { value: "Workload migration" },
  });
  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "WORKLOADS_MIGRATED" },
  });
  expect(table().getAllByRole("row")).toHaveLength(3);
  click("Board");
  const lane = within(screen.getByLabelText("Workload migration assessments"));
  expect(lane.getAllByText("Runtime verified")).toHaveLength(2);
  expect(reads).toHaveBeenCalledTimes(5);
  expect(api.action).not.toHaveBeenCalled();
});

it("drops verification when refreshing an unchanged assessment after access fails", async () => {
  const reads = withEvidence();
  api.list.mockResolvedValue({ items: [rows[1]] });
  openDashboard();
  await screen.findByText("Runtime verified");
  reads.mockRejectedValue(new Error("forbidden"));
  click("Refresh migration assessments");
  await waitFor(() => expect(reads).toHaveBeenCalledTimes(3));
  expect(table().queryByText("Runtime verified")).toBeNull();
  expect(table().getByText("assessment ready")).toBeInTheDocument();
  expect(table().getByText("View report")).toBeInTheDocument();
});

it.each([
  "current draft",
  "wrong migration",
  "wrong target",
  "old version",
  "detail drift",
])("keeps the original status for %s", async (reason) => {
  const reads = withEvidence();
  api.list.mockResolvedValue({ items: [rows[1]] });
  const p = verifiedPlan();
  const current = structuredClone(p);
  if (reason === "wrong target") current.context.targetClusterId = "west";
  if (reason === "old version") current.context.migrationVersion = 2;
  if (reason === "wrong migration") current.migrationId = "MIG-other";
  reads.mockResolvedValueOnce({
    data: {
      migrationId: p.migrationId,
      items:
        reason === "current draft"
          ? [{ ...p, planId: "VAL-new", status: "DRAFT" }, p]
          : [current],
    },
  });
  if (reason === "detail drift")
    reads.mockResolvedValueOnce({ data: { ...p, version: 4 } });
  const view = openDashboard();
  await waitFor(() =>
    expect(reads).toHaveBeenCalledTimes(reason === "detail drift" ? 2 : 1),
  );
  await waitFor(() =>
    expect(view.container.querySelector("table")).toHaveTextContent(
      "target-east",
    ),
  );
  expect(table().queryByText("Runtime verified")).toBeNull();
  expect(table().getByText("assessment ready")).toBeInTheDocument();
});

it.each(["architect", "no grant", "disabled"])(
  "does not request plan evidence for %s",
  async (reason) => {
    const reads = withEvidence();
    if (reason === "architect") api.identity.roles = ["PLATFORM_ARCHITECT"];
    if (reason === "no grant") Object.assign(api.identity, { privileges: [] });
    if (reason === "disabled")
      vi.mocked(config.runtimeConfig).mockReturnValue({
        ...config.runtimeConfig(),
        migrationTargetPreparation: false,
      });
    try {
      api.list.mockResolvedValue({ items: [rows[1]] });
      openDashboard();
      await screen.findByRole("table");
      expect(reads).not.toHaveBeenCalled();
      expect(table().getByText("assessment ready")).toBeInTheDocument();
    } finally {
      Reflect.deleteProperty(api.identity, "privileges");
    }
  },
);

it("retains outstanding governance in review and attention queues", async () => {
  const reads = withEvidence();
  const items = [
    { ...rows[1], status: "REJECTED" },
    { ...rows[4], status: "SUBMITTED" },
  ];
  api.list.mockResolvedValue({ items });
  api.get.mockImplementation(async (id: string) => ({
    ...items.find((m) => m.migrationId === id),
    targetConfiguration: { clusterId: "east" },
  }));
  openDashboard();
  await screen.findByRole("img", { name: /Workloads Migrated: 2/ });
  click("Awaiting review");
  expect(table().getByText("Assessment submitted")).toBeInTheDocument();
  click("Needs attention 1");
  expect(table().getByText("Assessment rejected")).toBeInTheDocument();
  expect(reads).toHaveBeenCalledTimes(4);
});

it("bounds concurrent evidence reads and includes matches beyond the visible page", async () => {
  const reads = withEvidence();
  let active = 0;
  let peak = 0;
  const items = Array.from({ length: 7 }, (_, i) => ({
    ...rows[1],
    migrationId: "MIG-extra-" + i,
    name: "Portfolio " + i,
  }));
  api.list.mockResolvedValue({ items });
  api.get.mockImplementation(async (id: string) => ({
    ...items.find((m) => m.migrationId === id),
    targetConfiguration: { clusterId: "east" },
  }));
  reads.mockImplementation(async (url) => {
    active++;
    peak = Math.max(peak, active);
    const migrationId = url.split("/")[2];
    const plan = verifiedPlan(migrationId);
    await new Promise((resolve) => setTimeout(resolve, 10));
    active--;
    return {
      data: url.endsWith("/validation-plans")
        ? { migrationId, items: migrationId === "MIG-extra-6" ? [plan] : [] }
        : plan,
    };
  });
  openDashboard();
  await screen.findByRole("img", { name: /Workloads Migrated: 1.*Total: 7/ });
  expect(peak).toBeLessThanOrEqual(2);
  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "WORKLOADS_MIGRATED" },
  });
  expect(table().getByText("Portfolio 6")).toBeInTheDocument();
  expect(reads).toHaveBeenCalledTimes(8);
});

it("keeps a new assessment separate from a verified migration on the same cluster path", async () => {
  const current = { ...rows[1], name: "Payment Migration" };
  const previous = {
    ...current,
    migrationId: "MIG-previous",
    name: "Previously migrated",
  };
  withEvidence().mockImplementation(async (url) => {
    const migrationId = url.split("/")[2];
    const p = verifiedPlan(migrationId);
    return {
      data: url.endsWith("/validation-plans")
        ? {
            migrationId,
            items: migrationId === previous.migrationId ? [p] : [],
          }
        : p,
    };
  });
  api.list.mockResolvedValue({ items: [current, previous] });
  api.get.mockImplementation(async (id: string) => ({
    ...(id === previous.migrationId ? previous : current),
    sourceConfiguration: { sourceClusterId: "SRC-1" },
    targetConfiguration: { clusterId: "east", clusterName: "target-east" },
  }));
  openDashboard();
  await screen.findByText("Runtime verified");
  const assessment = within(table().getByText(current.name).closest("tr")!);
  const prior = within(table().getByText(previous.name).closest("tr")!);
  expect(assessment.getByText("assessment ready")).toBeVisible();
  expect(assessment.getByText("View report")).toHaveAttribute(
    "href",
    "/migrations/MIG-1#assessment-report-title",
  );
  expect(assessment.queryByText("View verification")).toBeNull();
  expect(prior.getByText("View verification")).toBeVisible();
  expect(prior.getByText("Runtime verified")).toBeVisible();
  expect(api.action).not.toHaveBeenCalled();
});

it("resumes only the engineer's matching in-progress assessment on list and board, keeping the report and verification accessible", async () => {
  const items = [
    "current",
    "other",
    "foreign",
    "old",
    "cancelled",
    "done",
    "wrong-customer",
    "wrong-version",
    "wrong-target",
    "no-scope",
  ].map((name) => ({ ...rows[1], name, migrationId: "MIG-" + name }));
  const reads = withEvidence();
  api.list.mockResolvedValue({ items });
  api.get.mockImplementation(async (id: string) => ({
    ...items.find((i) => i.migrationId === id),
    ...(id === "MIG-wrong-customer" ? { customerId: "different" } : {}),
    ...(id === "MIG-wrong-version" ? { version: 2 } : {}),
    targetConfiguration: { clusterId: "east", clusterName: "same-target" },
    planningDraft:
      id === "MIG-no-scope"
        ? {}
        : {
            schemaVersion: 1,
            workflow: "SOURCE_FIRST",
            resources: [{ kind: "Deployment", name: "test" }],
          },
  }));
  reads.mockImplementation(async (url) => {
    const id = url.split("/")[2];
    const p = verifiedPlan(id);
    const draft = {
      ...p,
      migrationId: id === "MIG-foreign" ? "foreign" : id,
      status: id === "MIG-cancelled" ? "CANCELLED" : "DRAFT",
      context: {
        ...p.context,
        migrationVersion: id === "MIG-old" ? 2 : 1,
        targetClusterId: id === "MIG-wrong-target" ? "west" : "east",
      },
    };
    return {
      data: url.endsWith("/validation-plans")
        ? {
            migrationId: id,
            items: id === "MIG-other" ? [] : [id === "MIG-done" ? p : draft],
          }
        : p,
    };
  });
  openDashboard();
  const link = await screen.findByRole("link", { name: "Resume migration" });
  expect(link).toHaveAttribute(
    "href",
    "/migrations/MIG-current/plan?step=resume",
  );
  const row = within(link.closest("tr")!);
  fireEvent.click(row.getByLabelText("Actions for current"));
  expect(row.getByText("View feasibility report")).toHaveAttribute(
    "href",
    "/migrations/MIG-current#assessment-report-title",
  );
  click("Board");
  await screen.findByText("View verification");
  await waitFor(() => expect(reads).toHaveBeenCalledTimes(items.length + 1));
  expect(screen.getAllByText("Resume migration")).toHaveLength(1);
  expect(screen.getByText("Resume migration")).toHaveAttribute(
    "href",
    "/migrations/MIG-current/plan?step=resume",
  );
  expect(api.action).not.toHaveBeenCalled();
});

it.each(["read-only", "legacy"])(
  "keeps report navigation for a %s dashboard with saved plans",
  async (mode) => {
    const reads = withEvidence();
    const current = rows[1];
    const completed = {
      ...current,
      migrationId: "MIG-completed",
      name: "Prior assessment",
    };
    api.list.mockResolvedValue({ items: [current, completed] });
    api.get.mockImplementation(async (id: string) => ({
      ...(id === current.migrationId ? current : completed),
      targetConfiguration: { clusterId: "east" },
      planningDraft: {
        schemaVersion: 1,
        workflow: "SOURCE_FIRST",
        resources: [{ kind: "Deployment" }],
      },
    }));
    if (mode === "read-only")
      Object.assign(api.identity, { privileges: ["migration.view"] });
    try {
      reads.mockImplementation(async (url) => {
        const migrationId = url.split("/")[2];
        const p = verifiedPlan(migrationId);
        return {
          data: url.endsWith("/validation-plans")
            ? {
                migrationId,
                items: [
                  migrationId === completed.migrationId
                    ? p
                    : { ...p, status: "DRAFT" },
                ],
              }
            : p,
        };
      });
      openDashboard(mode !== "legacy");
      await screen.findByText("View verification");
      expect(table().queryByText("Resume migration")).toBeNull();
      expect(table().getByText("View report")).toHaveAttribute(
        "href",
        "/migrations/MIG-1#assessment-report-title",
      );
    } finally {
      Reflect.deleteProperty(api.identity, "privileges");
    }
  },
);
