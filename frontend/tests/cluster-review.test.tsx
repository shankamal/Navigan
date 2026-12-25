import { fireEvent, render, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { clusters } from "@/modules/cluster-management/service";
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
  options: Record<string, unknown> = {},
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
    ...options,
  });
  client.setQueryData(["cluster-node-group-baseline", "ENV-test", 4], {
    configuration: {
      extensions: {
        provisioningContract: {
          instanceTypes: ["t3.medium", { instanceType: "c7i-flex.large" }],
        },
      },
    },
  });
  client.setQueryData(["cluster-node-group-current-environment", "ENV-test"], {
    configuration: {
      extensions: {
        provisioningContract: { instanceTypes: ["different.large"] },
      },
    },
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
  return { element, view: within(element), page: within(container) };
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

const failedSystem = {
  environmentId: "ENV-test",
  terraformModuleVersion: "1.1.0",
  providerExecutionId: "project:failed",
  planSha256: "e".repeat(64),
  configuration: {
    blueprintName: "environment-default",
    endpointAccess: "PRIVATE",
    nodeGroups: [
      {
        name: "keystone-dmo-eks-system-ng",
        purpose: "SYSTEM",
        instanceTypes: ["t3.medium"],
        capacityType: "ON_DEMAND",
        managementMode: "MANAGED",
      },
    ],
  },
  workflow: {
    approved: { by: "architect" },
    lastExecution: {
      buildId: "project:failed",
      status: "FAILED",
      mode: "apply",
    },
  },
};
it("requires an explicit pinned type and reason, and only requests a plan", () => {
  const action = vi
    .spyOn(clusters, "action")
    .mockImplementation(() => new Promise(() => {}));
  const { view } = panel("FAILED", "ACTIVE", architect, true, failedSystem);
  const select = view.getByRole("combobox", {
    name: "Recover failed system group",
  });
  expect(view.queryByRole("option", { name: "different.large" })).toBeNull();
  expect(select).toHaveValue("");
  fireEvent.change(select, { target: { value: "c7i-flex.large" } });
  const button = view.getByRole("button", { name: "Generate recovery plan" });
  expect(button).toBeDisabled();
  fireEvent.change(view.getByRole("textbox"), {
    target: { value: "Free Tier launch failure" },
  });
  fireEvent.click(button);
  expect(action).toHaveBeenCalledWith(
    "CLU-test",
    "plan",
    1,
    "Free Tier launch failure",
    { recoveryInstanceType: "c7i-flex.large" },
  );
  action.mockRestore();
});
it("allows recovery after the default ordinary plan fails and preserves the new version", () => {
  const action = vi
    .spyOn(clusters, "action")
    .mockImplementation(() => new Promise(() => {}));
  try {
    const initial = panel("FAILED", "ACTIVE", architect, true, failedSystem);
    expect(initial.view.getByRole("combobox")).toHaveValue("");
    fireEvent.click(
      initial.view.getByRole("button", { name: "Generate certified plan" }),
    );
    expect(action).toHaveBeenCalledWith("CLU-test", "plan", 1, "", undefined);
    const retry = {
      ...failedSystem,
      version: 3,
      planSha256: null,
      providerExecutionId: "project:retry",
      workflow: {
        approved: failedSystem.workflow.approved,
        lastExecution: {
          mode: "plan",
          status: "FAILED",
          buildId: "project:retry",
        },
      },
    };
    expect(
      panel("FAILED", "ACTIVE", architect, true, retry).view.queryByRole(
        "combobox",
      ),
    ).toBeNull();
    const { view } = panel("FAILED", "ACTIVE", architect, true, {
      ...retry,
      workflow: { ...retry.workflow, hasFailedInitialApply: true },
    });
    fireEvent.change(view.getByRole("combobox"), {
      target: { value: "c7i-flex.large" },
    });
    fireEvent.change(view.getByRole("textbox"), {
      target: { value: "Recover original failed launch" },
    });
    fireEvent.click(
      view.getByRole("button", { name: "Generate recovery plan" }),
    );
    expect(action).toHaveBeenLastCalledWith(
      "CLU-test",
      "plan",
      3,
      "Recover original failed launch",
      { recoveryInstanceType: "c7i-flex.large" },
    );
  } finally {
    action.mockRestore();
  }
});
it("keeps recovery out of ordinary review and unauthorized views", () => {
  expect(
    panel("FAILED", "ACTIVE", engineer, true, failedSystem).view.queryByRole(
      "combobox",
    ),
  ).toBeNull();
  expect(
    panel("FAILED", "ACTIVE", architect, true, {
      ...failedSystem,
      outputs: { cluster_name: "live" },
    }).view.queryByRole("combobox"),
  ).toBeNull();
});
it("discloses replacement and sends the current hash only after review", () => {
  const sha = "1".repeat(64);
  const intent = {
    group: "keystone-dmo-eks-system-ng",
    fromType: "t3.medium",
    toType: "c7i-flex.large",
  };
  const certification = {
    status: "PASSED",
    policyVersion: "navigan.eks.v2",
    artifactVerified: true,
    terraformValidated: true,
    securityChecksPassed: true,
    scope: "managed",
    systemGroup: intent.group,
    clusterId: "CLU-test",
    buildId: "project:plan",
    executionId: "plan",
    planSha256: sha,
    runnerDigest: "sha256:" + sha,
    recoveryType: intent.toType,
    failedType: intent.fromType,
    facts: { recoveryEvidence: sha, recoveryIntent: sha },
    checks: {
      completePlan: true,
      securityPolicy: true,
      systemGroup: true,
      platformServices: true,
      systemPurpose: true,
      systemOnly: true,
      onDemand: true,
      minimum: true,
      desired: true,
      failedSystemGroupOnly: true,
    },
  };
  const action = vi
    .spyOn(clusters, "action")
    .mockImplementation(() => new Promise(() => {}));
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  const { page, view } = panel("PLAN_READY", "ACTIVE", architect, true, {
    ...failedSystem,
    planSha256: sha,
    providerExecutionId: "project:plan",
    workflow: {
      ...failedSystem.workflow,
      nodeGroupRecovery: intent,
      certification,
    },
  });
  expect(page.getByText("1 replacement · 8 unchanged")).toBeInTheDocument();
  const apply = view.getByRole("button", { name: "Apply certified plan" });
  expect(apply).toBeDisabled();
  fireEvent.click(
    page.getByRole("checkbox", { name: /I reviewed this exact plan hash/ }),
  );
  fireEvent.click(apply);
  expect(action).toHaveBeenCalledWith("CLU-test", "apply", 1, "", {
    recoveryPlanSha256: sha,
  });
  action.mockRestore();
  confirm.mockRestore();
});
