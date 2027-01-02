import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, expect, it, vi } from "vitest";
import { apiClient } from "@/shared/api/client";
import { GovernedBootstrap } from "@/modules/environment-management/components/governed-bootstrap";

const requestId = "BRQ-" + "a".repeat(32);
const accountId = "123456789012";
const region = "ap-south-1";
const cert = {
  sha256: "a".repeat(64),
  planSha256: "b".repeat(64),
  planActor: "ce",
  expiresAt: "2099-01-01T00:00:00Z",
  resourceCount: 1,
  resources: [
    {
      address: "aws_iam_role.cluster",
      name: "NaviganEksClusterRole-example",
      action: "create",
    },
  ],
};

function mount(
  mode: "engineer" | "architect" = "engineer",
  reviewer = "pa",
  dedicatedEnvironment?: string,
  onVerified?: () => void,
) {
  return render(
    <QueryClientProvider
      client={
        new QueryClient({
          defaultOptions: {
            queries: { retry: false },
            mutations: { retry: false },
          },
        })
      }
    >
      <GovernedBootstrap
        requestId={requestId}
        mode={mode}
        accountId={accountId}
        region={region}
        kmsKeys={[{ keyArn: "arn:example:kms", aliasName: "alias/example" }]}
        requester="ce"
        reviewer={reviewer}
        dedicatedEnvironment={dedicatedEnvironment}
        onVerified={onVerified}
        fallback={<p>Legacy instructions</p>}
      />
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.restoreAllMocks());

it("does not show an execution action when previous ownership is unresolved", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
    },
  });
  const post = vi.spyOn(apiClient, "post");
  mount();
  expect(
    await screen.findByText("Previous account ownership needs reconciliation"),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Prepare bootstrap" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText("Legacy instructions")).not.toBeInTheDocument();
  post.mockClear();
  expect(post).not.toHaveBeenCalled();
});

it("binds browser confirmation to the exact authorization response", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: { enabled: true, status: "AWAITING_PLAN_AUTHORIZATION", version: 1 },
  });
  const post = vi
    .spyOn(apiClient, "post")
    .mockResolvedValueOnce({
      data: {
        phase: "PLAN",
        accountId,
        region,
        stackName: "test",
        template: "{}",
        templateSha256: "a".repeat(64),
        launchUrl:
          "https://ap-south-1.console.aws.amazon.com/cloudformation/home",
      },
    })
    .mockResolvedValue({
      data: { enabled: true, status: "READY_TO_PLAN", version: 2 },
    });
  mount();
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  expect(
    await screen.findByRole("link", { name: "Authorize in AWS console" }),
  ).toHaveAttribute("target", "_blank");
  const confirm = screen.getByRole("button", {
    name: "Confirm customer authorization",
  });
  expect(confirm).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(confirm);
  await waitFor(() =>
    expect(post).toHaveBeenLastCalledWith(
      expect.stringContaining("/execution"),
      {
        action: "confirm",
        version: 1,
        confirmed: true,
        templateSha256: "a".repeat(64),
      },
    ),
  );
});

it("requires an independent architect and a reason before certifying execution", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "PLAN_READY",
      version: 5,
      certificate: cert,
    },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: {
      enabled: true,
      status: "AWAITING_APPLY_AUTHORIZATION",
      version: 6,
    },
  });
  mount("architect");
  const button = await screen.findByRole("button", {
    name: "Approve certified plan",
  });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Execution decision reason"), {
    target: { value: "Reviewed exact plan" },
  });
  fireEvent.click(button);
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(expect.stringContaining("/execution"), {
      action: "decide",
      version: 5,
      approved: true,
      reason: "Reviewed exact plan",
      certificateSha256: cert.sha256,
    }),
  );
});

it("never offers self-approval or auto-execution", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "PLAN_READY",
      version: 5,
      certificate: cert,
    },
  });
  mount("architect", "ce");
  expect(
    await screen.findByText(
      "Awaiting an independent Platform Architect execution decision.",
    ),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Approve certified plan" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Execute approved plan" }),
  ).not.toBeInTheDocument();
});

