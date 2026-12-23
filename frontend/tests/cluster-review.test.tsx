import { fireEvent, render, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { ClusterRequestPage } from "@/modules/cluster-management";
import { administrator, architect, engineer } from "./fixtures";

const auth = vi.hoisted(() => ({ useAuth: vi.fn() }));
vi.mock("@/shared/auth/auth-provider", () => auth);
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

function panel(
  status: string,
  connectionStatus: string,
  identity = architect,
  ownerVerified = connectionStatus === "ACTIVE",
) {
  auth.useAuth.mockReturnValue({ identity });
  const client = new QueryClient({
    defaultOptions: {
      queries: { enabled: false, retry: false, staleTime: Infinity },
    },
  });
  const id = "CLU-test";
  client.setQueryData(["cluster", id], {
    clusterId: id,
    clusterName: "sample",
    customerName: "Example",
    environmentName: "Demo",
    environmentApprovedVersion: 4,
    status,
    configuration: {
      nodeGroups: [],
      platformBaseline: {
        repository: {
          organization: "sample-org",
          connectionStatus,
          ownerVerified,
        },
      },
    },
    platform: "EKS",
    version: 1,
    updatedAt: "2026-12-23T00:00:00Z",
    allowedActions: [],
    workflow: {},
    outputs: {},
  });
  client.setQueryData(["cluster-node-group-requests", id], { items: [] });
  const { container } = render(
    <QueryClientProvider client={client}>
      <ClusterRequestPage id={id} />
    </QueryClientProvider>,
  );
  const element = container.querySelector<HTMLElement>(
    ".cluster-action-panel",
  )!;
  return { element, view: within(element) };
}

describe("Architect next action", () => {
  it.each([
    ["SUBMITTED", "AUTHORIZATION_REQUIRED", "Start review"],
    ["UNDER_REVIEW", "AUTHORIZATION_REQUIRED", "Connect sample-org"],
    ["UNDER_REVIEW", "ACTIVE", "Approve and generate plan"],
    [
      "APPROVED",
      "AUTHORIZATION_REQUIRED",
      "Connect sample-org and start planning",
    ],
  ])("shows one primary action for %s %s", (status, connection, label) => {
    const { element, view } = panel(status, connection);
    expect(element.querySelectorAll(".button-primary")).toHaveLength(1);
    expect(view.getByRole("button", { name: label })).toHaveClass(
      "button-primary",
    );
    if (status === "APPROVED")
      expect(view.getByText(/Applying the plan requires/)).toBeInTheDocument();
  });
  it("requires owner proof for an older active connection before offering approval", () => {
    const { view } = panel("UNDER_REVIEW", "ACTIVE", architect, false);
    expect(
      view.getByRole("button", { name: "Connect sample-org" }),
    ).toBeEnabled();
    expect(
      view.queryByText(/Approve and generate plan/),
    ).not.toBeInTheDocument();
  });
  it("retains a reasoned rejection before connecting", () => {
    const { view } = panel("UNDER_REVIEW", "AUTHORIZATION_REQUIRED");
    expect(
      view.queryByText(/Approve and generate plan/),
    ).not.toBeInTheDocument();
    fireEvent.click(view.getByText("Return for changes"));
    const reject = view.getByRole("button", { name: "Reject" });
    expect(reject).toBeDisabled();
    fireEvent.change(view.getByLabelText(/Reason for rejection/), {
      target: { value: "Review network selection" },
    });
    expect(reject).toBeEnabled();
  });
  it.each([engineer, administrator])(
    "withholds privileged actions from $displayName",
    (identity) => {
      const { view } = panel(
        "UNDER_REVIEW",
        "AUTHORIZATION_REQUIRED",
        identity,
      );
      expect(view.queryAllByRole("button")).toHaveLength(0);
      expect(
        view.getByText(/A platform architect must connect/),
      ).toBeInTheDocument();
    },
  );
});
