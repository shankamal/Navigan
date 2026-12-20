import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { apiClient } from "@/shared/api/client";
import * as runtime from "@/shared/config/runtime-config";
import { SourceMigrationWorkspace } from "@/modules/migration-management/source-migration-workspace";
vi.mock("@/modules/migration-management/deployment-evidence-service", () => ({
  deploymentDiscovery: {
    evidence: vi.fn().mockResolvedValue({
      inventoryDigest: "a".repeat(64),
      workloads: [],
      repositories: [],
      images: [],
      limitations: [],
    }),
    settings: vi.fn().mockResolvedValue({
      version: 2,
      configuration: { repositories: [], registries: [] },
      githubOrganizations: [],
    }),
  },
}));
const api = vi.hoisted(() => ({
  update: vi.fn(),
  source: vi.fn(),
  targets: vi.fn(),
  analyzeTarget: vi.fn(),
  compatibility: vi.fn(),
  canEdit: true,
  canApprove: false,
}));
vi.mock("@/shared/auth/auth-provider", () => ({
  useAuth: () => ({ identity: {} }),
}));
vi.mock("@/shared/auth/permissions", () => ({
  hasPermission: (_identity: unknown, privilege: string) =>
    privilege === "migration.approve" ? api.canApprove : api.canEdit,
}));
vi.mock("@/modules/cluster-management/service", () => ({
  clusters: { list: api.targets },
}));
vi.mock("@/modules/migration-management/service", () => ({
  sourceClusters: { get: api.source },
  migrations: {
    update: api.update,
    analyzeTarget: api.analyzeTarget,
    targetCompatibility: api.compatibility,
  },
}));
const workload = (name: string) => ({
  apiVersion: "apps/v1",
  kind: "Deployment",
  name,
  namespace: "payments",
  dependencyReferences: [{ kind: "ConfigMap", name: `${name}-config` }],
});
const migration = {
  migrationId: "MIG-fixture",
  customerId: "CUS-fixture",
  customerName: "Example Customer",
  name: "Example_Migration_Assessment",
  version: 6,
  status: "ASSESSMENT_READY",
  sourceConfiguration: { sourceClusterId: "SRC-fixture" },
  targetConfiguration: {},
  migrationScope: { namespaces: ["payments"] },
  planningDraft: {},
};
const assessment = {
  assessmentVersion: 1,
  migrationVersion: 4,
  inventoryDigest: "a".repeat(64),
  findings: [],
  inventorySummary: {},
};
const inventory = {
  inventoryVersion: 1,
  inventoryDigest: "a".repeat(64),
  sourceKubernetesVersion: "v1.37.1",
  resources: [
    workload("payment-api"),
    workload("payment-worker"),
    {
      apiVersion: "v1",
      kind: "ConfigMap",
      namespace: "payments",
      name: "payment-api-config",
    },
    {
      apiVersion: "v1",
      kind: "ConfigMap",
      namespace: "payments",
      name: "payment-worker-config",
    },
  ],
};
function open(sourceInventory = inventory, savedMigration = migration) {
  return render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <SourceMigrationWorkspace
        migration={savedMigration as never}
        assessment={assessment as never}
        inventory={sourceInventory as never}
      />
    </QueryClientProvider>,
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  api.canEdit = true;
  api.canApprove = false;
  api.source.mockResolvedValue({
    name: "example-source",
    distribution: "kubeadm",
  });
  api.targets.mockResolvedValue({ items: [], pagination: { totalPages: 1 } });
  api.update.mockImplementation(async (_id, body) => ({
    ...migration,
    version: 7,
    planningDraft:
      body.planningDraft ?? api.update.mock.calls[0]?.[1].planningDraft ?? {},
    targetConfiguration: body.target ?? {},
  }));
});