const ownership = {
  previousOwnership: true,
  recordedDiscoveryRevocation: true,
  priorBootstrapRecord: false,
  stateRetirementVerified: false,
  status: "NOT_REQUESTED",
};

it("routes historical ownership to an independent review without a bootstrap action", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
      ownership,
    },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
      ownership: { ...ownership, status: "AWAITING_REVIEW" },
    },
  });
  mount();
  fireEvent.change(
    await screen.findByLabelText("Retirement evidence ticket (optional)"),
    { target: { value: "CHG-123" } },
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Request ownership review" }),
  );
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(expect.stringMatching(/\/execution$/), {
      action: "requestOwnershipReview",
      version: 2,
      evidenceReference: "CHG-123",
    }),
  );
  expect(
    screen.queryByRole("button", { name: "Prepare bootstrap" }),
  ).not.toBeInTheDocument();
});

it("allows an independent architect only to record an unresolved review finding", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
      ownership: {
        ...ownership,
        status: "AWAITING_REVIEW",
        reviewId: "123",
        actor: "ce",
      },
    },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
      ownership: { ...ownership, status: "REVIEW_RECORDED" },
    },
  });
  mount("architect");
  fireEvent.click(
    await screen.findByRole("button", { name: "Record review finding" }),
  );
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(expect.stringMatching(/\/execution$/), {
      action: "recordOwnershipReview",
      version: 2,
      reviewId: "123",
      outcome: "STATE_RETIREMENT_EVIDENCE_REQUIRED",
    }),
  );
  expect(
    screen.queryByRole("button", {
      name: /approve.*execution|prepare bootstrap/i,
    }),
  ).not.toBeInTheDocument();
});

it("allows only an independent architect to confirm platform-registered retirement", async () => {
  const data = {
    enabled: true,
    status: "NOT_STARTED",
    requestVersion: 2,
    blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
    ownership: {
      ...ownership,
      status: "AWAITING_REVIEW",
      reviewId: "123",
      actor: "ce",
      custodianActor: "custodian",
      registeredEvidenceSha256: "a".repeat(64),
      receiptSha256: "b".repeat(64),
      kmsKeyArn: "arn:example:kms",
    },
  };
  vi.spyOn(apiClient, "get").mockResolvedValue({ data });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data });
  mount("architect");
  fireEvent.click(
    await screen.findByRole("button", { name: "Confirm verified retirement" }),
  );
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(expect.stringMatching(/\/execution$/), {
      action: "confirmOwnershipRetirement",
      version: 2,
      reviewId: "123",
      evidenceSha256: "a".repeat(64),
    }),
  );
});

it("does not let the state custodian confirm their own retirement evidence", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      blocker: "OWNERSHIP_RECONCILIATION_REQUIRED",
      ownership: {
        ...ownership,
        status: "AWAITING_REVIEW",
        reviewId: "123",
        actor: "ce",
        custodianActor: "pa",
        registeredEvidenceSha256: "a".repeat(64),
      },
    },
  });
  mount("architect");
  expect(
    await screen.findByText(/state custodian cannot approve/),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Confirm verified retirement" }),
  ).not.toBeInTheDocument();
});

it("recovers an expired plan using the existing customer stack, without an apply action", async () => {
  const recovered = {
    enabled: true,
    status: "AWAITING_PLAN_AUTHORIZATION",
    version: 5,
    planGeneration: 2,
  };
  vi.spyOn(apiClient, "get")
    .mockResolvedValueOnce({
      data: {
        enabled: true,
        status: "PLAN_RUNNING",
        version: 4,
        planGeneration: 1,
      },
    })
    .mockResolvedValue({ data: recovered });
  const post = vi
    .spyOn(apiClient, "post")
    .mockResolvedValueOnce({ data: recovered })
    .mockResolvedValueOnce({
      data: {
        phase: "PLAN",
        accountId,
        region,
        stackName: "NaviganBootstrapPlan-existing",
        template: "{}",
        templateSha256: "d".repeat(64),
        stackUpdateRequired: true,
        launchUrl:
          "https://ap-south-1.console.aws.amazon.com/cloudformation/home",
      },
    });
  mount();
  fireEvent.click(
    await screen.findByRole("button", { name: "Refresh execution status" }),
  );
  expect(await screen.findByText(/Previous plan expired/)).toBeVisible();
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  expect(
    await screen.findByRole("button", {
      name: "Download authorization template",
    }),
  ).toBeVisible();
  expect(screen.getByText(/UPDATE_COMPLETE/)).toBeVisible();
  expect(screen.getByText(/NaviganBootstrapPlan-existing/)).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "Authorize in AWS console" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Execute approved plan" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Confirm customer authorization" }),
  ).toBeDisabled();
  expect(post).toHaveBeenCalledTimes(2);
});

