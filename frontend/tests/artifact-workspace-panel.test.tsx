import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ArtifactWorkspacePanel } from "../src/modules/migration-management/artifact-workspace-panel";
const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/shared/api/client", () => ({
  apiClient: api,
  writeHeaders: () => ({}),
  normalizeApiError: () => ({ message: "Storage not configured" }),
}));
const props = {
  migrationId: "MIG-one",
  version: 2,
  inventoryDigest: "current",
  namespaces: ["shop", "platform"],
  canEdit: true,
};
beforeEach(() => vi.clearAllMocks());
it("keeps images collectable while a source recovery needs polling and shows only the selected category action", async () => {
  const workspace = {
    workspaceId: "AWS-independent",
    namespaces: ["shop"],
    stale: false,
    status: "COLLECTING",
    artifacts: [
      {
        artifactId: "image",
        kind: "IMAGE",
        status: "PENDING_COLLECTION",
        source: { reference: "ghcr.io/example/app:1" },
      },
      {
        artifactId: "live",
        kind: "LIVE_DEFINITION",
        status: "RECOVERING",
        source: { resource: { namespace: "shop", kind: "Job", name: "check" } },
        validation: { recovery: { status: "RECOVERING", jobId: "REC-one" } },
      },
    ],
    jobs: [],
  };
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  api.post.mockResolvedValue({
    data: {
      ...workspace,
      jobs: [
        {
          jobId: "image-job",
          artifactId: "image",
          status: "QUEUED",
          attempts: 0,
        },
      ],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Container images/ }),
  );
  expect(
    screen.getByText("Source recovery needs a status check"),
  ).toBeVisible();
  expect(
    screen.queryByText("Artifact collection queued or running"),
  ).not.toBeInTheDocument();
  const copy = screen.getByRole("button", {
    name: "Collect / retry available images",
  });
  expect(copy).toBeEnabled();
  expect(
    screen.queryByRole("button", { name: "Collect / retry repository files" }),
  ).not.toBeInTheDocument();
  fireEvent.click(copy);
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/artifact-workspaces/AWS-independent/collection-jobs",
      { version: 2, artifactKind: "IMAGE" },
      expect.anything(),
    ),
  );
  expect(copy).toBeDisabled();
});
it("updates a blocked index from current source checks and selects the revised snapshot", async () => {
  const old = {
    workspaceId: "AWS-before-checks",
    namespaces: ["shop"],
    stale: false,
    artifacts: [
      { artifactId: "old-image", kind: "IMAGE", status: "CHECK_REQUIRED" },
    ],
  };
  const revised = {
    workspaceId: "AWS-updated",
    namespaces: ["shop"],
    stale: false,
    reusedArtifactCount: 1,
    artifacts: [
      {
        artifactId: "reused",
        kind: "IMAGE",
        status: "COLLECTED",
        source: { reference: "registry.example/reused" },
      },
      {
        artifactId: "image",
        kind: "IMAGE",
        status: "PENDING_COLLECTION",
        source: { reference: "registry.example/new" },
      },
      {
        artifactId: "file",
        kind: "REPOSITORY_DEFINITION",
        status: "PENDING_COLLECTION",
        source: { filePath: "app.yaml" },
      },
    ],
  };
  api.get.mockResolvedValue({ data: { workspaces: [old] } });
  api.post.mockResolvedValue({ data: revised });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  const update = await screen.findByRole("button", {
    name: "Update workspace index",
  });
  expect(
    screen.getByRole("button", { name: "Create workspace" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /Container images/ }));
  expect(
    screen.getByRole("button", { name: "Collect / retry available images" }),
  ).toBeDisabled();
  fireEvent.click(update);
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/artifact-workspaces",
      { version: 2, inventoryDigest: "current", namespaces: ["shop"] },
      expect.anything(),
    ),
  );
  expect(
    await screen.findByText(
      /1 previously saved artifacts reused after verification/,
    ),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Collect / retry available images" }),
  ).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: /Repository files/ }));
  expect(
    screen.getByRole("button", { name: "Collect / retry repository files" }),
  ).toBeEnabled();
  expect(
    screen.getByRole("option", { name: /AWS-updated/ }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("option", { name: /AWS-before-checks/ }),
  ).toBeInTheDocument();
  expect(screen.getByRole("combobox")).toHaveValue("AWS-updated");
});
it("retains the existing snapshot if updating the index fails", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-existing",
          namespaces: ["shop"],
          stale: false,
          artifacts: [],
        },
      ],
    },
  });
  api.post.mockRejectedValue(new Error("source check failed"));
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Update workspace index" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Storage not configured",
  );
  expect(
    document.getElementById("export-help-AWS-existing"),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(/previously saved artifacts reused/),
  ).not.toBeInTheDocument();
});
it("prevents index updates while copying is running or for a viewer", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-existing",
          namespaces: ["shop"],
          stale: false,
          jobs: [{ jobId: "job", status: "RUNNING", attempts: 1 }],
          artifacts: [],
        },
      ],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
      canEdit={false}
    />,
  );
  expect(
    await screen.findByRole("button", { name: "Update workspace index" }),
  ).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});
it("requires scope and does not collect automatically", () => {
  render(<ArtifactWorkspacePanel {...props} />);
  expect(api.get).not.toHaveBeenCalled();
  expect(
    screen.getByRole("button", {
      name: "Create workspace",
      hidden: true,
    }),
  ).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});
it("creates only selected snapshot scope", async () => {
  api.post.mockResolvedValue({
    data: {
      workspaceId: "AWS-one",
      namespaces: ["shop"],
      stale: false,
      artifacts: [],
    },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByLabelText("shop"));
  fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/artifact-workspaces",
      { version: 2, inventoryDigest: "current", namespaces: ["shop"] },
      expect.anything(),
    ),
  );
  expect(
    await screen.findByText(/0 \/ 0 artifacts collected/),
  ).toHaveTextContent("Target readiness not verified");
});
it("reports failure without success", async () => {
  api.post.mockRejectedValue(new Error());
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByLabelText("shop"));
  fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Storage not configured",
  );
  expect(screen.queryByText("Workspace index created")).not.toBeInTheDocument();
});
it("prevents viewer creation", () => {
  render(<ArtifactWorkspacePanel {...props} canEdit={false} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  expect(screen.getByLabelText("shop")).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Create workspace" }),
  ).toBeDisabled();
});