it.each([
  {
    role: "Cloud Engineer target workspace",
    review: false,
    action: null,
    stale: false,
  },
  {
    role: "Cloud Engineer target workspace",
    review: false,
    action: "execute",
    stale: false,
  },
  {
    role: "Platform Architect review",
    review: true,
    action: "approve",
    stale: false,
  },
  {
    role: "Cloud Engineer target workspace",
    review: false,
    action: "execute",
    stale: true,
  },
])(
  "opens the saved target and follows role-specific navigation for $role ($action, stale: $stale)",
  async ({ role, review, action, stale }) => {
    api.canEdit = !review;
    api.canApprove = review;
    const settings = vi.spyOn(runtime, "runtimeConfig").mockImplementation(
      () =>
        ({
          migrationTargetPreparation: true,
        }) as ReturnType<typeof runtime.runtimeConfig>,
    );
    const target = {
      clusterId: "CLU-fixture",
      clusterName: "example-destination",
      environmentId: "ENV-fixture",
      environmentApprovedVersion: 1,
      customerId: migration.customerId,
      platform: "EKS",
      status: "ACTIVE",
    };
    api.targets.mockResolvedValue({
      items: [target],
      pagination: { totalPages: 1 },
    });
    api.compatibility.mockResolvedValue({
      coverageComplete: false,
      targetClusterId: target.clusterId,
      decision: {
        path: "PENDING_EVIDENCE",
        reason: "Workload readiness needs evidence.",
      },
      resourceEvaluations: [
        {
          resource: workload("payment-api"),
          status: "PENDING_EVIDENCE",
          checks: [
            {
              capability: "Admission",
              status: "PENDING_EVIDENCE",
              reason: "Verify on the target.",
            },
          ],
        },
      ],
    });
    const plan = {
      planId: "VAL-fixture",
      migrationId: migration.migrationId,
      version: 2,
      status: action === "execute" ? "APPROVED" : "SUBMITTED",
      planDigest: "test-digest",
      executionReady: false,
      admissionAction: action,
      context: {
        migrationVersion: migration.version - Number(stale),
        targetClusterId: target.clusterId,
        workspaceId: "AWS-fixture",
        preparationBlockers: [],
      },
    };
    const get = vi.spyOn(apiClient, "get").mockImplementation(async (path) => ({
      data: path.endsWith("/artifact-workspaces")
        ? { workspaces: [] }
        : {
            migrationId: migration.migrationId,
            items: action ? [plan] : [],
          },
    }));
    try {
      open(inventory, {
        ...migration,
        targetConfiguration: target,
        planningDraft: {
          schemaVersion: 1,
          workflow: "SOURCE_FIRST",
          assessmentVersion: assessment.assessmentVersion,
          inventoryDigest: inventory.inventoryDigest,
          selectedNamespaces: ["payments"],
          resources: [{ ...workload("payment-api"), treatment: "MIGRATE" }],
        },
      });
      if (review) {
        expect(
          screen.getByRole("heading", { name: "Submitted workload scope" }),
        ).toBeVisible();
        expect(
          screen.queryByRole("button", { name: "Save scope draft" }),
        ).toBeNull();
        fireEvent.click(
          screen.getByRole("button", { name: "Review target & storage" }),
        );
      }
      const stage = screen.getByRole("region", { name: role });
      expect(
        within(stage).getByRole("heading", { name: migration.name }),
      ).toBeVisible();
      expect(within(stage).getByLabelText("Target scope")).toBeVisible();
      const checks = await within(stage).findByText("Per-resource checks (1)");
      expect(checks.parentElement).not.toHaveAttribute("open");
      fireEvent.click(checks);
      const resource = within(stage).getByText("payment-api");
      fireEvent.click(resource);
      expect(within(stage).getByText("Verify on the target.")).toBeVisible();
      if (!review)
        expect(
          within(stage).getByRole("button", {
            name: "Assess target compatibility",
          }),
        ).toBeEnabled();
      expect(
        within(stage).queryByRole("button", { name: "Approve admission plan" }),
      ).toBeNull();
      fireEvent.click(
        within(stage).getByRole("button", { name: "Review admission plan" }),
      );
      if (review) {
        expect(
          await within(stage).findByRole("button", {
            name: "Approve admission plan",
          }),
        ).toBeVisible();
        expect(
          within(stage).queryByRole("combobox", { name: "Target cluster *" }),
        ).not.toBeInTheDocument();
        expect(
          within(stage).queryByRole("button", {
            name: "Assess target compatibility",
          }),
        ).not.toBeInTheDocument();
      } else {
        if (action === "execute" && !stale) {
          expect(
            await within(stage).findByRole("button", {
              name: "Run admission dry-run",
            }),
          ).toBeVisible();
        } else {
          expect(
            await within(stage).findByRole("heading", {
              name: "Prepare admission plan",
            }),
          ).toBeVisible();
        }
      }
      if (stale) {
        fireEvent.click(
          within(stage).getByRole("button", { name: "Validation history" }),
        );
        expect(
          within(stage).getByText("Validation history (1)").parentElement,
        ).toHaveAttribute("open");
        expect(
          within(stage).getByText(/belongs to an earlier migration version/),
        ).toBeVisible();
        expect(
          within(stage).queryByRole("button", {
            name: "Run admission dry-run",
          }),
        ).not.toBeInTheDocument();
      }
      if (action)
        expect(
          within(stage).getByText(plan.planId, { exact: !stale }),
        ).toBeVisible();
      if (stale)
        fireEvent.click(
          screen.getByRole("button", { name: "Back to admission" }),
        );
      fireEvent.click(screen.getByRole("button", { name: "Back to target" }));
      fireEvent.click(
        screen.getByRole("button", { name: "Back to migration scope" }),
      );
      if (review) {
        expect(
          screen.queryByRole("button", { name: "Save scope draft" }),
        ).toBeNull();
        fireEvent.click(
          screen.getByRole("button", { name: "Review target & storage" }),
        );
      } else {
        expect(
          screen.getByRole("button", { name: "Save scope draft" }),
        ).toBeDisabled();
        fireEvent.click(
          screen.getByRole("button", { name: "Match repository files" }),
        );
        expect(
          screen.getByRole("button", { name: "Match repository" }),
        ).toHaveAttribute("aria-pressed", "true");
        fireEvent.click(
          screen.getByRole("button", { name: /Target & compatibility/ }),
        );
      }
      expect(screen.getByRole("region", { name: role })).toBeVisible();
      expect(api.update).not.toHaveBeenCalled();
    } finally {
      get.mockRestore();
      settings.mockRestore();
    }
  },
);
it("keeps the six-stage migration workflow after source creation and never auto-selects all workloads in a namespace", async () => {
  open();
  const flow = screen.getByRole("list", { name: "Migration workflow" });
  expect(within(flow).getAllByRole("listitem")).toHaveLength(6);
  expect(screen.queryByText("Migration Plan")).not.toBeInTheDocument();
  const save = screen.getByRole("button", {
    name: "Save & match repository",
  });
  expect(save).toBeDisabled();
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  );
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  ).not.toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-worker" }),
  ).not.toBeChecked();
  expect(save).toBeDisabled();
  expect(api.targets).not.toHaveBeenCalled();
});
it("saves only the selected workload, its dependencies without asking for deployment metadata before target selection", async () => {
  open();
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  );
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  );
  expect(
    screen.queryByLabelText("Deployment method for payment-api"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", {
      name: /resolve deployment sources in discovery/,
    }),
  ).not.toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Save & match repository" }),
  );
  await waitFor(() => expect(api.update).toHaveBeenCalled());
  const draft = api.update.mock.calls[0][1].planningDraft;
  expect(draft.workflow).toBe("SOURCE_FIRST");
  expect(draft.resources.map((r: { name: string }) => r.name)).toEqual([
    "payment-api",
    "payment-api-config",
  ]);
  expect(draft.selectedNamespaces).toEqual(["payments"]);
  expect(draft.deploymentSources).toEqual([]);
  expect(api.targets).not.toHaveBeenCalled();
  fireEvent.click(
    await screen.findByRole("button", { name: "Continue to collection" }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Continue to target" }),
  );
  await screen.findByRole("heading", {
    name: "Choose a Navigan-managed destination",
  });
  expect(api.analyzeTarget).not.toHaveBeenCalled();
  expect(
    screen.getByRole("button", { name: "Assess target compatibility" }),
  ).toBeDisabled();
});
it("does not advance to target selection after a failed scope save", async () => {
  api.update.mockRejectedValue(new Error("Save failed"));
  open();
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  );
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Save & match repository" }),
  );
  await screen.findByRole("alert");
  expect(
    screen.queryByRole("heading", {
      name: "Choose a Navigan-managed destination",
    }),
  ).not.toBeInTheDocument();
  expect(api.targets).not.toHaveBeenCalled();
});
it("keeps evidence read-only without migration edit permission", () => {
  api.canEdit = false;
  open();
  expect(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Save scope draft" }),
  ).toBeDisabled();
});

