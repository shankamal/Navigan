import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import {
  SourceConnectionEntry,
  DiscoveryEntry,
  NewAssessmentEntry,
} from "@/modules/migration-management/source-connection-entry";
const session = vi.hoisted(() => ({
  role: "PLATFORM_ARCHITECT",
  status: "DRAFT",
}));
vi.mock("@/shared/auth/auth-provider", () => ({
  useAuth: () => ({ identity: { roles: [session.role] } }),
}));
vi.mock("@/modules/migration-management/hooks", () => ({
  useMigration: () => ({
    data: {
      name: "Orders",
      status: session.status,
      sourceConfiguration: { discoveryMode: "MANUAL" },
    },
  }),
}));
vi.mock("@/modules/migration-management/migration-details", () => ({
  MigrationDetails: () => <p>Independent assessment</p>,
}));
vi.mock("@/modules/migration-management/source-connection-screen", () => ({
  SourceConnectionScreen: () => <p>Connect cluster</p>,
}));
vi.mock("@/modules/migration-management/source-workspace-entry", () => ({
  SourceWorkspaceEntry: () => <p>Review workload scope</p>,
}));
vi.mock("@/modules/migration-management/source-discovery-screen", () => ({
  SourceDiscoveryScreen: () => <p>Discover inventory</p>,
}));
it.each([
  ["CLOUD_ENGINEER", "DRAFT", "Connect cluster"],
  ["CLOUD_ENGINEER", "INVENTORY_READY", "Discover inventory"],
  ["PLATFORM_ARCHITECT", "SUBMITTED", "Independent assessment"],
  ["PLATFORM_ARCHITECT", "UNDER_REVIEW", "Independent assessment"],
  ["PLATFORM_ARCHITECT", "ASSESSMENT_READY", "Review workload scope"],
])("opens the correct record for %s at %s", (role, status, text) => {
  Object.assign(session, { role, status });
  render(<SourceConnectionEntry migrationId="MIG-sample" />);
  expect(screen.getByText(text)).toBeVisible();
});
it("does not offer creation or discovery to an architect via a direct URL", () => {
  Object.assign(session, { role: "PLATFORM_ARCHITECT", status: "DRAFT" });
  const { rerender } = render(<NewAssessmentEntry />);
  expect(screen.queryByText("Connect cluster")).toBeNull();
  rerender(<DiscoveryEntry migrationId="MIG-sample" />);
  expect(screen.queryByText("Discover inventory")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("No workload review");
});

it.each([
  ["CLOUD_ENGINEER", "ASSESSMENT_READY", false, "Discover inventory"],
  ["CLOUD_ENGINEER", "ASSESSMENT_READY", true, "Independent assessment"],
  ["CLOUD_ENGINEER", "SUBMITTED", true, "Independent assessment"],
  ["CLOUD_ENGINEER", "DRAFT", true, "Connect cluster"],
  ["PLATFORM_ARCHITECT", "ASSESSMENT_READY", true, "Review workload scope"],
  ["PLATFORM_ARCHITECT", "SUBMITTED", true, "Independent assessment"],
] as const)(
  "routes the explicit feasibility view for %s at %s (requested %s)",
  (role, status, feasibility, expected) => {
    Object.assign(session, { role, status });
    render(
      <SourceConnectionEntry
        migrationId="MIG-sample"
        feasibility={feasibility}
      />,
    );
    expect(screen.getByText(expected)).toBeVisible();
  },
);