it("queues repository collection for the selected workspace", async () => {
  const workspace = {
    workspaceId: "AWS-one",
    namespaces: ["shop"],
    stale: false,
    status: "PLANNED",
    artifacts: [
      {
        artifactId: "a",
        kind: "REPOSITORY_DEFINITION",
        status: "PENDING_COLLECTION",
      },
    ],
  };
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  api.post.mockResolvedValue({
    data: {
      ...workspace,
      status: "COLLECTING",
      jobs: [{ jobId: "j", status: "QUEUED", attempts: 0 }],
    },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Collect / retry repository files",
    }),
  );
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/artifact-workspaces/AWS-one/collection-jobs",
      { version: 2 },
      expect.anything(),
    ),
  );
  expect(
    await screen.findByText("Artifact collection queued or running"),
  ).toBeInTheDocument();
});

it("disables collection for an old snapshot", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-one",
          namespaces: ["shop"],
          stale: true,
          artifacts: [
            {
              artifactId: "a",
              kind: "REPOSITORY_DEFINITION",
              status: "PENDING_COLLECTION",
            },
          ],
        },
      ],
    },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  expect(
    await screen.findByRole("button", {
      name: "Collect / retry repository files",
    }),
  ).toBeDisabled();
});

it("queues available images separately", async () => {
  const workspace = {
    workspaceId: "AWS-one",
    namespaces: ["shop"],
    stale: false,
    status: "PLANNED",
    artifacts: [
      { artifactId: "image", kind: "IMAGE", status: "PENDING_COLLECTION" },
    ],
  };
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  api.post.mockResolvedValue({
    data: { ...workspace, status: "COLLECTING", jobs: [] },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Collect / retry available images",
    }),
  );
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/artifact-workspaces/AWS-one/collection-jobs",
      { version: 2, artifactKind: "IMAGE" },
      expect.anything(),
    ),
  );
});

it("keeps missing images in recovery", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-one",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            { artifactId: "image", kind: "IMAGE", status: "RECOVERY_REQUIRED" },
          ],
        },
      ],
    },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  expect(
    await screen.findByRole("button", {
      name: "Collect / retry available images",
    }),
  ).toBeDisabled();
});

it("preserves selections while searching and lets the user clear the full scope", () => {
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByLabelText("shop"));
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search namespaces" }),
    { target: { value: "platform" } },
  );
  expect(screen.queryByLabelText("shop")).not.toBeInTheDocument();
  expect(screen.getByText("1 of 2 selected")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  expect(screen.getByText("2 of 2 selected")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
  expect(
    screen.getByRole("button", { name: "Create workspace" }),
  ).toBeDisabled();
});

it("separates saved artifacts, pending collection, and recovery in its summary", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-one",
          namespaces: ["shop"],
          stale: false,
          status: "PARTIAL",
          artifacts: [
            {
              artifactId: "a",
              kind: "REPOSITORY_DEFINITION",
              status: "COLLECTED",
            },
            { artifactId: "b", kind: "IMAGE", status: "PENDING_COLLECTION" },
            {
              artifactId: "c",
              kind: "LIVE_DEFINITION",
              status: "EXPORT_REQUIRED",
            },
          ],
        },
      ],
    },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  expect(
    await screen.findByText("Ready to collect available artifacts"),
  ).toBeInTheDocument();
  const metrics = screen.getByLabelText("Artifact collection progress");
  expect(metrics).toHaveTextContent(
    "3Required artifacts1Saved to S31Awaiting collection1Needs attention",
  );
  fireEvent.click(screen.getByText("View required files, images & status"));
  expect(
    screen.getByText("Export definition from source cluster"),
  ).toBeInTheDocument();
});

it("exports a selected live definition and checks its progress in the same workspace", async () => {
  const artifact = {
    artifactId: "live-one",
    kind: "LIVE_DEFINITION",
    status: "EXPORT_REQUIRED",
    source: {
      resource: { namespace: "shop", kind: "Deployment", name: "api" },
    },
    validation: {} as { recovery?: { jobId: string; status: string } },
  };
  const workspace = {
    workspaceId: "AWS-one",
    namespaces: ["shop"],
    stale: false,
    artifacts: [artifact],
  };
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  api.post.mockImplementation(async () => {
    artifact.status = "RECOVERING";
    artifact.validation.recovery = { jobId: "REC-one", status: "RECOVERING" };
    return { data: { job: artifact.validation.recovery } };
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  fireEvent.click(
    await screen.findByText("View required files, images & status"),
  );
  expect(screen.getByText("shop / Deployment / api")).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Export live definition" }),
  );
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/deployment-evidence",
      {
        version: 2,
        recovery: {
          operation: "START",
          workspaceId: "AWS-one",
          artifactId: "live-one",
        },
      },
      expect.anything(),
    ),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Check recovery progress" }),
  );
  await waitFor(() =>
    expect(api.post).toHaveBeenLastCalledWith(
      "/migrations/MIG-one/deployment-evidence",
      {
        version: 2,
        recovery: {
          operation: "POLL",
          workspaceId: "AWS-one",
          artifactId: "live-one",
          jobId: "REC-one",
        },
      },
      expect.anything(),
    ),
  );
});

it("shows saved recovered Helm data as requiring review", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-one",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            {
              artifactId: "helm",
              kind: "HELM_RELEASE",
              status: "COLLECTED",
              source: { namespace: "shop", release: "app" },
              validation: { reviewRequired: true },
            },
          ],
        },
      ],
    },
  });
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  fireEvent.click(
    await screen.findByText("View required files, images & status"),
  );
  expect(screen.getByText("shop / app")).toBeInTheDocument();
  expect(screen.getByText(/Recovered copy: review/)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Recover Helm release" }),
  ).not.toBeInTheDocument();
});