it("saves target mappings for selected PVCs before checking readiness and keeps approval gated", async () => {
  api.targets.mockResolvedValue({
    items: [
      {
        clusterId: "CLU-fixture",
        customerId: "CUS-fixture",
        clusterName: "example-target",
        environmentId: "ENV-fixture",
        environmentApprovedVersion: 8,
        status: "ACTIVE",
        platform: "EKS",
      },
      {
        clusterId: "CLU-other",
        customerId: "CUS-other",
        clusterName: "other-target",
        status: "ACTIVE",
        platform: "EKS",
      },
    ],
    pagination: { totalPages: 1 },
  });
  api.analyzeTarget.mockResolvedValue({ assessment: {} });
  api.compatibility.mockResolvedValue({
    coverageComplete: false,
    decision: { path: "PENDING_EVIDENCE", reason: "Missing target coverage" },
    resourceEvaluations: [],
    storageEvidence: {
      targetStorageClasses: ["target-balanced"],
      claims: [
        {
          namespace: "payments",
          name: "data-payments",
          targetStorageClass: "target-balanced",
          status: "PARTIAL",
          reason: "Target StorageClass and CSI evidence observed.",
        },
      ],
    },
  });
  let current = migration;
  api.update.mockImplementation(async (_id, body) => {
    current = {
      ...current,
      version: body.version + 1,
      planningDraft: body.planningDraft ?? current.planningDraft,
      targetConfiguration: body.target ?? current.targetConfiguration,
    };
    return current;
  });
  const claim = {
    apiVersion: "v1",
    kind: "PersistentVolumeClaim",
    namespace: "payments",
    storageClassName: "source-standard",
    requestedStorage: "5Gi",
    accessModes: ["ReadWriteOnce"],
  };
  open({
    ...inventory,
    resources: [
      ...inventory.resources.filter(
        (resource) => resource.name !== "payment-api",
      ),
      {
        ...workload("payment-api"),
        dependencyReferences: [
          ...workload("payment-api").dependencyReferences,
          { kind: claim.kind, name: "data-payments" },
        ],
      },
      { ...claim, name: "data-payments" },
      { ...claim, name: "out-of-scope" },
    ],
  });
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  );
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  );
  expect(
    screen.queryByLabelText("Persistent data strategy"),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText(/Persistent data migration is handled outside Navigan/),
  ).toBeVisible();
  fireEvent.click(
    screen.getByRole("button", { name: "Save & match repository" }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Continue to collection" }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Continue to target" }),
  );
  const target = await screen.findByLabelText("Target cluster *");
  await screen.findByRole("option", { name: /example-target/ });
  expect(
    screen.queryByRole("option", { name: /other-target/ }),
  ).not.toBeInTheDocument();
  fireEvent.change(target, { target: { value: "CLU-fixture" } });
  const mapping = screen.getByLabelText(
    "Target StorageClass for payments/data-payments",
  );
  expect(mapping).toHaveValue("");
  expect(
    screen.queryByLabelText("Target StorageClass for payments/out-of-scope"),
  ).not.toBeInTheDocument();
  fireEvent.change(mapping, { target: { value: "target-balanced" } });
  fireEvent.click(
    screen.getByRole("button", { name: "Assess target compatibility" }),
  );
  await screen.findByRole("heading", { name: /Pending evidence/ });
  expect(api.update.mock.calls[1][1].target.clusterId).toBe("CLU-fixture");
  expect(api.update.mock.calls[1][1]).not.toHaveProperty("planningDraft");
  expect(api.update).toHaveBeenNthCalledWith(
    3,
    "MIG-fixture",
    expect.objectContaining({
      version: 8,
      planningDraft: expect.objectContaining({
        dataStrategy: "DATA_MIGRATION_HANDLED_SEPARATELY",
        storageMappings: [
          {
            namespace: "payments",
            sourceClaim: "data-payments",
            targetStorageClass: "target-balanced",
            targetCapacity: "5Gi",
            targetAccessMode: "ReadWriteOnce",
            status: "PROPOSED",
          },
        ],
      }),
    }),
  );
  expect(api.update.mock.calls[2][1]).not.toHaveProperty("target");
  expect(api.update.mock.invocationCallOrder[2]).toBeLessThan(
    api.analyzeTarget.mock.invocationCallOrder[0],
  );
  expect(api.analyzeTarget).toHaveBeenCalledWith("MIG-fixture");
  fireEvent.click(
    screen.getByRole("button", {
      name: "Confirm storage mapping for payments/data-payments",
    }),
  );
  await screen.findByText("Storage mapping reviewed");
  expect(api.update).toHaveBeenNthCalledWith(
    4,
    "MIG-fixture",
    expect.objectContaining({
      version: 9,
      planningDraft: expect.objectContaining({
        storageMappings: [
          expect.objectContaining({
            sourceClaim: "data-payments",
            targetStorageClass: "target-balanced",
            status: "REVIEWED",
          }),
        ],
      }),
    }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Review scope & readiness" }),
  );
  expect(
    screen.getByRole("button", { name: "Submit for migration approval" }),
  ).toBeDisabled();
  expect(
    screen.queryByRole("button", { name: "Execute migration" }),
  ).not.toBeInTheDocument();
});