it("dedicated preparation uses the approved environment and needs no existing key", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "NOT_STARTED",
      requestVersion: 2,
      dedicatedEnvironment: "Dev3",
    },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: {
      enabled: true,
      status: "AWAITING_PLAN_AUTHORIZATION",
      version: 1,
      dedicatedEnvironment: "Dev3",
    },
  });
  mount("engineer", "pa", "Dev3");
  const prepare = await screen.findByRole("button", {
    name: "Prepare planning access",
  });
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(prepare);
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(expect.stringContaining("/execution"), {
      action: "initializeDedicated",
      version: 2,
    }),
  );
});
it("keeps certified dedicated plans review-only", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "PLAN_READY",
      version: 5,
      certificate: cert,
      dedicatedEnvironment: "Dev3",
    },
  });
  mount("architect", "pa", "Dev3");
  expect(await screen.findByText(/Review only/)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Approve certified plan" }),
  ).toBeNull();
});

it("rejects a mismatched execution phase for a dedicated request", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      enabled: true,
      status: "READY_TO_APPLY",
      version: 7,
      dedicatedEnvironment: "Dev3",
    },
  });
  mount("engineer", "pa", "Dev3");
  expect(
    await screen.findByText(/Dedicated requests only support planning/),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Execute approved plan" }),
  ).toBeNull();
});

const expiredShared = {
  enabled: true,
  status: "AWAITING_APPLY_AUTHORIZATION",
  version: 10,
  planGeneration: 2,
  certificate: { ...cert, expiresAt: "2025-01-01T00:00:00Z", resourceCount: 8 },
};
const pending = {
  ...expiredShared,
  freshPlanReview: {
    status: "FRESH_PLAN_REQUESTED",
    reviewId: "43",
    canRequest: false,
  },
};

it("checks AWS for an expired shared plan only on explicit request", async () => {
  vi.spyOn(apiClient, "get")
    .mockResolvedValueOnce({
      data: {
        ...expiredShared,
        freshPlanReview: {
          status: "AVAILABLE",
          reviewId: "0",
          canRequest: true,
        },
      },
    })
    .mockResolvedValue({ data: pending });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: pending });
  mount();
  const request = await screen.findByRole("button", {
    name: "Request fresh plan",
  });
  expect(post).not.toHaveBeenCalled();
  expect(
    screen.queryByText("Open customer authorization"),
  ).not.toBeInTheDocument();
  fireEvent.click(request);
  expect(
    await screen.findByText(/waiting for an independent platform architect/i),
  ).toBeVisible();
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith(expect.stringContaining(requestId), {
    action: "requestFreshPlan",
    version: 10,
    certificateSha256: cert.sha256,
    reviewId: "0",
  });
  expect(screen.queryByText("Request fresh plan")).not.toBeInTheDocument();
});

it("binds independent approval to the expired certificate and review, with no dispatch", async () => {
  const renewed = {
    enabled: true,
    status: "AWAITING_PLAN_AUTHORIZATION",
    version: 11,
    planGeneration: 3,
  };
  vi.spyOn(apiClient, "get")
    .mockResolvedValueOnce({ data: pending })
    .mockResolvedValue({ data: renewed });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: renewed });
  mount("architect");
  const approve = await screen.findByRole("button", {
    name: "Approve planning only",
  });
  expect(approve).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Review reason"), {
    target: { value: "Checked scope" },
  });
  fireEvent.click(approve);
  await screen.findByText(/Waiting for customer administrator/);
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith(expect.stringContaining(requestId), {
    action: "reviewFreshPlan",
    version: 10,
    certificateSha256: cert.sha256,
    reviewId: "43",
    reason: "Checked scope",
    approved: true,
  });
});