const recoveryWorkspace = () => ({
  workspaceId: "AWS-one",
  namespaces: ["shop"],
  stale: false,
  artifacts: [
    {
      artifactId: "live-one",
      kind: "LIVE_DEFINITION",
      status: "EXPORT_REQUIRED",
      source: {
        resource: { namespace: "shop", kind: "Deployment", name: "api" },
      },
    },
  ],
});
async function openRecovery() {
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  fireEvent.click(
    await screen.findByText("View required files, images & status"),
  );
  return screen.getByRole("button", { name: "Export live definition" });
}

it("shows a failed recovery request beside the clicked artifact", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [recoveryWorkspace()] } });
  api.post.mockRejectedValue(new Error("denied"));
  const button = await openRecovery();
  const row = button.closest("tr")!;
  fireEvent.click(button);
  const alert = await screen.findByRole("alert");
  expect(row).toContainElement(alert);
  expect(alert).toHaveTextContent("Storage not configured");
  expect(button).toBeEnabled();
});

it("shows starting progress immediately while recovery is being requested", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [recoveryWorkspace()] } });
  let reject!: (error: Error) => void;
  api.post.mockImplementation(
    () =>
      new Promise((_, fail) => {
        reject = fail;
      }),
  );
  const button = await openRecovery();
  const row = button.closest("tr")!;
  fireEvent.click(button);
  expect(row).toHaveTextContent("Starting source recovery…");
  expect(button).toBeDisabled();
  reject(new Error("denied"));
  await screen.findByRole("alert");
});

it("retains the accepted recovery handle when workspace refresh fails", async () => {
  api.get
    .mockResolvedValueOnce({ data: { workspaces: [recoveryWorkspace()] } })
    .mockRejectedValue(new Error("refresh failed"));
  api.post.mockResolvedValue({
    data: { job: { jobId: "REC-accepted", status: "RECOVERING" } },
  });
  fireEvent.click(await openRecovery());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Recovery response received, but the workspace could not refresh",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Check recovery progress" }),
  );
  await waitFor(() =>
    expect(api.post).toHaveBeenLastCalledWith(
      "/migrations/MIG-one/deployment-evidence",
      {
        version: 2,
        recovery: {
          operation: "POLL",
          workspaceId: "AWS-one",
          artifactId: "live-one",
          jobId: "REC-accepted",
        },
      },
      expect.anything(),
    ),
  );
});

function historicalWorkspace() {
  const parent = {
    apiVersion: "batch/v1",
    kind: "CronJob",
    namespace: "shop",
    name: "check",
  };
  return {
    workspaceId: "AWS-one",
    namespaces: ["shop"],
    stale: false,
    artifacts: [
      {
        artifactId: "job",
        kind: "LIVE_DEFINITION",
        status: "RECOVERY_REQUIRED",
        source: {
          resource: { namespace: "shop", kind: "Job", name: "check-123" },
        },
        validation: {
          recovery: { jobId: "REC-failed", status: "CUSTOMER_INPUT_REQUIRED" },
        },
      },
      {
        artifactId: "definition",
        kind: "REPOSITORY_DEFINITION",
        status: "COLLECTED",
        source: { filePath: "operations.yaml" },
        workloads: [parent],
      },
      {
        artifactId: "image",
        kind: "IMAGE",
        status: "COLLECTED",
        workloads: [parent],
      },
    ],
  };
}
async function openHistoricalReview() {
  render(<ArtifactWorkspacePanel {...props} />);
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  fireEvent.click(
    await screen.findByText("View required files, images & status"),
  );
  fireEvent.click(screen.getByText("Review deleted Job run"));
}

it("requires a selected saved CronJob and confirmation before recording a historical exclusion", async () => {
  const workspace = historicalWorkspace();
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  const completed = {
    ...workspace,
    artifacts: workspace.artifacts.map((a) =>
      a.artifactId === "job"
        ? {
            ...a,
            status: "EXCLUDED_FROM_REPLAY",
            validation: {
              ...a.validation,
              historicalReview: {
                parent: { kind: "CronJob", namespace: "shop", name: "check" },
                reviewedAt: "2026-10-22",
              },
            },
          }
        : a,
    ),
  };
  api.post.mockResolvedValue({ data: { workspace: completed } });
  await openHistoricalReview();
  const button = screen.getByRole("button", {
    name: "Record historical exclusion",
  });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Saved parent CronJob"), {
    target: {
      value: JSON.stringify({ artifactId: "definition", name: "check" }),
    },
  });
  expect(button).toBeDisabled();
  fireEvent.click(
    screen.getByLabelText(
      "I checked that this is a deleted historical run of the selected CronJob.",
    ),
  );
  fireEvent.click(button);
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/deployment-evidence",
      {
        version: 2,
        recovery: {
          operation: "EXCLUDE_HISTORICAL_JOB",
          workspaceId: "AWS-one",
          artifactId: "job",
          parentArtifactId: "definition",
          parentCronJobName: "check",
          confirmHistoricalRun: true,
        },
      },
      expect.anything(),
    ),
  );
  expect(
    await screen.findByText(/2 \/ 2 artifacts collected/),
  ).toHaveTextContent("Target readiness not verified");
  expect(
    screen.getByText("Historical run · Excluded from replay"),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/1 historical Job run excluded from replay/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Export live definition" }),
  ).not.toBeInTheDocument();
});

it("keeps a historical Job unresolved if saving its review fails", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [historicalWorkspace()] } });
  api.post.mockRejectedValue(new Error("receipt failed"));
  await openHistoricalReview();
  fireEvent.change(screen.getByLabelText("Saved parent CronJob"), {
    target: {
      value: JSON.stringify({ artifactId: "definition", name: "check" }),
    },
  });
  fireEvent.click(
    screen.getByLabelText(
      "I checked that this is a deleted historical run of the selected CronJob.",
    ),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Record historical exclusion" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Storage not configured",
  );
  expect(
    screen.queryByText("Historical run · Excluded from replay"),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Export live definition" }),
  ).toBeEnabled();
});