it("requires a saved scope before showing collection and preserves selections between views", async () => {
  open();
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  );
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Match repository" }));
  expect(
    screen.getByRole("heading", {
      name: "Save your scope before collecting artifacts",
    }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Create workspace" }),
  ).not.toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Workloads & dependencies" }),
  );
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  ).toBeChecked();
  expect(api.update).not.toHaveBeenCalled();
});

it("selects and deselects only shown workloads while retaining other selections", async () => {
  open();
  expect(screen.getByRole("button", { name: "Select all" })).toBeDisabled();
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
  );
  const search = screen.getByRole("textbox", { name: "Find workload" });
  fireEvent.change(search, { target: { value: "payment-api" } });
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  ).toBeChecked();
  expect(screen.getByRole("button", { name: "Select all" })).toBeDisabled();
  fireEvent.change(search, { target: { value: "payment-worker" } });
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  fireEvent.click(screen.getByRole("button", { name: "Deselect all" }));
  fireEvent.change(search, { target: { value: "" } });
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
  ).toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-worker" }),
  ).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/payment-worker" }),
  ).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Deselect all" }));
  expect(
    screen.getByRole("button", { name: "Save scope draft" }),
  ).toBeDisabled();
  expect(api.update).not.toHaveBeenCalled();
});
it("disables bulk selection for read-only users", () => {
  api.canEdit = false;
  open();
  expect(screen.getByRole("button", { name: "Select all" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Deselect all" })).toBeDisabled();
});

it("guides files and images through one navigation toolbar and reuses an existing workspace", async () => {
  const get = vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-existing",
          namespaces: ["payments"],
          stale: false,
          artifacts: [
            {
              artifactId: "file",
              kind: "REPOSITORY_DEFINITION",
              status: "COLLECTED",
              source: { filePath: "api.yaml" },
            },
          ],
        },
      ],
    },
  });
  try {
    open();
    fireEvent.click(
      within(screen.getByLabelText("Source namespaces")).getByRole("checkbox"),
    );
    fireEvent.click(
      screen.getByRole("checkbox", { name: "Migrate payments/payment-api" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save scope draft" }));
    await screen.findByText(/Migration scope saved/);
    fireEvent.click(screen.getByRole("button", { name: "Match repository" }));
    const navigation = screen.getByRole("navigation", {
      name: "Migration scope views",
    });
    expect(
      within(navigation).getByRole("button", { name: "Match repository" }),
    ).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(
      screen.getByRole("button", { name: "Continue to collection" }),
    );
    await screen.findByRole("heading", { name: "Collect files and images" });
    await screen.findByRole("table", { name: "Artifact collection summary" });
    expect(
      screen.queryByRole("button", { name: "Create workspace" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Save scope draft" }),
    ).not.toBeInTheDocument();
    expect(
      within(navigation).getByRole("button", { name: "Files & images" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(navigation).queryByRole("button", { name: /Review & export/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create export" })).toBeEnabled();
    fireEvent.click(
      screen.getByRole("button", { name: "Review manifest inputs" }),
    );
    expect(
      screen.getByRole("columnheader", { name: "S3 location" }),
    ).toBeVisible();
    expect(screen.getByText("api.yaml")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Continue to target" }));
    await screen.findByRole("heading", {
      name: "Choose a Navigan-managed destination",
    });
    expect(
      screen.getByRole("heading", { name: "Target Compatibility" }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Target Compatibility" }),
    ).toBeVisible();
    expect(api.update).toHaveBeenCalledTimes(1);
  } finally {
    get.mockRestore();
  }
});

it("opens an evidence-backed dependency map and list without saving or changing selection", async () => {
  open({
    ...inventory,
    resources: [
      {
        ...workload("api"),
        dependencyReferences: [
          { kind: "ConfigMap", name: "shared" },
          { kind: "Secret", name: "missing" },
        ],
      },
      {
        ...workload("other"),
        dependencyReferences: [{ kind: "ConfigMap", name: "shared" }],
      },
      {
        apiVersion: "v1",
        kind: "ConfigMap",
        name: "shared",
        namespace: "payments",
      },
      {
        apiVersion: "v1",
        kind: "Secret",
        name: "missing",
        namespace: "elsewhere",
      },
      { apiVersion: "v1", kind: "Service", name: "api", namespace: "payments" },
    ],
  });
  const dependencies = screen.getByRole("button", { name: "Dependencies" });
  expect(dependencies).toBeDisabled();
  fireEvent.click(
    within(screen.getByLabelText("Source namespaces"))
      .getAllByRole("checkbox")
      .find((n) => n.closest("label")?.textContent?.includes("payments"))!,
  );
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  fireEvent.click(dependencies);
  expect(
    screen.getByRole("heading", { name: "Inspect workload dependencies" }),
  ).toBeVisible();
  expect(screen.queryByRole("button", { name: /Service api/ })).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: /ConfigMap shared Shared/ }),
  );
  expect(screen.getByText(/Referenced by 2/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("Reference filter"), {
    target: { value: "missing" },
  });
  expect(screen.queryByRole("button", { name: /ConfigMap shared/ })).toBeNull();
  expect(
    screen.getByRole("button", { name: /Secret missing Missing/ }),
  ).toBeVisible();
  fireEvent.change(screen.getByLabelText("Find a resource"), {
    target: { value: "unknown" },
  });
  expect(screen.getByText("No matching references.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "List view" }));
  expect(
    screen.getByRole("table", { name: "Associated resources" }),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Return to scope" }));
  expect(
    screen.getByRole("checkbox", { name: "Migrate payments/api" }),
  ).toBeChecked();
  expect(api.update).not.toHaveBeenCalled();
});
