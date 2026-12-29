import { fireEvent, render, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { clusters } from "@/modules/cluster-management/service";
import { ClusterRequestPage } from "@/modules/cluster-management";
import { ApiError } from "@/shared/api/client";
import type { Cluster } from "@/modules/cluster-management/model";
import { administrator, architect, engineer } from "./fixtures";

const auth = vi.hoisted(() => ({ useAuth: vi.fn() }));
vi.mock("@/shared/auth/auth-provider", () => auth);
const navigation = vi.hoisted(() => ({
  replace: vi.fn(),
  params: new URLSearchParams(),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: navigation.replace }),
  useSearchParams: () => navigation.params,
}));

function panel(
  status: string,
  connectionStatus: string,
  identity = architect,
  ownerVerified = connectionStatus === "ACTIVE",
  options: Record<string, unknown> = {},
  seed?: (client: QueryClient, id: string) => void,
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
          name: "sample-system",
          connectionStatus,
          ownerVerified,
          ...(status === "UNDER_REVIEW" && ownerVerified
            ? { status: "ACTIVE", accessVerifiedAt: "2026-12-23T00:00:00Z" }
            : {}),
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
  seed?.(client, id);
  const { container } = render(
    <QueryClientProvider client={client}>
      <ClusterRequestPage id={id} />
    </QueryClientProvider>,
  );
  const element = container.querySelector<HTMLElement>(
    ".cluster-action-panel",
  )!;
  return { element, view: within(element), page: within(container), client };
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

describe("Failed stop cleanup", () => {
  const failedStop = {
    version: 7,
    workflow: {
      lastExecution: { mode: "stop", status: "FAILED" },
    },
  };

  it("offers the existing delete action with reason and explicit confirmation", async () => {
    const action = vi
      .spyOn(clusters, "action")
      .mockImplementation(() => new Promise(() => {}));
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    try {
      const { view } = panel("FAILED", "ACTIVE", architect, true, failedStop);
      expect(
        view.getByRole("button", { name: "Generate certified plan" }),
      ).toBeEnabled();
      const remove = view.getByRole("button", { name: "Delete cluster" });
      expect(remove).toBeDisabled();
      fireEvent.change(view.getByLabelText(/Action comments/), {
        target: { value: "  " },
      });
      expect(remove).toBeDisabled();
      fireEvent.change(view.getByLabelText(/Action comments/), {
        target: { value: "Keystone cleanup" },
      });
      expect(remove).toBeEnabled();
      fireEvent.click(remove);
      expect(confirm).toHaveBeenCalledWith(
        "Permanently destroy this cluster through its recorded Terraform state? This cannot be undone.",
      );
      expect(action).not.toHaveBeenCalled();
      confirm.mockReturnValue(true);
      fireEvent.click(remove);
      await waitFor(() =>
        expect(action).toHaveBeenCalledExactlyOnceWith(
          "CLU-test",
          "delete",
          7,
          "Keystone cleanup",
          undefined,
        ),
      );
    } finally {
      action.mockRestore();
      confirm.mockRestore();
    }
  });

  it.each([
    engineer,
    administrator,
    { ...architect, privileges: ["cluster.view", "cluster.review"] },
  ])(
    "does not expose deletion without architect role and decommission access ($displayName)",
    (identity) => {
      const { view } = panel("FAILED", "ACTIVE", identity, true, failedStop);
      expect(view.queryByRole("button", { name: "Delete cluster" })).toBeNull();
    },
  );

  it("exposes deletion alone to an architect with decommission but not review access", () => {
    const identity = {
      ...architect,
      privileges: ["cluster.view", "cluster.decommission"],
    };
    const { view } = panel("FAILED", "ACTIVE", identity, true, failedStop);
    expect(view.getByRole("button", { name: "Delete cluster" })).toBeDisabled();
    expect(
      view.queryByRole("button", { name: "Generate certified plan" }),
    ).toBeNull();
  });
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
      bootstrapAccess: {
        automatic: "VERIFIED",
        buildId: "project:plan",
        planSha256: sha,
        environmentVersion: 4,
      },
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

describe("creation feedback", () => {
  const failedLog = (operation: string, message: string) => ({
    status: "FAILED",
    complete: true,
    executionId: "project:failed",
    operation,
    events: [{ timestamp: 1, message }],
  });
  it.each([
    [
      "apply",
      "AsgInstanceLaunchFailures: This instance type is not eligible for the Free Tier.",
      /Free Tier plan doesn’t support/,
      /Choose an eligible/,
    ],
    [
      "plan",
      "System node group recovery blocked. Resolve drift or incomplete planning first.",
      /verify that recovery/,
      /Keep the existing resources/,
    ],
  ] as const)(
    "explains a failed cluster %s above the log",
    (mode, reason, title, action) => {
      const { page } = panel(
        "FAILED",
        "ACTIVE",
        architect,
        true,
        {
          ...failedSystem,
          workflow: {
            ...failedSystem.workflow,
            lastExecution: { ...failedSystem.workflow.lastExecution, mode },
          },
        },
        (client, id) => {
          client.setQueryData(
            ["cluster-execution-logs", id, "project:failed"],
            failedLog(mode, reason + " diagnostic-only"),
          );
        },
      );
      const alert = page.getByText(title).closest('[role="alert"]');
      expect(alert).toHaveTextContent(action);
      expect(alert).not.toHaveTextContent("diagnostic-only");
      const details = page.getByText(/diagnostic-only/).closest("details");
      expect(details).toBeInTheDocument();
      expect(details).not.toHaveAttribute("open");
      if (mode === "plan")
        expect(
          page.queryByText(/Current certification evidence is missing/),
        ).toBeNull();
      expect(page.queryByText(/Apply certified plan/)).toBeNull();
    },
  );
  it("explains failed capacity planning without marking the plan certified", () => {
    const { page } = panel(
      "ACTIVE",
      "ACTIVE",
      architect,
      true,
      { environmentId: "ENV-test" },
      (client, id) => {
        client.setQueryData(["cluster-node-group-requests", id], {
          items: [
            {
              clusterId: id,
              requestId: "r",
              providerExecutionId: "project:failed",
              status: "FAILED",
              workflow: { lastExecution: { mode: "plan" } },
              nodeGroup: {
                name: "apps",
                instanceTypes: ["t3.medium"],
                minSize: 1,
                maxSize: 2,
                desiredSize: 1,
                capacityType: "ON_DEMAND",
                diskSizeGiB: 50,
              },
            },
          ],
        });
        client.setQueryData(
          ["cluster-node-group-execution-logs", id, "r", "project:failed"],
          failedLog(
            "plan",
            "Cannot verify the AWS account plan. Check freetier:GetAccountPlanState.",
          ),
        );
      },
    );
    expect(
      page
        .getByText(/couldn’t check the AWS account plan/)
        .closest('[role="alert"]'),
    ).toHaveTextContent(/provisioning role/);
    const steps = within(page.getByLabelText("Node-group progress"));
    expect(steps.getByText("Plan certified").parentElement).not.toHaveClass(
      "complete",
    );
  });
});

it("shows a neutral explanation even if no build was started", () => {
  const { page } = panel("FAILED", "ACTIVE", architect, true, {
    workflow: { lastExecution: { mode: "plan", status: "FAILED" } },
  });
  expect(
    page.getByText("Cluster planning failed.").closest('[role="alert"]'),
  ).toHaveTextContent(/No plan is ready/);
  expect(page.queryByText(/Apply certified plan/)).toBeNull();
});
it.each([0, 1])(
  "explains an ignored setting with %i validation warnings",
  (warningCount) => {
    const { page } = panel(
      "PLAN_READY",
      "ACTIVE",
      architect,
      true,
      {
        providerExecutionId: "project:warn",
        workflow: {
          validation: { valid: true, warningCount },
          lastExecution: { mode: "plan", status: "SUCCEEDED" },
        },
      },
      (client, id) =>
        client.setQueryData(["cluster-execution-logs", id, "project:warn"], {
          operation: "plan",
          complete: true,
          executionId: "project:warn",
          status: "SUCCEEDED",
          events: [
            { timestamp: 1, message: "Warning: Value for undeclared variable" },
          ],
        }),
    );
    expect(
      page.getByText(/Terraform ignored/).closest('[role="status"]'),
    ).toBeInTheDocument();
    expect(page.queryByText("Execution failed")).toBeNull();
  },
);

it("shows a node group plan warning even when validation found none", () => {
  const { page } = panel(
    "ACTIVE",
    "ACTIVE",
    architect,
    true,
    { environmentId: "ENV-test" },
    (client, id) => {
      const executionId = "project:capacity-warning";
      client.setQueryData(["cluster-node-group-requests", id], {
        items: [
          {
            clusterId: id,
            requestId: "capacity",
            providerExecutionId: executionId,
            status: "PLAN_READY",
            workflow: {
              lastExecution: { mode: "plan", status: "SUCCEEDED" },
              validation: { valid: true, warningCount: 0 },
            },
            nodeGroup: {
              name: "apps",
              instanceTypes: ["t3.medium"],
              minSize: 1,
              maxSize: 2,
              desiredSize: 1,
              capacityType: "ON_DEMAND",
              diskSizeGiB: 50,
            },
          },
        ],
      });
      client.setQueryData(
        ["cluster-node-group-execution-logs", id, "capacity", executionId],
        {
          operation: "plan",
          executionId,
          complete: true,
          status: "SUCCEEDED",
          events: [
            {
              timestamp: 1,
              message: "Warning: Value for undeclared variable PRIVATE_VALUE",
            },
          ],
        },
      );
    },
  );
  const summary = page
    .getByText(/Terraform ignored/)
    .closest('[role="status"]');
  expect(summary).toBeInTheDocument();
  expect(summary).not.toHaveTextContent("PRIVATE_VALUE");
  expect(page.queryByText("Execution failed")).toBeNull();
});

describe("Platform bootstrap feedback", () => {
  it("explains a confirmed role denial before CodeBuild starts", () => {
    const { page, view } = panel(
      "BOOTSTRAP_FAILED",
      "ACTIVE",
      architect,
      true,
      {
        workflow: {
          platformBootstrap: { failureCode: "CONNECTOR_ROLE_ACCESS_DENIED" },
        },
      },
    );
    expect(page.getByText(/AWS denied access/)).toBeTruthy();
    expect(page.getByText(/The installer did not start/)).toBeTruthy();
    expect(view.getByText(/verify cross-account access/)).toBeTruthy();
    expect(
      page.getByText("Installation failed").classList.contains("failed"),
    ).toBe(true);
    expect(page.queryByText(/installer execution ID above/)).toBeNull();
    expect(
      page.getByLabelText("Platform bootstrap summary").textContent,
    ).not.toContain("Pending");
    expect(page.getByText("Restart platform bootstrap")).toBeTruthy();
  });

  it("does not invent a cause or send users to a missing ID for legacy errors", () => {
    const { page, view } = panel(
      "BOOTSTRAP_FAILED",
      "ACTIVE",
      architect,
      true,
      {
        workflow: { platformBootstrap: { failureCode: "ClientError" } },
      },
    );
    expect(page.getByText(/No installer execution was recorded/)).toBeTruthy();
    expect(view.getByText(/check the bootstrap logs/)).toBeTruthy();
    expect(
      page.queryByText(
        /ClientError|AWS denied access|installer execution ID above/,
      ),
    ).toBeNull();
  });

  it("retains the execution reference after an installer failure", () => {
    const { page, view } = panel(
      "BOOTSTRAP_FAILED",
      "ACTIVE",
      architect,
      true,
      {
        workflow: {
          platformBootstrap: {
            failureCode: "INSTALLER_BUILD_FAILED",
            executionId: "installer:123",
          },
        },
      },
    );
    expect(page.getByText("installer:123")).toBeTruthy();
    expect(page.getByText(/review CodeBuild events/)).toBeTruthy();
    expect(view.getByText(/review the installer execution/)).toBeTruthy();
  });

  it("retains an unverified launch without offering another restart", () => {
    const { page } = panel("BOOTSTRAPPING", "ACTIVE", architect, true, {
      workflow: {
        platformBootstrap: {
          status: "START_UNVERIFIED",
          connectorId: "KCC-current",
          executionId: null,
        },
      },
    });
    expect(page.getByText("Installer launch not yet verified")).toBeTruthy();
    expect(page.getByText(/Do not restart this attempt/)).toBeTruthy();
    expect(page.queryByText("Restart platform bootstrap")).toBeNull();
  });

  it("explains a failed secret access stage and uses ECS log guidance", () => {
    const { page, view } = panel(
      "BOOTSTRAP_FAILED",
      "ACTIVE",
      architect,
      true,
      {
        workflow: {
          platformBootstrap: {
            failureCode: "BOOTSTRAP_SECRET_ACCESS_FAILED",
            executionId:
              "arn:aws:ecs:ap-south-1:123456789012:task/NaviganBootstrap/test",
          },
        },
      },
    );
    expect(page.getByText(/review ECS task logs/)).toBeTruthy();
    expect(
      view.getByText(/Secrets Manager endpoint connectivity/),
    ).toBeTruthy();
  });

  it("does not offer another restart during installation", () => {
    const { page } = panel("BOOTSTRAPPING", "ACTIVE");
    expect(page.queryByText("Restart platform bootstrap")).toBeNull();
    expect(page.getByText(/Live · awaiting connector/)).toBeTruthy();
  });
});

it("rechecks manual access without launching an installation or presenting old evidence as live", async () => {
  const check = vi.spyOn(clusters, "bootstrapAccess").mockResolvedValue({
    clusterId: "CLU-test",
    version: 1,
    automaticAtPlan: "VERIFIED",
    manual: "DENIED",
    status: "UNVERIFIED",
    checkedAt: "2026-12-26T05:10:00Z",
  });
  const start = vi.spyOn(clusters, "installConnector");
  const { page } = panel("BOOTSTRAP_FAILED", "ACTIVE");
  expect(check).not.toHaveBeenCalled();
  fireEvent.click(page.getByText("Recheck access"));
  expect(await page.findByText(/Manual restart · Denied/)).toHaveTextContent(
    "Status polling · Unverified",
  );
  expect(page.getByText(/Automatic at plan time · Verified/)).toBeTruthy();
  expect(start).not.toHaveBeenCalled();
  check.mockRestore();
  start.mockRestore();
});

it("returns a saved corrected draft to Overview, with the new version and submit action", async () => {
  navigation.params = new URLSearchParams("tab=operations");
  navigation.replace.mockImplementation((url: string) => {
    navigation.params = new URLSearchParams(url);
  });
  const correction = vi.spyOn(clusters, "correctInitialRequest");
  try {
    const { page, client } = panel(
      "FAILED",
      "ACTIVE",
      engineer,
      true,
      {
        ...failedSystem,
        workflow: {
          ...failedSystem.workflow,
          lastExecution: {
            ...failedSystem.workflow.lastExecution,
            mode: "plan",
          },
        },
      },
      (cache, id) => {
        const before = cache.getQueryData<Cluster>(["cluster", id])!;
        correction.mockResolvedValue({
          ...before,
          version: 2,
          status: "DRAFT",
          planSha256: null,
          providerExecutionId: null,
          workflow: {
            initialCorrection: {
              fromInstanceType: "t3.medium",
              toInstanceType: "c7i-flex.large",
            },
          },
        } as Cluster);
        cache.setQueryData(
          ["cluster-initial-correction-options", "ENV-test", 1],
          {
            environmentApprovedVersion: 4,
            capacityEligibility: {
              status: "OBSERVED",
              eligibleInstanceTypes: ["c7i-flex.large"],
            },
          },
        );
      },
    );
    fireEvent.change(page.getByLabelText("Replacement instance type"), {
      target: { value: "c7i-flex.large" },
    });
    fireEvent.change(page.getByLabelText("Correction reason"), {
      target: { value: "Eligible capacity" },
    });
    fireEvent.click(page.getByRole("button", { name: "Save corrected draft" }));
    await waitFor(() =>
      expect(navigation.replace).toHaveBeenCalledWith("?tab=overview", {
        scroll: false,
      }),
    );
    expect(await page.findByText(/Corrected draft saved/)).toBeInTheDocument();
    expect(page.getByRole("button", { name: "Overview" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(page.getByRole("button", { name: "Submit" })).toBeEnabled();
    expect(client.getQueryData<Cluster>(["cluster", "CLU-test"])?.version).toBe(
      2,
    );
    expect(
      page.queryByRole("button", { name: "Save corrected draft" }),
    ).toBeNull();
  } finally {
    correction.mockRestore();
    navigation.params = new URLSearchParams();
    navigation.replace.mockReset();
  }
});

it("shows stored owner authorization as advisory before submission", () => {
  const { view } = panel("DRAFT", "ACTIVE", engineer);
  expect(view.getByText("GitHub repository readiness")).toBeInTheDocument();
  expect(
    view.getByText(
      /Navigan prepares and verifies the repository during review/,
    ),
  ).toBeInTheDocument();
  expect(view.getByRole("button", { name: "Submit" })).toBeEnabled();
  expect(view.queryByRole("button", { name: /Connect sample-org/ })).toBeNull();
});

it("shows a safe approval failure stage, preserves review, and offers governed reconnect", async () => {
  const action = vi.spyOn(clusters, "action").mockRejectedValueOnce(
    new ApiError(
      "Restore access to the original private repository.",
      409,
      "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED",
      "safe-reference",
      {
        githubStage: "REGISTERED_REPOSITORY_TOKEN",
        githubStatus: 404,
        githubSettingsUrl:
          "https://github.com/organizations/sample-org/settings/installations/12",
      },
    ),
  );
  try {
    const { view, page, client } = panel("UNDER_REVIEW", "ACTIVE");
    fireEvent.click(
      view.getByRole("button", { name: "Approve and generate plan" }),
    );
    expect(
      await page.findByText(
        "Restore access to the original private repository.",
      ),
    ).toBeInTheDocument();
    expect(
      page.getByText(/registered repository token · HTTP 404/),
    ).toBeInTheDocument();
    expect(
      view.getByRole("button", { name: "Reconnect sample-org" }),
    ).toBeEnabled();
    expect(client.getQueryData<Cluster>(["cluster", "CLU-test"])?.status).toBe(
      "UNDER_REVIEW",
    );
    expect(
      view.getByRole("button", { name: "Recheck GitHub repository access" }),
    ).toBeEnabled();
    expect(
      view.getByRole("link", {
        name: "Open GitHub App repository access settings",
      }),
    ).toHaveAttribute(
      "href",
      "https://github.com/organizations/sample-org/settings/installations/12",
    );
    expect(
      view.queryByRole("button", { name: "Approve and generate plan" }),
    ).toBeNull();
    expect(
      view.queryByRole("button", { name: "Apply certified plan" }),
    ).toBeNull();
    expect(action).toHaveBeenCalledOnce();
  } finally {
    action.mockRestore();
  }
});

it.each(["ACTIVE", "AUTHORIZATION_REQUIRED"])(
  "automatically reuses a live organization connection when review starts (%s recorded)",
  async (recorded) => {
    const { view, client } = panel("SUBMITTED", recorded);
    const initial = client.getQueryData<Cluster>(["cluster", "CLU-test"])!;
    const reviewed = { ...initial, status: "UNDER_REVIEW", version: 2 };
    const prepared = {
      ...reviewed,
      version: 3,
      configuration: {
        ...reviewed.configuration,
        platformBaseline: {
          repository: {
            organization: "sample-org",
            name: "sample-system",
            ownerVerified: true,
            connectionStatus: "ACTIVE",
            status: "ACTIVE",
            accessVerifiedAt: "2026-12-29T00:00:00Z",
          },
        },
      },
    };
    const review = vi.spyOn(clusters, "action").mockResolvedValueOnce(reviewed);
    const prepare = vi
      .spyOn(clusters, "prepareGitHubRepository")
      .mockResolvedValueOnce(prepared);
    const get = vi.spyOn(clusters, "get").mockResolvedValue(prepared);
    try {
      fireEvent.click(view.getByRole("button", { name: "Start review" }));
      await waitFor(() => expect(prepare).toHaveBeenCalledWith("CLU-test", 2));
      await waitFor(() =>
        expect(
          view.getByRole("button", { name: "Approve and generate plan" }),
        ).toBeEnabled(),
      );
      expect(review).toHaveBeenCalledOnce();
      expect(view.getByText(/Repository access verified/)).toBeInTheDocument();
      expect(
        client.getQueryData<Cluster>(["cluster", "CLU-test"])?.status,
      ).toBe("UNDER_REVIEW");
    } finally {
      review.mockRestore();
      prepare.mockRestore();
      get.mockRestore();
    }
  },
);

it("offers repository preparation before approval for a resumed review without verified access", async () => {
  const { view, client } = panel("UNDER_REVIEW", "ACTIVE", architect, true, {
    configuration: {
      platformBaseline: {
        repository: {
          organization: "sample-org",
          name: "sample-system",
          connectionStatus: "ACTIVE",
          ownerVerified: true,
        },
      },
    },
  });
  const initial = client.getQueryData<Cluster>(["cluster", "CLU-test"])!;
  const next = {
    ...initial,
    version: 2,
    configuration: {
      platformBaseline: {
        repository: {
          organization: "sample-org",
          name: "sample-system",
          connectionStatus: "ACTIVE",
          ownerVerified: true,
          status: "ACTIVE",
          accessVerifiedAt: "2026-12-29T00:00:00Z",
        },
      },
    },
  };
  const prepare = vi
    .spyOn(clusters, "prepareGitHubRepository")
    .mockResolvedValueOnce(next);
  const get = vi.spyOn(clusters, "get").mockResolvedValue(next);
  try {
    expect(
      view.queryByRole("button", { name: "Approve and generate plan" }),
    ).toBeNull();
    fireEvent.click(
      view.getByRole("button", {
        name: "Prepare and verify GitHub repository",
      }),
    );
    await waitFor(() =>
      expect(
        view.getByRole("button", { name: "Approve and generate plan" }),
      ).toBeEnabled(),
    );
    expect(prepare).toHaveBeenCalledWith("CLU-test", 1);
  } finally {
    prepare.mockRestore();
    get.mockRestore();
  }
});

it("guides first-time organization authorization without falsely approving or reporting an error", async () => {
  const { view, client } = panel("SUBMITTED", "AUTHORIZATION_REQUIRED");
  const initial = client.getQueryData<Cluster>(["cluster", "CLU-test"])!;
  const reviewed = { ...initial, status: "UNDER_REVIEW", version: 2 };
  const review = vi.spyOn(clusters, "action").mockResolvedValueOnce(reviewed);
  const prepare = vi
    .spyOn(clusters, "prepareGitHubRepository")
    .mockRejectedValueOnce(
      new ApiError(
        "Connect the organization",
        409,
        "GITHUB_AUTHORIZATION_REQUIRED",
      ),
    );
  const get = vi.spyOn(clusters, "get").mockResolvedValue(reviewed);
  try {
    fireEvent.click(view.getByRole("button", { name: "Start review" }));
    await waitFor(() =>
      expect(
        view.getByRole("button", { name: "Connect sample-org" }),
      ).toBeEnabled(),
    );
    expect(prepare).toHaveBeenCalledWith("CLU-test", 2);
    expect(
      view.queryByRole("button", { name: "Approve and generate plan" }),
    ).toBeNull();
    expect(view.queryByText("Connect the organization")).toBeNull();
  } finally {
    review.mockRestore();
    prepare.mockRestore();
    get.mockRestore();
  }
});
