import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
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
const openDashboard = () =>
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { staleTime: 60_000 } } })
      }
    >
      <MigrationManagementPage />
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