it("clears historical confirmation when the parent selection changes", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [historicalWorkspace()] } });
  await openHistoricalReview();
  const select = screen.getByLabelText("Saved parent CronJob");
  fireEvent.change(select, {
    target: {
      value: JSON.stringify({ artifactId: "definition", name: "check" }),
    },
  });
  const confirm = screen.getByLabelText(
    "I checked that this is a deleted historical run of the selected CronJob.",
  );
  fireEvent.click(confirm);
  expect(
    screen.getByRole("button", { name: "Record historical exclusion" }),
  ).toBeEnabled();
  fireEvent.change(select, { target: { value: "" } });
  expect(confirm).not.toBeChecked();
  expect(
    screen.getByRole("button", { name: "Record historical exclusion" }),
  ).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

function readyExportWorkspace() {
  return {
    workspaceId: "AWS-one",
    namespaces: ["shop"],
    stale: false,
    artifacts: [
      {
        artifactId: "definition",
        kind: "REPOSITORY_DEFINITION",
        status: "COLLECTED",
      },
      { artifactId: "image", kind: "IMAGE", status: "COLLECTED" },
      {
        artifactId: "historical",
        kind: "LIVE_DEFINITION",
        status: "EXCLUDED_FROM_REPLAY",
      },
    ],
  };
}
async function openExportWorkspace(
  canEdit = true,
  onExportCreated?: (workspaceId: string, exportId: string) => void,
) {
  render(
    <ArtifactWorkspacePanel
      {...props}
      canEdit={canEdit}
      onExportCreated={onExportCreated}
    />,
  );
  fireEvent.click(screen.getByText("Migration files & images"));
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  return screen.findByRole("button", { name: "Create workspace export" });
}
const exportedManifest = {
  exportId: "EXP-one",
  downloadUrl: "https://private.example/export.json?versionId=one",
  expiresInSeconds: 300,
  collectedArtifactCount: 2,
  excludedArtifactCount: 1,
  storage: { versionId: "one", sha256: "a".repeat(64) },
};

it("creates and downloads a version-pinned export while retaining target review limits", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [readyExportWorkspace()] } });
  api.post.mockResolvedValue({ data: exportedManifest });
  const onExportCreated = vi.fn();
  fireEvent.click(await openExportWorkspace(true, onExportCreated));
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/artifact-workspaces/AWS-one/exports",
      { version: 2 },
      expect.anything(),
    ),
  );
  const download = await screen.findByRole("link", {
    name: "Download export manifest",
  });
  expect(download).toHaveAttribute("href", exportedManifest.downloadUrl);
  expect(onExportCreated).toHaveBeenCalledExactlyOnceWith(
    "AWS-one",
    exportedManifest.exportId,
  );
  expect(screen.getByText(/Export saved to S3/)).toHaveTextContent(
    "2 collected artifacts · 1 historical exclusions · Target readiness not verified",
  );
  expect(screen.getByText(/EXP-one · SHA-256:/)).toHaveTextContent(
    "a".repeat(64),
  );
});

it("does not offer a download when export verification fails", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [readyExportWorkspace()] } });
  api.post.mockRejectedValue(new Error("object missing"));
  const onExportCreated = vi.fn();
  fireEvent.click(await openExportWorkspace(true, onExportCreated));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Storage not configured",
  );
  expect(onExportCreated).not.toHaveBeenCalled();
  expect(
    screen.queryByRole("link", { name: "Download export manifest" }),
  ).not.toBeInTheDocument();
});

it("prevents export while a required artifact remains unresolved", async () => {
  const workspace = readyExportWorkspace();
  workspace.artifacts[0].status = "PENDING_COLLECTION";
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  expect(await openExportWorkspace()).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("prevents a viewer from creating an export", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [readyExportWorkspace()] } });
  expect(await openExportWorkspace(false)).toBeDisabled();
});

it("explains expired download links without following them", async () => {
  const clock = vi.spyOn(Date, "now").mockReturnValue(1000);
  try {
    api.get.mockResolvedValue({
      data: { workspaces: [readyExportWorkspace()] },
    });
    api.post.mockResolvedValue({ data: exportedManifest });
    fireEvent.click(await openExportWorkspace());
    const download = await screen.findByRole("link", {
      name: "Download export manifest",
    });
    clock.mockReturnValue(302000);
    expect(fireEvent.click(download)).toBe(false);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The download link expired",
    );
  } finally {
    clock.mockRestore();
  }
});

it("loads saved workspaces only when the guided view opens and never collects implicitly", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-existing",
          namespaces: ["shop"],
          stale: false,
          artifacts: [],
        },
      ],
    },
  });
  const { rerender } = render(
    <ArtifactWorkspacePanel {...props} guided active={false} />,
  );
  expect(api.get).not.toHaveBeenCalled();
  rerender(<ArtifactWorkspacePanel {...props} guided active />);
  await screen.findByText("Workspace index created");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByText("Create another workspace")).toBeVisible();
  rerender(<ArtifactWorkspacePanel {...props} guided active={false} />);
  rerender(<ArtifactWorkspacePanel {...props} guided active />);
  expect(api.get).toHaveBeenCalledTimes(1);
});

it("provides a retry after saved-workspace loading fails without creating anything", async () => {
  api.get.mockRejectedValueOnce(new Error("unavailable"));
  render(<ArtifactWorkspacePanel {...props} guided active />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Storage not configured",
  );
  api.get.mockResolvedValueOnce({ data: { workspaces: [] } });
  fireEvent.click(screen.getByRole("button", { name: "Load workspaces" }));
  await screen.findByText(/No saved workspaces yet/);
  expect(api.post).not.toHaveBeenCalled();
});