it("keeps the recovery action hidden for self-review and ineligible expired requests", async () => {
  vi.spyOn(apiClient, "get")
    .mockResolvedValueOnce({ data: pending })
    .mockResolvedValue({ data: expiredShared });
  const post = vi.spyOn(apiClient, "post");
  mount("architect", "ce");
  await screen.findByText(/waiting for an independent platform architect/i);
  expect(screen.queryByText("Approve planning only")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Refresh plan status" }));
  await screen.findByText(/earlier execution/);
  expect(screen.queryByText("Request fresh plan")).not.toBeInTheDocument();
  expect(
    screen.queryByText("Open customer authorization"),
  ).not.toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
});

const executable = {
  enabled: true,
  dedicatedEnvironment: "Retail",
  dedicatedApply: true,
  status: "READY_TO_APPLY",
  version: 7,
  certificate: cert,
};

it("requires a deliberate confirmation of the certified dedicated apply", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({ data: executable });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: { ...executable, status: "APPLY_RUNNING", version: 9 },
  });
  mount("engineer", "pa", "Retail");
  const apply = await screen.findByRole("button", {
    name: "Apply approved Terraform plan",
  });
  expect(apply).toBeDisabled();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText(/I confirm the account/));
  fireEvent.click(apply);
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(expect.stringContaining("/execution"), {
      action: "start",
      version: 7,
    }),
  );
  expect(post).toHaveBeenCalledTimes(1);
});

it("blocks expired dedicated Apply even when AWS access was confirmed", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      ...executable,
      certificate: { ...cert, expiresAt: "2021-01-01T00:00:00Z" },
    },
  });
  mount("engineer", "pa", "Retail");
  expect(await screen.findByText(/This certificate has expired/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /Apply approved/ })).toBeNull();
});

it("automatically verifies a finished dedicated run once and requests fresh discovery", async () => {
  const verified = vi.fn();
  const complete = { ...executable, status: "COMPLETED", version: 11 };
  vi.spyOn(apiClient, "get")
    .mockResolvedValueOnce({
      data: { ...executable, status: "VERIFY_REQUIRED", version: 10 },
    })
    .mockResolvedValue({ data: complete });
  const post = vi
    .spyOn(apiClient, "post")
    .mockResolvedValue({ data: complete });
  mount("engineer", "pa", "Retail", verified);
  await waitFor(() => expect(verified).toHaveBeenCalledTimes(1));
  expect(post).toHaveBeenCalledWith(expect.stringContaining("/execution"), {
    action: "verify",
    version: 10,
  });
  expect(post).toHaveBeenCalledTimes(1);
});

it("offers a manual verification retry after AWS lag without repeating Apply", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: { ...executable, status: "VERIFY_REQUIRED", version: 10 },
  });
  const post = vi
    .spyOn(apiClient, "post")
    .mockRejectedValue(new Error("Not yet visible"));
  mount("engineer", "pa", "Retail");
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Verify AWS prerequisites" }),
    ).toBeEnabled(),
  );
  expect(post).toHaveBeenCalledWith(expect.stringContaining("/execution"), {
    action: "verify",
    version: 10,
  });
  expect(screen.queryByRole("button", { name: /Apply approved/ })).toBeNull();
});

const dedicatedPlanning = {
  enabled: true,
  version: 1,
  status: "AWAITING_PLAN_AUTHORIZATION",
  dedicatedApply: true,
  dedicatedEnvironment: "Dev3",
};
const planningWindow = {
  startBefore: "2099-01-01T00:00:00Z",
  expiresAt: "2099-01-01T00:10:00Z",
};
const planTemplate = {
  phase: "PLAN",
  accountId,
  region,
  stackName: "NaviganBootstrapPlan-" + requestId.slice(4),
  template: "{}",
  templateSha256: "d".repeat(64),
  planningWindow,
};
const signedTemplate =
  "https://private-templates.s3.ap-south-1.amazonaws.com/bootstrap/authorization/" +
  accountId +
  "/BBL-" +
  "b".repeat(32) +
  "/plan/" +
  planTemplate.templateSha256 +
  ".json?versionId=version-1&X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Expires=600&X-Amz-Signature=" +
  "a".repeat(64) +
  "&X-Amz-Security-Token=dummy";
