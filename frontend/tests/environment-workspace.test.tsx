import { fireEvent, render, screen } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { EnvironmentList } from "@/modules/environment-management/components/environment-list";
import { architect } from "./fixtures";
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/shared/auth/auth-provider", () => ({
  useAuth: () => ({ identity: architect }),
}));
const listQuery = vi.fn(() => ({
  data: {
    items: [
      {
        environmentId: "env-active",
        environmentName: "AWS baseline",
        customerId: "customer-one",
        customerName: "Example customer",
        cloudProvider: "AWS",
        kubernetesDistribution: "EKS",
        environmentType: "DEV",
        status: "ACTIVE",
        version: 3,
        createdAt: "2026-10-09T10:00:00Z",
      },
      {
        environmentId: "env-suspended",
        environmentName: "Suspended baseline",
        customerId: "customer-one",
        customerName: "Example customer",
        cloudProvider: "AZURE",
        kubernetesDistribution: "AKS",
        environmentType: "UAT",
        status: "SUSPENDED",
        version: 2,
        createdAt: "2026-10-09T10:00:00Z",
      },
    ],
    pagination: { page: 0, pageSize: 20, totalElements: 2, totalPages: 1 },
  },
  isPending: false,
  error: null,
  refetch: vi.fn(),
}));
vi.mock("@/modules/environment-management/hooks/queries", () => ({
  useEnvironments: (...args: unknown[]) => listQuery(...(args as [])),
  useEnvironmentSummary: () => ({
    data: {
      total: 2,
      byStatus: { ACTIVE: 1 },
      byProvider: { AWS: 1, AZURE: 1 },
    },
    refetch: vi.fn(),
  }),
  useEnvironmentCount: (status?: string) => ({
    data: status === "ACTIVE" ? 1 : status ? 0 : 2,
  }),
  useMetadata: () => ({ data: { environmentTypes: ["DEV", "UAT"] } }),
}));
describe("Environment UI preserves existing interactions", () => {
  it("keeps filters and record links when switching display modes, including suspended records", () => {
    render(<EnvironmentList />);
    fireEvent.change(screen.getByRole("combobox", { name: "Cloud provider" }), {
      target: { value: "AZURE" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Board view" }));
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: "Cloud provider" }),
    ).toHaveValue("AZURE");
    expect(
      screen.getByRole("link", { name: "Suspended baseline" }),
    ).toHaveAttribute("href", "/environments/env-suspended");
    expect(screen.getAllByText("1 on this page")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "List view" }));
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: "Cloud provider" }),
    ).toHaveValue("AZURE");
  });
  it("renders the reference portfolio sections and routes attention to existing status filters", () => {
    render(<EnvironmentList />);
    expect(
      screen.getByRole("heading", { name: "Environments by lifecycle" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Environments by cloud provider" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("complementary", {
        name: "Environment attention queue",
      }),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: /Under review.*environments/ }),
    );
    expect(screen.getByRole("combobox", { name: "Status" })).toHaveValue(
      "UNDER_REVIEW",
    );
    expect(
      screen.getByRole("link", { name: "Open AWS baseline" }),
    ).toHaveAttribute("href", "/environments/env-active");
  });
  it("retains the restricted review queue and status filters", () => {
    render(<EnvironmentList mode="reviews" />);
    expect(
      screen.queryByRole("link", { name: "New Environment" }),
    ).not.toBeInTheDocument();
    const status = screen.getByRole("combobox", { name: "Status" });
    expect(status).toHaveValue("SUBMITTED");
    expect(status.querySelector('option[value="ACTIVE"]')).toBeNull();
    fireEvent.change(status, { target: { value: "UNDER_REVIEW" } });
    expect(status).toHaveValue("UNDER_REVIEW");
  });
  it("uses the shared cloud and active-coverage donut charts", () => {
    render(<EnvironmentList />);
    expect(
      screen.getByRole("img", { name: "Environments by cloud provider" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("list", { name: "Environment cloud provider counts" }),
    ).toHaveTextContent("AWS / EKS1 (50%)");
    expect(
      screen.getByRole("img", { name: "Active environment coverage: 1 of 2" }),
    ).toBeInTheDocument();
  });
});