it("separates remaining artifacts from saved copies without changing collection state", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-filter",
          namespaces: ["shop"],
          stale: false,
          status: "PARTIAL",
          artifacts: [
            {
              artifactId: "saved",
              kind: "REPOSITORY_DEFINITION",
              status: "COLLECTED",
              source: { filePath: "deploy/saved.yaml" },
            },
            {
              artifactId: "pending",
              kind: "IMAGE",
              status: "PENDING_COLLECTION",
              source: { reference: "example.com/shop/api:1" },
            },
          ],
        },
      ],
    },
  });
  render(<ArtifactWorkspacePanel {...props} guided active />);
  await screen.findByRole("button", { name: "Remaining (1)" });
  expect(
    screen.getByRole("button", { name: "All artifacts (2)" }),
  ).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(screen.getByRole("button", { name: "Remaining (1)" }));
  expect(screen.getByText("shop/api:1")).toBeVisible();
  expect(screen.queryByText("deploy/saved.yaml")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Saved / excluded (1)" }));
  expect(screen.getByText("deploy/saved.yaml")).toBeVisible();
  expect(screen.queryByText("shop/api:1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

it("opens registry access review without changing the artifact or starting collection", async () => {
  const review = vi.fn();
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-access",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            {
              artifactId: "image",
              kind: "IMAGE",
              status: "ACCESS_REQUIRED",
              source: { reference: "example.com/shop:1" },
            },
          ],
        },
      ],
    },
  });
  render(
    <ArtifactWorkspacePanel {...props} guided active onReviewAccess={review} />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Review registry access" }),
  );
  expect(review).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
});

it("uses saved namespaces without a second picker and hides unrelated workspace scopes", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-other",
          namespaces: ["platform"],
          stale: false,
          artifacts: [],
        },
        {
          workspaceId: "AWS-scope",
          namespaces: ["shop"],
          stale: false,
          artifacts: [],
        },
      ],
    },
  });
  api.post.mockResolvedValue({
    data: {
      workspaceId: "AWS-new",
      namespaces: ["shop"],
      stale: false,
      artifacts: [],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      guided
      active
      fixedScope
    />,
  );
  await screen.findByText("shop", { selector: "strong" });
  expect(
    screen.queryByText("platform", { selector: "strong" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getAllByRole("list", { name: "Workspace preparation progress" }),
  ).toHaveLength(1);
  expect(
    screen.queryByRole("checkbox", { name: "shop" }),
  ).not.toBeInTheDocument();
  fireEvent.mouseEnter(
    screen.getByRole("button", { name: "About Artifact workspace" }),
  );
  expect(screen.getByRole("tooltip")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Create workspace" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
  expect(api.post).not.toHaveBeenCalled();
});

it("shows one current scope snapshot and allows explicit history review", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-old",
          namespaces: ["shop"],
          stale: true,
          artifacts: [],
        },
        {
          workspaceId: "AWS-current",
          namespaces: ["shop"],
          stale: false,
          artifacts: [],
        },
      ],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      guided
      active
      fixedScope
    />,
  );
  const snapshots = await screen.findByRole("combobox", {
    name: "Workspace snapshot",
  });
  expect(snapshots).toHaveValue("AWS-current");
  expect(
    screen.getAllByRole("list", { name: "Workspace preparation progress" }),
  ).toHaveLength(1);
  fireEvent.change(snapshots, { target: { value: "AWS-old" } });
  expect(
    screen.getByText("Older inventory snapshot · Create a new workspace"),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Create workspace export" }),
  ).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("blocks creation until workspace loading succeeds and after a workspace is created", async () => {
  let complete!: (value: unknown) => void;
  api.get.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        complete = resolve;
      }),
  );
  api.post.mockResolvedValue({
    data: {
      workspaceId: "AWS-created",
      namespaces: ["shop"],
      stale: false,
      artifacts: [],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  const create = screen.getByRole("button", { name: "Create workspace" });
  expect(create).toBeDisabled();
  complete({ data: { workspaces: [] } });
  await waitFor(() => expect(create).toBeEnabled());
  fireEvent.click(create);
  await waitFor(() => expect(create).toBeDisabled());
  expect(create).toBeDisabled();
  fireEvent.click(create);
  expect(api.post).toHaveBeenCalledTimes(1);
});
it("shows returned S3 object paths for saved artifacts and exclusion receipts", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-s3",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            {
              artifactId: "file",
              kind: "REPOSITORY_DEFINITION",
              status: "COLLECTED",
              source: { filePath: "app.yaml" },
              storage: {
                bucket: "workspace-bucket",
                key: "scope/files/app.yaml",
              },
            },
            {
              artifactId: "review",
              kind: "LIVE_DEFINITION",
              status: "EXCLUDED_FROM_REPLAY",
              source: {
                resource: { namespace: "shop", kind: "Job", name: "old-job" },
              },
              storage: {
                bucket: "workspace-bucket",
                key: "scope/reviews/receipt.json",
              },
            },
          ],
        },
      ],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="review"
    />,
  );
  expect(
    await screen.findByText("s3://workspace-bucket/scope/files/app.yaml"),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /Source recovery/ }));
  expect(
    screen.getByText("s3://workspace-bucket/scope/reviews/receipt.json"),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Create workspace" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Collect / retry repository files" }),
  ).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
it("shows the verified export location and workspace folder without inventing per-artifact keys", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [readyExportWorkspace()] } });
  api.post.mockResolvedValue({
    data: {
      ...exportedManifest,
      storage: {
        ...exportedManifest.storage,
        bucket: "workspace-bucket",
        key: "customers/customer/migrations/MIG-one/workspaces/AWS-one/exports/EXP-one.json",
      },
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="review"
    />,
  );
  const button = await screen.findByRole("button", {
    name: "Create workspace export",
  });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  expect(
    await screen.findByText(
      "s3://workspace-bucket/customers/customer/migrations/MIG-one/workspaces/AWS-one/exports/EXP-one.json",
    ),
  ).toBeVisible();
  expect(
    screen.getAllByText(
      "s3://workspace-bucket/customers/customer/migrations/MIG-one/workspaces/AWS-one/",
    ).length,
  ).toBeGreaterThan(0);
});