function consoleLink(inner: string) {
  return (
    "https://ap-south-1.console.aws.amazon.com/cloudformation/home?region=ap-south-1#/stacks/create/review?" +
    new URLSearchParams({
      templateURL: inner,
      stackName: planTemplate.stackName,
    })
  );
}
const launchUrl = consoleLink(signedTemplate);

it("only prepares a link on request and reopens the same grant without confirming it", async () => {
  const now = Date.now();
  const clock = vi.spyOn(Date, "now").mockReturnValue(now);
  vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: { ...planTemplate, launchUrl, expiresInSeconds: 600 },
  });
  const oldClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  try {
    mount("engineer", "pa", "Dev3");
    expect(
      await screen.findByText(/only when the administrator is ready/),
    ).toBeVisible();
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("button", { name: "Open customer authorization" }),
    );
    const link = await screen.findByRole("link", {
      name: "Authorize in AWS console",
    });
    expect(link).toHaveAttribute("href", launchUrl);
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    fireEvent.click(
      screen.getByRole("button", { name: "Copy authorization link" }),
    );
    expect(await screen.findByText(/Private link copied/)).toBeVisible();
    expect(writeText).toHaveBeenCalledWith(launchUrl);
    expect(screen.getByText(/Start planning before/)).toBeVisible();
    fireEvent.click(screen.getByRole("checkbox"));
    clock.mockReturnValue(now + 601000);
    fireEvent(window, new Event("focus"));
    expect(
      screen.queryByRole("link", { name: "Authorize in AWS console" }),
    ).toBeNull();
    expect(screen.queryByText(/Private link copied/)).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    fireEvent.click(
      screen.getByRole("button", { name: "Refresh authorization link" }),
    );
    await screen.findByRole("link", { name: "Authorize in AWS console" });
    expect(
      screen.getByRole("button", { name: "Confirm customer authorization" }),
    ).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(2);
    for (const args of post.mock.calls)
      expect(args).toEqual([
        expect.stringContaining(requestId),
        { action: "authorization", version: 1 },
      ]);
  } finally {
    clock.mockRestore();
    if (oldClipboard)
      Object.defineProperty(navigator, "clipboard", oldClipboard);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});

it.each([
  undefined,
  launchUrl.replace(planTemplate.stackName, "AnotherRequest"),
  "https://example.invalid/cloudformation/home",
])(
  "provides administrator upload instructions if quick create is missing or mismatched (%#)",
  async (candidate) => {
    vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
    const post = vi.spyOn(apiClient, "post").mockResolvedValue({
      data: { ...planTemplate, launchUrl: candidate, expiresInSeconds: 600 },
    });
    mount("engineer", "pa", "Dev3");
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Open customer authorization",
      }),
    );
    expect(await screen.findByText(planTemplate.stackName)).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Open CloudFormation" }),
    ).toHaveAttribute(
      "href",
      expect.stringContaining("ap-south-1.console.aws.amazon.com"),
    );
    expect(
      screen.queryByRole("button", { name: "Copy authorization link" }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "Confirm customer authorization" }),
    ).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
  },
);

