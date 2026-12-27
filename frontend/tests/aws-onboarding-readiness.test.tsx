import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AccountReadinessReport } from "@/modules/environment-management/components/aws-discovery-panel";
import {
  onboardingReadinessSchema,
  type OnboardingReadiness,
} from "@/modules/environment-management/model/types";

const report: OnboardingReadiness = {
  schemaVersion: "1.0",
  customerId: "CUS-test",
  accountId: "123456789012",
  roleArn: "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
  fetchedAt: "2026-12-27T09:00:00Z",
  status: "BLOCKED",
  checks: [
    {
      code: "ID",
      scope: "ACCOUNT",
      status: "VERIFIED",
      group: "Identity",
      message: "Account confirmed",
      action: "Retain binding",
    },
    {
      code: "QUOTA",
      scope: "REGION",
      region: "ap-south-1",
      status: "BLOCKED",
      group: "Capacity",
      message: "Fargate quota is insufficient",
      action: "Request sufficient quota",
    },
    {
      code: "ENDPOINT",
      scope: "VPC",
      region: "ap-south-1",
      vpcId: "vpc-a",
      status: "UNKNOWN",
      group: "Secrets",
      message: "Endpoint access unknown",
      action: "Verify task and endpoint policy",
    },
    {
      code: "ENDPOINT",
      scope: "VPC",
      region: "ap-south-1",
      vpcId: "vpc-b",
      status: "OBSERVED",
      group: "Secrets",
      message: "Other endpoint observed",
      action: "Review before setup",
    },
  ],
};

describe("AWS consolidated account readiness", () => {
  it("renders blockers and unknown evidence together and only the selected VPC", () => {
    const { rerender } = render(
      <AccountReadinessReport report={report} selectedVpc="vpc-a" />,
    );
    expect(
      screen.getByRole("heading", { name: "Consolidated account readiness" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Blockers found")).toBeInTheDocument();
    const table = screen.getByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(within(rows[1]).getByText("Blocked")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Needs verification")).toBeInTheDocument();
    expect(
      screen.getByText("Verify task and endpoint policy"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Other endpoint observed"),
    ).not.toBeInTheDocument();
    rerender(<AccountReadinessReport report={report} selectedVpc="vpc-b" />);
    expect(
      screen.queryByText("Endpoint access unknown"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("Other endpoint observed")).toBeInTheDocument();
  });
  it("rejects unsupported readiness status and preserves unknown evidence", () => {
    expect(onboardingReadinessSchema.parse(report)).toEqual(report);
    expect(
      onboardingReadinessSchema.safeParse({ ...report, status: "READY" })
        .success,
    ).toBe(false);
  });
});