it("shows each artifact source and links transfer status by artifact ID instead of anonymous job attempts", async () => {
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-copy",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            {
              artifactId: "file",
              kind: "REPOSITORY_DEFINITION",
              status: "COLLECTED",
              source: { repository: "team/shop", filePath: "deploy/api.yaml" },
            },
            {
              artifactId: "image",
              kind: "IMAGE",
              status: "PENDING_COLLECTION",
              source: { reference: "registry.example.com/shop/api@sha256:abc" },
            },
            {
              artifactId: "live",
              kind: "LIVE_DEFINITION",
              status: "PENDING_COLLECTION",
              source: {
                resource: {
                  namespace: "shop",
                  kind: "Deployment",
                  name: "api",
                },
              },
            },
          ],
          jobs: [
            {
              jobId: "j-image",
              artifactId: "image",
              status: "RUNNING",
              attempts: 1,
            },
            {
              jobId: "j-live",
              artifactId: "live",
              status: "FAILED",
              attempts: 2,
              errorCode: "SOURCE_UNAVAILABLE",
            },
            {
              jobId: "j-file",
              artifactId: "file",
              status: "SUCCEEDED",
              attempts: 1,
            },
          ],
        },
      ],
    },
  });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  const row = (text: string) =>
    within(screen.getByText(text, { exact: true }).closest("tr")!);
  await screen.findByText("deploy/api.yaml");
  expect(row("deploy/api.yaml").getByText("GitHub")).toBeVisible();
  expect(row("deploy/api.yaml").getByRole("progressbar")).toHaveAttribute(
    "value",
    "100",
  );
  fireEvent.click(screen.getByRole("button", { name: /Container images/ }));
  const image = row("shop/api");
  expect(image.getByText("Container registry")).toBeVisible();
  expect(image.getByText("Copying image to S3")).toBeVisible();
  expect(image.getByRole("progressbar")).not.toHaveAttribute("value");
  fireEvent.click(screen.getByRole("button", { name: /Source recovery/ }));
  expect(
    row("shop / Deployment / api").getByText("Source cluster · Live export"),
  ).toBeVisible();
  expect(
    row("shop / Deployment / api").getByText("Copy failed · Retry required"),
  ).toBeVisible();
  expect(screen.getByText(/33% complete/)).toBeVisible();
  expect(screen.queryByText(/succeeded · Attempt/)).not.toBeInTheDocument();
  const actions = screen.getByRole("navigation", {
    name: "Migration step actions",
  });
  const controls = screen.getByRole("group", { name: "Workspace controls" });
  const progress = screen.getByRole("progressbar", {
    name: "Collection progress for shop",
  }).parentElement!;
  expect(progress).toContainElement(controls);
  const refresh = within(controls).getByRole("button", {
    name: "Refresh workspace",
  });
  expect(refresh).toBeVisible();
  expect(
    within(actions).queryByText("Workspace options"),
  ).not.toBeInTheDocument();
  fireEvent.click(refresh);
  await waitFor(() => expect(refresh).toBeEnabled());
  expect(api.get).toHaveBeenCalledTimes(2);
  const options = within(controls).getByText("Workspace options");
  fireEvent.click(options);
  const menu = within(controls).getByRole("toolbar", {
    name: "Workspace actions",
  });
  expect(
    within(menu).queryByRole("button", { name: /Refresh/ }),
  ).not.toBeInTheDocument();
  for (const name of ["Create workspace", "Create workspace export"]) {
    expect(within(menu).getByRole("button", { name })).toBeVisible();
    expect(screen.getAllByRole("button", { name })).toHaveLength(1);
  }
  fireEvent.keyDown(options, { key: "Escape" });
  expect(options.closest("details")).not.toHaveAttribute("open");
  expect(options).toHaveFocus();
  fireEvent.click(screen.getByRole("button", { name: /Container images/ }));
  expect(
    within(actions).getByRole("button", {
      name: "Collect / retry available images",
    }),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /Repository files/ }));
  expect(
    within(actions).getByRole("button", {
      name: "Collect / retry repository files",
    }),
  ).toBeVisible();
  expect(
    within(actions).queryByRole("button", {
      name: "Collect / retry available images",
    }),
  ).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