it.each(["AWAITING_PLAN_AUTHORIZATION", "READY_TO_PLAN"])(
  "resumes %s from a saved draft without renewing or dispatching after cutoff",
  async (status) => {
    const clock = vi
      .spyOn(Date, "now")
      .mockReturnValue(Date.parse(planningWindow.startBefore));
    try {
      vi.spyOn(apiClient, "get").mockResolvedValue({
        data: { ...dedicatedPlanning, status, planningWindow },
      });
      const post = vi.spyOn(apiClient, "post");
      mount("engineer", "pa", "Dev3");
      expect(
        await screen.findByText("Too little time to start planning"),
      ).toBeVisible();
      expect(screen.queryByRole("checkbox")).toBeNull();
      clock.mockReturnValue(Date.parse(planningWindow.expiresAt));
      fireEvent(window, new Event("focus"));
      expect(await screen.findByText("Planning access expired")).toBeVisible();
      expect(
        screen.getByText(/Keep this draft.*Platform Architect/),
      ).toBeVisible();
      expect(
        screen.queryByRole("button", {
          name: /Open customer authorization|Generate.*plan|Confirm customer authorization/i,
        }),
      ).toBeNull();
      expect(post).not.toHaveBeenCalled();
    } finally {
      clock.mockRestore();
    }
  },
);

it("shows a visible result for every retry and keeps the existing approval and template", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
  const failure = { data: { ...planTemplate, launchStatus: "SIGNING_FAILED" } };
  let finish!: () => void;
  const post = vi
    .spyOn(apiClient, "post")
    .mockResolvedValueOnce(failure)
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = () => resolve(failure);
        }),
    )
    .mockResolvedValueOnce(failure)
    .mockResolvedValueOnce({
      data: {
        ...planTemplate,
        launchStatus: "READY",
        launchUrl,
        expiresInSeconds: 600,
      },
    });
  mount("engineer", "pa", "Dev3");
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  expect(await screen.findByText(/could not sign/)).toBeVisible();
  expect(screen.getByText("Download authorization template")).not.toBeVisible();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "Retry quick launch" }));
  expect(await screen.findByText(/Preparing a private AWS link/)).toBeVisible();
  expect(screen.queryByRole("checkbox")).toBeNull();
  finish();
  expect(await screen.findByText(/Retry 1 did not/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Retry quick launch" }));
  expect(await screen.findByText(/Retry 2 did not/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Retry quick launch" }));
  expect(
    await screen.findByRole("link", { name: "Authorize in AWS console" }),
  ).toHaveAttribute("href", launchUrl);
  expect(screen.getByText(/New link ready/)).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Confirm customer authorization" }),
  ).toBeDisabled();
  expect(post).toHaveBeenCalledTimes(4);
  for (const args of post.mock.calls)
    expect(args).toEqual([
      expect.stringContaining(requestId),
      { action: "authorization", version: 1 },
    ]);
});

it.each([1025, 5120])(
  "provides a review link for a verified extended template URL of length %i",
  async (length) => {
    const extended = consoleLink(signedTemplate.padEnd(length, "t"));
    vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
    const post = vi.spyOn(apiClient, "post").mockResolvedValue({
      data: {
        ...planTemplate,
        launchStatus: "EXTENDED_URL",
        launchUrl: extended,
        expiresInSeconds: 600,
      },
    });
    mount("engineer", "pa", "Dev3");
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Open customer authorization",
      }),
    );
    expect(
      await screen.findByRole("link", { name: "Authorize in AWS console" }),
    ).toHaveAttribute("href", extended);
    expect(screen.getByText(/longer than/)).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Copy authorization link" }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Confirm customer authorization" }),
    ).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
  },
);

it.each([
  ["PUBLISH_FAILED", /could not store/],
  ["VERIFICATION_FAILED", /could not verify the stored/],
  ["URL_TOO_LONG", /exceeds the AWS/],
] as const)("gives a safe message for %s", async (launchStatus, message) => {
  vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
  vi.spyOn(apiClient, "post").mockResolvedValue({
    data: { ...planTemplate, launchStatus, detail: "private SDK detail" },
  });
  mount("engineer", "pa", "Dev3");
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText(/private SDK detail/)).toBeNull();
  expect(
    screen.queryByRole("link", { name: "Authorize in AWS console" }),
  ).toBeNull();
  expect(
    screen.getByRole("button", { name: "Confirm customer authorization" }),
  ).toBeDisabled();
  if (launchStatus === "URL_TOO_LONG")
    expect(
      screen.queryByRole("button", { name: "Retry quick launch" }),
    ).toBeNull();
});

