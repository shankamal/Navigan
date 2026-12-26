import { describe, it, expect } from "vitest";
import {
  executionGuidance,
  planWarning,
} from "@/modules/cluster-management/execution-guidance";
const sample = (message: string) => ({
  complete: true,
  status: "FAILED",
  executionId: "current",
  events: [{ message }],
});
describe("cluster creation notices", () => {
  it.each([
    [
      "AccessDeniedException: freetier:GetAccountPlanState",
      "check the AWS account plan",
    ],
    [
      "AWS Free Tier does not allow these EC2 instance types",
      "doesn’t support",
    ],
    ["Cannot confirm an active AWS account plan", "confirm an active"],
    ["AWSServiceRoleForAmazonEKSNodegroup does not exist", "service role"],
    ["InsufficientFreeAddresses", "subnet addresses"],
    [
      "System node group recovery blocked. Insufficient verified regional On-Demand vCPU",
      "regional quota",
    ],
    ["InsufficientInstanceCapacity", "selected zone"],
    ["NodeCreationFailure", "join the cluster"],
    ["AsgInstanceLaunchFailures", "start the worker"],
    ["InvalidKMSKey", "encryption key"],
    ["UnauthorizedOperation", "denied"],
    ["Saved plan is stale", "saved plan"],
    ["ResourceInUseException: cluster already exists", "already has"],
    ["Terraform configuration validation failed", "configuration"],
    [
      "System node group recovery blocked. Plan checks failed for unverified resource_drift",
      "verify that recovery",
    ],
    ["Generic provider error", "Node group planning failed"],
  ])("gives a fixed explanation for %s", (input, title) => {
    const hint = executionGuidance(
      sample(input + " PRIVATE_VALUE"),
      "current",
      "plan",
      true,
    );
    expect(hint.title).toContain(title);
    expect(hint.action).toBeTruthy();
    expect(JSON.stringify(hint)).not.toContain("PRIVATE_VALUE");
  });
  it("ignores unrelated, absent and incomplete logs", () => {
    const log = sample("AccessDeniedException");
    for (const data of [
      undefined,
      { ...log, executionId: "other" },
      { ...log, complete: false },
      { ...log, events: [] },
    ]) {
      expect(executionGuidance(data, "current", "apply", false).title).toBe(
        "The cluster request failed.",
      );
    }
    expect(
      executionGuidance(
        { ...log, status: "TIMED_OUT" },
        "current",
        "apply",
        false,
      ).title,
    ).toContain("timed out");
  });
  it("only calls out ignored settings with evidence from this plan", () => {
    const log = {
      ...sample("Warning: Value for undeclared variable PRIVATE_VALUE"),
      status: "SUCCEEDED",
      operation: "plan",
    };
    expect(planWarning(log, "current", 0)).toContain("ignored");
    expect(planWarning(log, "current", 0)).not.toContain("PRIVATE_VALUE");
    expect(planWarning(log, "other", 1)).not.toContain("ignored");
  });

  it("keeps warnings specific to the completed plan and never quotes provider text", () => {
    const log = {
      ...sample("│ Warning: PRIVATE_VALUE"),
      operation: "plan",
      status: "SUCCEEDED",
    };
    expect(planWarning(log, "current", 0)).toContain("plan has warnings");
    expect(planWarning(log, "current", 0)).not.toContain("PRIVATE_VALUE");
    expect(planWarning(log, "other", 0)).toBeNull();
    expect(planWarning({ ...log, complete: false }, "current", 0)).toBeNull();
    expect(
      planWarning({ ...log, operation: "apply" }, "current", 0),
    ).toBeNull();
    expect(planWarning({ ...log, events: [] }, "current", 0)).toBeNull();
    expect(planWarning(undefined, "current", 1)).toContain("plan has warnings");
  });
});