it("refreshes active transfers and stops polling when they have been saved", async () => {
  vi.useFakeTimers();
  const running = {
    workspaceId: "AWS-poll",
    namespaces: ["shop"],
    stale: false,
    artifacts: [
      {
        artifactId: "copy",
        kind: "IMAGE",
        status: "PENDING_COLLECTION",
        source: { reference: "registry/shop:1" },
      },
    ],
    jobs: [
      { jobId: "job", artifactId: "copy", status: "RUNNING", attempts: 1 },
    ],
  };
  api.get
    .mockResolvedValueOnce({ data: { workspaces: [running] } })
    .mockResolvedValue({
      data: {
        workspaces: [
          {
            ...running,
            artifacts: [{ ...running.artifacts[0], status: "COLLECTED" }],
            jobs: [{ ...running.jobs[0], status: "SUCCEEDED" }],
          },
        ],
      },
    });
  const view = render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  try {
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: /Container images/ }));
    expect(screen.getByText("Copying image to S3")).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(screen.getByText("100% · Saved to S3")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Create workspace export" }),
    ).toBeEnabled();
    expect(api.get).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(api.get).toHaveBeenCalledTimes(2);
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("retries a failed progress refresh and reaches completion without a manual refresh", async () => {
  vi.useFakeTimers();
  const running = {
    workspaceId: "AWS-retry",
    namespaces: ["shop"],
    stale: false,
    artifacts: [
      { artifactId: "image", kind: "IMAGE", status: "PENDING_COLLECTION" },
    ],
    jobs: [
      { jobId: "copy", artifactId: "image", status: "RUNNING", attempts: 1 },
    ],
  };
  api.get
    .mockResolvedValueOnce({ data: { workspaces: [running] } })
    .mockRejectedValueOnce(new Error("temporary network failure"))
    .mockResolvedValue({
      data: {
        workspaces: [
          {
            ...running,
            artifacts: [{ ...running.artifacts[0], status: "COLLECTED" }],
            jobs: [{ ...running.jobs[0], status: "SUCCEEDED" }],
          },
        ],
      },
    });
  const view = render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  try {
    await act(async () => {});
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(
      screen.getByText(/Progress check unavailable. Retrying in 10 seconds/),
    ).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(api.get).toHaveBeenCalledTimes(3);
    expect(
      screen.queryByText(/Progress check unavailable/),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Create workspace export" }),
    ).toBeEnabled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(api.get).toHaveBeenCalledTimes(3);
    expect(api.post).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("automatically advances an already started source recovery in an older workspace", async () => {
  vi.useFakeTimers();
  const old = {
    workspaceId: "AWS-original",
    namespaces: ["shop"],
    stale: true,
    artifacts: [
      {
        artifactId: "definition",
        kind: "LIVE_DEFINITION",
        status: "RECOVERING",
        validation: {
          recovery: { jobId: "REC-original", status: "RECOVERING" },
        },
      },
    ],
  };
  const current = {
    workspaceId: "AWS-current",
    namespaces: ["shop"],
    stale: false,
    artifacts: [],
  };
  api.get
    .mockResolvedValueOnce({ data: { workspaces: [current, old] } })
    .mockResolvedValue({
      data: {
        workspaces: [
          current,
          {
            ...old,
            artifacts: [
              {
                ...old.artifacts[0],
                status: "COLLECTED",
                validation: {
                  recovery: {
                    jobId: "REC-original",
                    status: "PARTIAL_RECOVERY",
                  },
                },
              },
            ],
          },
        ],
      },
    });
  api.post.mockResolvedValue({
    data: { job: { jobId: "REC-original", status: "PARTIAL_RECOVERY" } },
  });
  const view = render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  try {
    await act(async () => {});
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/deployment-evidence",
      {
        version: 2,
        recovery: {
          operation: "POLL",
          workspaceId: "AWS-original",
          artifactId: "definition",
          jobId: "REC-original",
        },
      },
      expect.anything(),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(api.post).toHaveBeenCalledTimes(1);
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("keeps image progress updating when source polling fails and never starts a new recovery", async () => {
  vi.useFakeTimers();
  const workspace = {
    workspaceId: "AWS-independent-checks",
    namespaces: ["shop"],
    stale: false,
    artifacts: [
      {
        artifactId: "definition",
        kind: "LIVE_DEFINITION",
        status: "RECOVERING",
        validation: {
          recovery: { jobId: "REC-original", status: "RECOVERING" },
        },
      },
    ],
  };
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  api.post.mockRejectedValue(new Error("source temporarily unavailable"));
  const view = render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  try {
    await act(async () => {});
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(
      screen.getByText(
        /Source recovery check unavailable. Retrying in 10 seconds/,
      ),
    ).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(api.get).toHaveBeenCalledTimes(3);
    expect(screen.getByText(/Retrying in 20 seconds/)).toBeVisible();
    expect(
      api.post.mock.calls.every(
        (call) => call[1].recovery.operation === "POLL",
      ),
    ).toBe(true);
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("does not advance recovery for a read-only user", async () => {
  vi.useFakeTimers();
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-view",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            {
              artifactId: "definition",
              kind: "LIVE_DEFINITION",
              status: "RECOVERING",
              validation: {
                recovery: { jobId: "REC-view", status: "RECOVERING" },
              },
            },
          ],
        },
      ],
    },
  });
  const view = render(
    <ArtifactWorkspacePanel
      {...props}
      canEdit={false}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  try {
    await act(async () => {});
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(api.post).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("stops automatic polling when leaving collection and preserves the current artifact view", async () => {
  vi.useFakeTimers();
  api.get.mockResolvedValue({
    data: {
      workspaces: [
        {
          workspaceId: "AWS-hidden",
          namespaces: ["shop"],
          stale: false,
          artifacts: [
            { artifactId: "copy", kind: "IMAGE", status: "PENDING_COLLECTION" },
          ],
          jobs: [
            { jobId: "job", artifactId: "copy", status: "QUEUED", attempts: 0 },
          ],
        },
      ],
    },
  });
  const view = render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  try {
    await act(async () => {});
    view.rerender(
      <ArtifactWorkspacePanel
        {...props}
        namespaces={["shop"]}
        fixedScope
        guided
        active={false}
        stage="collect"
      />,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(api.get).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: /Container images/ }));
    expect(screen.getByText("Queued · Waiting for collector")).toBeVisible();
  } finally {
    view.unmount();
    vi.useRealTimers();
  }
});

it("keeps export loading and the download next to the fixed-scope action toolbar", async () => {
  api.get.mockResolvedValue({ data: { workspaces: [readyExportWorkspace()] } });
  let finish!: (result: unknown) => void;
  api.post.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  const controls = document.body;
  const button = await within(controls).findByRole("button", {
    name: "Create workspace export",
  });
  fireEvent.click(button);
  expect(within(controls).getByRole("status")).toHaveTextContent(
    "Checking stored object versions",
  );
  expect(
    within(controls).getByRole("button", {
      name: "Verifying files and creating export…",
    }),
  ).toBeDisabled();
  await act(async () => {
    finish({ data: exportedManifest });
  });
  expect(
    within(controls).getByRole("link", { name: "Download export manifest" }),
  ).toHaveAttribute("href", exportedManifest.downloadUrl);
  expect(within(controls).getByRole("status")).toHaveTextContent(
    "Export saved to S3",
  );
  expect(api.post).toHaveBeenCalledTimes(1);
});

it.each(["failure", "incomplete"])(
  "shows export %s at the fixed-scope toolbar without offering a download",
  async (mode) => {
    api.get.mockResolvedValue({
      data: { workspaces: [readyExportWorkspace()] },
    });
    if (mode === "failure") api.post.mockRejectedValueOnce(new Error("failed"));
    else api.post.mockResolvedValueOnce({ data: {} });
    render(
      <ArtifactWorkspacePanel
        {...props}
        namespaces={["shop"]}
        fixedScope
        guided
        active
        stage="collect"
      />,
    );
    const controls = document.body;
    fireEvent.click(
      await within(controls).findByRole("button", {
        name: "Create workspace export",
      }),
    );
    const alert = await within(controls).findByRole("alert");
    expect(alert).toHaveTextContent(
      mode === "failure" ? "Storage not configured" : "incomplete response",
    );
    expect(
      within(controls).queryByRole("link", {
        name: "Download export manifest",
      }),
    ).not.toBeInTheDocument();
  },
);

it("offers saved repository CronJobs in the filtered source recovery tab only within the same namespace", async () => {
  const workspace = historicalWorkspace();
  workspace.artifacts.push(
    {
      ...workspace.artifacts[1],
      artifactId: "unsaved",
      status: "PENDING_COLLECTION",
    },
    {
      artifactId: "other-namespace",
      kind: "REPOSITORY_DEFINITION",
      status: "COLLECTED",
      source: { filePath: "other/operations.yaml" },
      workloads: [
        {
          apiVersion: "batch/v1",
          kind: "CronJob",
          namespace: "other",
          name: "other-check",
        },
      ],
    },
  );
  api.get.mockResolvedValue({ data: { workspaces: [workspace] } });
  api.post.mockResolvedValue({ data: { workspace } });
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      fixedScope
      guided
      active
      stage="collect"
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Source recovery/ }),
  );
  fireEvent.click(screen.getByText("Review deleted Job run"));
  const selector = screen.getByLabelText("Saved parent CronJob");
  const options = within(selector).getAllByRole("option");
  expect(options).toHaveLength(2);
  expect(options[1]).toHaveTextContent("check · operations.yaml");
  const record = screen.getByRole("button", {
    name: "Record historical exclusion",
  });
  expect(record).toBeDisabled();
  fireEvent.change(selector, {
    target: {
      value: JSON.stringify({ artifactId: "definition", name: "check" }),
    },
  });
  expect(record).toBeDisabled();
  fireEvent.click(
    screen.getByLabelText(
      "I checked that this is a deleted historical run of the selected CronJob.",
    ),
  );
  fireEvent.click(record);
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      "/migrations/MIG-one/deployment-evidence",
      {
        version: 2,
        recovery: {
          operation: "EXCLUDE_HISTORICAL_JOB",
          workspaceId: "AWS-one",
          artifactId: "job",
          parentArtifactId: "definition",
          parentCronJobName: "check",
          confirmHistoricalRun: true,
        },
      },
      expect.anything(),
    ),
  );
});