it.each([
  signedTemplate.replace(accountId, "111111111111"),
  signedTemplate.replace(planTemplate.templateSha256, "c".repeat(64)),
  signedTemplate.replace(
    "private-templates.s3.ap-south-1.amazonaws.com",
    "example.invalid",
  ),
  signedTemplate + "&versionId=other",
  signedTemplate.replace("version-1", "null"),
  signedTemplate.replace("/plan/", "/apply/"),
  signedTemplate.padEnd(5121, "t"),
])("hides mismatched or unsafe signed template links (%#)", async (inner) => {
  vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
  vi.spyOn(apiClient, "post").mockResolvedValue({
    data: {
      ...planTemplate,
      launchUrl: consoleLink(inner),
      launchStatus: inner.length > 1024 ? "EXTENDED_URL" : "READY",
      expiresInSeconds: 600,
    },
  });
  mount("engineer", "pa", "Dev3");
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  expect(
    await screen.findByText(/could not verify the AWS link/),
  ).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "Authorize in AWS console" }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Copy authorization link" }),
  ).toBeNull();
});

it("explains a mismatched retry without keeping stale confirmation", async () => {
  vi.spyOn(apiClient, "get").mockResolvedValue({ data: dedicatedPlanning });
  vi.spyOn(apiClient, "post")
    .mockResolvedValueOnce({ data: planTemplate })
    .mockResolvedValueOnce({ data: { ...planTemplate, stackName: "another" } });
  mount("engineer", "pa", "Dev3");
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "Retry quick launch" }));
  expect(
    await screen.findByText(/Authorization details changed/),
  ).toBeVisible();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

const applyStack = "NaviganBootstrapApply-" + requestId.slice(4);
const applySource = signedTemplate.replace("/plan/", "/apply/");

async function openApplyAuthorization(inner: string, stackName = applyStack) {
  const launchUrl = consoleLink(inner).replace(
    planTemplate.stackName,
    stackName,
  );
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: { ...executable, status: "AWAITING_APPLY_AUTHORIZATION" },
  });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({
    data: {
      accountId,
      region,
      phase: "APPLY",
      stackName,
      template: "{}",
      templateSha256: planTemplate.templateSha256,
      launchUrl,
      expiresInSeconds: 600,
      launchStatus: inner.length > 1024 ? "EXTENDED_URL" : "READY",
    },
  });
  mount("engineer", "pa", "Retail");
  fireEvent.click(
    await screen.findByRole("button", { name: "Open customer authorization" }),
  );
  return { post, launchUrl };
}

it.each([1024, 1025, 5120])(
  "offers a verified dedicated Apply link of length %i without confirming or starting",
  async (size) => {
    const { post, launchUrl } = await openApplyAuthorization(
      applySource.padEnd(size, "p"),
    );
    const link = await screen.findByRole("link", {
      name: "Authorize in AWS console",
    });
    expect(link).toHaveAttribute("href", launchUrl);
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(
      screen.getByRole("button", { name: "Copy authorization link" }),
    ).toBeVisible();
    expect(!!screen.queryByText(/longer than/)).toBe(size > 1024);
    expect(
      screen.getByText(
        /the Apply role and any required permissions boundaries/,
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Confirm customer authorization" }),
    ).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1]).toEqual({
      action: "authorization",
      version: 7,
    });
  },
);

it.each([
  signedTemplate,
  applySource.replace(accountId, "999999999999"),
  applySource.replace(planTemplate.templateSha256, "c".repeat(64)),
  applySource.replace("version-1", "null"),
  applySource + "&versionId=another",
  applySource.padEnd(5121, "x"),
])("refuses an invalid dedicated Apply link (%#)", async (inner) => {
  await openApplyAuthorization(inner);
  expect(
    await screen.findByText(/could not verify the AWS link/),
  ).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "Authorize in AWS console" }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Copy authorization link" }),
  ).toBeNull();
});

it("rejects a dedicated Apply response for a different stack even if the link matches it", async () => {
  await openApplyAuthorization(applySource, planTemplate.stackName);
  expect(
    await screen.findByText(/Authorization details changed/),
  ).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "Authorize in AWS console" }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Confirm customer authorization" }),
  ).toBeNull();
});