function openCollectionPage(workspaces: unknown[], canEdit = true) {
  api.get.mockResolvedValue({ data: { workspaces } });
  const onExportCreated = vi.fn();
  render(
    <ArtifactWorkspacePanel
      {...props}
      namespaces={["shop"]}
      canEdit={canEdit}
      guided
      active
      fixedScope
      stage="collect"
      navigation={{
        back: <button>Back to matches</button>,
        next: <button>Continue to target</button>,
      }}
      onExportCreated={onExportCreated}
    />,
  );
  return onExportCreated;
}

it("reviews all saved inputs and historical exclusions before exporting the selected snapshot", async () => {
  const workspace = readyExportWorkspace();
  const commit = "c".repeat(40);
  const saved = openCollectionPage([
    {
      ...workspace,
      artifacts: workspace.artifacts.map((a) =>
        a.kind === "REPOSITORY_DEFINITION"
          ? { ...a, source: { commit, filePath: "shop.yaml" } }
          : a,
      ),
    },
  ]);
  const table = within(
    await screen.findByRole("table", { name: "Artifact collection summary" }),
  );
  expect(
    table.getByRole("row", { name: /Historical Job runs/ }),
  ).toHaveTextContent("Historical Job runs101Reviewed");
  expect(table.getByRole("row", { name: /All artifacts/ })).toHaveTextContent(
    "All artifacts321Resolved",
  );
  expect(screen.getByTitle(commit)).toHaveTextContent("cccccccc…cccc");
  fireEvent.change(screen.getByRole("combobox", { name: "Show" }), {
    target: { value: "images" },
  });
  expect(table.queryByRole("row", { name: /Repository files/ })).toBeNull();
  expect(table.getByRole("row", { name: /Container images/ })).toBeVisible();
  fireEvent.click(
    screen.getByRole("button", { name: "View saved files & exclusions" }),
  );
  expect(
    screen.getByRole("button", { name: "Saved / excluded (3)" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("shop.yaml")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "All categories" }),
  ).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(screen.getByRole("button", { name: "Back to overview" }));
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValue({ data: exportedManifest });
  fireEvent.click(screen.getByRole("button", { name: "Create export" }));
  expect(
    await screen.findByRole("link", { name: "Download export manifest" }),
  ).toBeVisible();
  expect(saved).toHaveBeenCalledWith("AWS-one", "EXP-one");
  expect(screen.getByText("Export saved")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Continue to target" }),
  ).toBeVisible();
});
it("keeps stale and incomplete snapshots out of export readiness and opens collection by category", async () => {
  const ready = readyExportWorkspace();
  openCollectionPage([
    { ...ready, stale: true, workspaceId: "previous" },
    {
      ...ready,
      artifacts: [
        ...ready.artifacts,
        {
          artifactId: "helm",
          kind: "HELM_RELEASE",
          status: "RECOVERY_REVIEW_REQUIRED",
        },
        {
          artifactId: "new",
          kind: "IMAGE",
          status: "PENDING_COLLECTION",
          source: { reference: "example/image:1" },
        },
      ],
    },
  ]);
  await screen.findByRole("table", { name: "Artifact collection summary" });
  expect(screen.getByText("Unresolved items").nextSibling).toHaveTextContent(
    "2",
  );
  expect(
    screen.getByRole("row", { name: /Source recovery/ }),
  ).toHaveTextContent("1 remaining");
  fireEvent.click(screen.getByRole("button", { name: "Images" }));
  expect(
    screen.getByRole("button", { name: "Collect / retry available images" }),
  ).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Back to overview" }));
  fireEvent.change(
    screen.getByRole("combobox", { name: "Workspace snapshot" }),
    { target: { value: "previous" } },
  );
  expect(screen.getByText("Older inventory")).toBeVisible();
  expect(screen.getByText("Export pending")).toBeVisible();
  expect(screen.getByText("Create export").closest("button")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});
it("shows queued jobs and retains read-only export restrictions", async () => {
  const ready = readyExportWorkspace();
  openCollectionPage(
    [
      { ...ready, jobs: [{ jobId: "one", status: "QUEUED", attempts: 0 }] },
      { ...ready, workspaceId: "idle" },
    ],
    false,
  );
  expect(await screen.findByText("In progress")).toBeVisible();
  expect(screen.queryByText("Export ready")).toBeNull();
  fireEvent.change(
    screen.getByRole("combobox", { name: "Workspace snapshot" }),
    { target: { value: "idle" } },
  );
  expect(screen.getByRole("button", { name: "Create export" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});
