import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CustomerCloudAccounts } from "@/modules/customer-management/components/customer-cloud-accounts";
import { cloudConnections } from "@/modules/environment-management/services/cloud-connections";
import { ApiError } from "@/shared/api/client";

vi.mock(
  "@/modules/environment-management/services/cloud-connections",
  async (importOriginal) => ({
    ...(await importOriginal<
      typeof import("@/modules/environment-management/services/cloud-connections")
    >()),
    awsRegions: ["ap-south-1", "eu-west-1"],
    cloudConnections: {
      list: vi.fn(),
      inventory: vi.fn(),
      create: vi.fn(),
      verify: vi.fn(),
      offboard: vi.fn(),
    },
  }),
);

const customerId = "CUS-demo";
const connection = {
  connectionId: "CAC-" + "a".repeat(32),
  customerId,
  cloudProvider: "AWS" as const,
  accountId: "123456789012",
  roleArn: "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
  defaultRegion: "ap-south-1",
  status: "VERIFIED" as const,
  verifiedAt: "2026-12-28T00:00:00Z",
};

function mount(canEngineer = true, canArchitect = false) {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <CustomerCloudAccounts
        customerId={customerId}
        canEngineer={canEngineer}
        canArchitect={canArchitect}
      />
    </QueryClientProvider>,
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(cloudConnections.inventory).mockResolvedValue({
    items: [],
    legacyCandidates: [],
  });
});

describe("customer-level cloud registration", () => {
  it("prepares guided setup with no pasted ARN, External ID or access keys", async () => {
    vi.mocked(cloudConnections.create).mockResolvedValue({
      ...connection,
      status: "PENDING",
      verifiedAt: null,
      setup: {
        discoveryExternalId: "generated-private-fixture-id",
        naviganDiscoveryPrincipalArn:
          "arn:aws:iam::111111111111:role/Discovery",
      },
    });
    mount();
    await screen.findByText("No cloud accounts connected");
    fireEvent.click(
      screen.getByRole("button", { name: "Connect AWS account" }),
    );
    expect(
      screen.queryByLabelText(/Authorized discovery External ID/),
    ).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("AWS account ID"), {
      target: { value: connection.accountId },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Prepare customer setup" }),
    );
    await screen.findByRole("heading", { name: "Authorize discovery access" });
    expect(cloudConnections.create).toHaveBeenCalledWith({
      customerId,
      accountId: connection.accountId,
      region: "ap-south-1",
      mode: "GUIDED",
    });
    expect(
      screen.getByRole("link", { name: "Guided AWS setup" }),
    ).toHaveAttribute(
      "href",
      "/downloads/navigan-aws-account-setup-v1.0.2.zip",
    );
    expect(
      screen.queryByText("generated-private-fixture-id"),
    ).not.toBeInTheDocument();
    vi.mocked(cloudConnections.verify).mockResolvedValue(connection);
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [connection],
      legacyCandidates: [],
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify connection" }));
    await screen.findByText("Connected");
    expect(cloudConnections.verify).toHaveBeenCalledWith(
      customerId,
      connection.connectionId,
    );
  });
  it("adopts existing role with the original authorized discovery ID once", async () => {
    vi.mocked(cloudConnections.create).mockResolvedValue(connection);
    mount();
    await screen.findByText("No cloud accounts connected");
    fireEvent.click(
      screen.getByRole("button", { name: "Connect AWS account" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: /Adopt existing connection/ }),
    );
    fireEvent.change(screen.getByLabelText("AWS account ID"), {
      target: { value: connection.accountId },
    });
    const input = screen.getByLabelText(/Authorized discovery External ID/);
    expect(input).toHaveAttribute("type", "password");
    fireEvent.change(input, {
      target: { value: "original-authorized-fixture" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify and connect" }));
    await screen.findByText(
      "AWS account verified and available to new environments.",
    );
    expect(cloudConnections.create).toHaveBeenCalledWith({
      customerId,
      accountId: connection.accountId,
      region: "ap-south-1",
      mode: "ADOPT",
      externalId: "original-authorized-fixture",
    });
    expect(
      screen.queryByLabelText(/Authorized discovery External ID/),
    ).not.toBeInTheDocument();
  });

  it("adopts a pending registration in place without generating new setup inputs", async () => {
    const pending = {
      ...connection,
      status: "PENDING" as const,
      verifiedAt: null,
      defaultRegion: "eu-west-1",
    };
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [pending],
      legacyCandidates: [],
    });
    mount();
    fireEvent.click(
      await screen.findByRole("button", { name: "Adopt existing connection" }),
    );
    expect(
      screen.getByRole("heading", { name: "Adopt existing connection" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("AWS account ID")).toHaveValue(
      pending.accountId,
    );
    expect(screen.getByLabelText("AWS account ID")).toBeDisabled();
    expect(screen.getByLabelText("Default region")).toHaveValue(
      pending.defaultRegion,
    );
    expect(screen.getByLabelText("Default region")).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "New AWS connection" }),
    ).not.toBeInTheDocument();
    const submit = screen.getByRole("button", { name: "Verify and connect" });
    expect(submit).toBeDisabled();
    const input = screen.getByLabelText(/Authorized discovery External ID/);
    expect(input).toHaveAttribute("type", "password");
    fireEvent.change(input, {
      target: { value: "original-authorized-fixture" },
    });
    const adopted = { ...connection, defaultRegion: pending.defaultRegion };
    vi.mocked(cloudConnections.create).mockResolvedValue(adopted);
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [adopted],
      legacyCandidates: [],
    });
    fireEvent.click(submit);
    await screen.findByText("Connected");
    expect(cloudConnections.create).toHaveBeenCalledTimes(1);
    expect(cloudConnections.create).toHaveBeenCalledWith({
      customerId,
      accountId: pending.accountId,
      region: pending.defaultRegion,
      mode: "ADOPT",
      externalId: "original-authorized-fixture",
    });
    expect(cloudConnections.verify).not.toHaveBeenCalled();
    expect(
      screen.queryByLabelText(/Authorized discovery External ID/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("original-authorized-fixture"),
    ).not.toBeInTheDocument();
  });

  it("keeps an unsuccessful pending adoption pending and clears its input", async () => {
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [{ ...connection, status: "PENDING", verifiedAt: null }],
      legacyCandidates: [],
    });
    vi.mocked(cloudConnections.create).mockRejectedValue(
      new Error("fixture denial"),
    );
    mount();
    fireEvent.click(
      await screen.findByRole("button", { name: "Adopt existing connection" }),
    );
    const input = screen.getByLabelText(/Authorized discovery External ID/);
    fireEvent.change(input, { target: { value: "incorrect-fixture-id" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify and connect" }));
    await screen.findByText(
      "An unexpected response was received. Please try again.",
    );
    expect(input).toHaveValue("");
    expect(screen.getByText("Awaiting authorization")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Verify and connect" }),
    ).toBeDisabled();
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
    expect(cloudConnections.verify).not.toHaveBeenCalled();
  });

  it("does not expose pending adoption actions for an architect-only viewer", async () => {
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [{ ...connection, status: "PENDING", verifiedAt: null }],
      legacyCandidates: [],
    });
    mount(false, true);
    await screen.findByText("Awaiting authorization");
    expect(
      screen.queryByRole("button", { name: "Adopt existing connection" }),
    ).not.toBeInTheDocument();
  });
});

describe("non-destructive offboarding", () => {
  const plan = {
    environments: [
      { id: "ENV-demo", name: "Keystone DMO", status: "ACTIVE", version: 2 },
    ],
    clusters: [
      {
        id: "CLU-demo",
        name: "keystone-dmo-eks",
        status: "ACTIVE",
        version: 4,
      },
    ],
    blockers: [],
    digest: "a".repeat(64),
  };
  it("reviews exact relationships and requests offboarding without delete actions", async () => {
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [connection],
      legacyCandidates: [],
    });
    vi.mocked(cloudConnections.offboard).mockResolvedValue({
      connection,
      plan,
    });
    mount();
    fireEvent.click(
      await screen.findByRole("button", { name: "Offboard account" }),
    );
    await screen.findByText("keystone-dmo-eks");
    expect(screen.getByText("Keystone DMO")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Request offboarding" }),
    ).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: /delete cluster/i }),
    ).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Reason for offboarding"), {
      target: { value: "Customer handover" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Request offboarding" }),
    );
    await screen.findByText(
      "Offboarding request submitted for independent approval.",
    );
    expect(cloudConnections.offboard).toHaveBeenLastCalledWith(
      customerId,
      connection.connectionId,
      {
        action: "REQUEST",
        planDigest: plan.digest,
        reason: "Customer handover",
      },
    );
  });
  it("blocks request while an operation is unresolved", async () => {
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [connection],
      legacyCandidates: [],
    });
    vi.mocked(cloudConnections.offboard).mockResolvedValue({
      connection,
      plan: { ...plan, blockers: ["Upgrade is executing"] },
    });
    mount();
    fireEvent.click(
      await screen.findByRole("button", { name: "Offboard account" }),
    );
    await screen.findByText("Upgrade is executing");
    fireEvent.change(screen.getByLabelText("Reason for offboarding"), {
      target: { value: "Handover" },
    });
    expect(
      screen.getByRole("button", { name: "Request offboarding" }),
    ).toBeDisabled();
  });
  it("gives architect independent approval and explicit revocation confirmation", async () => {
    const requested = {
      ...connection,
      status: "OFFBOARD_REQUESTED" as const,
      offboarding: { plan, requestedBy: "maker", reason: "Customer handover" },
    };
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [requested],
      legacyCandidates: [],
    });
    vi.mocked(cloudConnections.offboard).mockResolvedValue({
      connection: { ...requested, status: "OFFBOARDING" },
    });
    mount(false, true);
    expect(
      screen.queryByRole("button", { name: "Connect AWS account" }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      await screen.findByRole("button", { name: "Review offboarding" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Approve and relinquish management" }),
    );
    await screen.findByText(/Management relationships relinquished/);
    expect(cloudConnections.offboard).toHaveBeenLastCalledWith(
      customerId,
      connection.connectionId,
      { action: "APPROVE", planDigest: plan.digest },
    );
  });
});

it("surfaces an existing approved account and preselects authorized adoption", async () => {
  vi.mocked(cloudConnections.inventory).mockResolvedValue({
    items: [],
    legacyCandidates: [
      {
        customerId,
        accountId: connection.accountId,
        cloudProvider: "AWS",
        defaultRegion: "ap-south-1",
        regions: ["ap-south-1"],
        environmentCount: 1,
      },
    ],
  });
  mount();
  await screen.findByText("Existing · verification required");
  expect(
    screen.queryByText("No cloud accounts connected"),
  ).not.toBeInTheDocument();
  expect(cloudConnections.create).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "Verify existing connection" }),
  );
  expect(screen.getByLabelText("AWS account ID")).toHaveValue(
    connection.accountId,
  );
  expect(
    screen.getByLabelText(/Authorized discovery External ID/),
  ).toHaveAttribute("type", "password");
  expect(
    screen.getByRole("button", { name: "Verify and connect" }),
  ).toBeDisabled();
});

it("requires explicit acknowledgement for a detected Free Plan before retrying verification", async () => {
  vi.mocked(cloudConnections.inventory).mockResolvedValue({
    items: [{ ...connection, status: "PENDING", verifiedAt: null }],
    legacyCandidates: [],
  });
  const plan = {
    type: "FREE",
    status: "ACTIVE",
    observedAt: "2026-12-28T00:00:00Z",
  } as const;
  vi.mocked(cloudConnections.verify)
    .mockRejectedValueOnce(
      new ApiError(
        "Free plan acknowledgement required",
        409,
        "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED",
        undefined,
        { accountPlan: plan },
      ),
    )
    .mockResolvedValueOnce({ ...connection, accountPlan: plan });
  mount();
  fireEvent.click(
    await screen.findByRole("button", { name: "Verify connection" }),
  );
  expect(
    await screen.findByRole("heading", {
      name: "Confirm AWS Free Plan restrictions",
    }),
  ).toBeInTheDocument();
  expect(cloudConnections.verify).toHaveBeenCalledTimes(1);
  fireEvent.click(
    screen.getByRole("button", { name: "Acknowledge and continue" }),
  );
  expect(
    await screen.findByText(
      "AWS account verified. You can reuse it in any authorized environment.",
    ),
  ).toBeInTheDocument();
  expect(cloudConnections.verify).toHaveBeenLastCalledWith(
    customerId,
    connection.connectionId,
    true,
  );
});

describe("completed account re-onboarding", () => {
  const archived = { ...connection, status: "OFFBOARDED" as const };
  it("offers fresh guided authorization and preserves the historical row", async () => {
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [archived],
      legacyCandidates: [],
    });
    vi.mocked(cloudConnections.create).mockResolvedValue({
      ...connection,
      connectionId: "CAC-" + "b".repeat(32),
      status: "PENDING",
      verifiedAt: null,
      reonboarding: true,
      setup: {
        discoveryExternalId: "fresh-private-fixture",
        naviganDiscoveryPrincipalArn:
          "arn:aws:iam::111111111111:role/discovery",
      },
    });
    mount();
    fireEvent.click(
      await screen.findByRole("button", { name: "Reconnect AWS account" }),
    );
    expect(screen.getByLabelText("AWS account ID")).toHaveValue(
      connection.accountId,
    );
    expect(
      screen.queryByRole("button", { name: /Adopt existing connection/ }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Prepare customer setup" }),
    );
    await screen.findByText(/A fresh account connection is required/);
    expect(cloudConnections.create).toHaveBeenCalledWith({
      customerId,
      accountId: connection.accountId,
      region: connection.defaultRegion,
      mode: "GUIDED",
    });
    expect(screen.queryByText("fresh-private-fixture")).not.toBeInTheDocument();
    expect(screen.getByText("Offboarded")).toBeInTheDocument();
  });

  it("does not offer historical reconnect when a current connection exists", async () => {
    vi.mocked(cloudConnections.inventory).mockResolvedValue({
      items: [
        connection,
        { ...archived, connectionId: "CAC-" + "b".repeat(32) },
      ],
      legacyCandidates: [],
    });
    mount();
    await screen.findByText("Offboarded");
    expect(
      screen.queryByRole("button", { name: "Reconnect AWS account" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "View offboarding" }),
    ).toBeInTheDocument();
  });
});

describe("browser discovery authorization", () => {
  const launchUrl =
    "https://ap-south-1.console.aws.amazon.com/cloudformation/home?region=ap-south-1#/stacks/quickcreate?templateURL=fixture";
  async function prepare(url?: string) {
    vi.mocked(cloudConnections.create).mockResolvedValue({
      ...connection,
      status: "PENDING",
      verifiedAt: null,
      setup: {
        discoveryExternalId: "private-fixture",
        naviganDiscoveryPrincipalArn:
          "arn:aws:iam::111111111111:role/Discovery",
        authorization: {
          stackName: "NaviganDiscovery-fixture",
          template: '{"Resources":{}}',
          ...(url ? { launchUrl: url, expiresInSeconds: 600 } : {}),
        },
      },
    });
    mount();
    await screen.findByText("No cloud accounts connected");
    fireEvent.click(
      screen.getByRole("button", { name: "Connect AWS account" }),
    );
    fireEvent.change(screen.getByLabelText("AWS account ID"), {
      target: { value: connection.accountId },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Prepare customer setup" }),
    );
    await screen.findByRole("heading", { name: "Authorize discovery access" });
  }

  it("shows a browser-only default and keeps enterprise setup optional", async () => {
    await prepare(launchUrl);
    expect(
      screen.getByRole("link", { name: "Authorize in AWS Console" }),
    ).toHaveAttribute("href", launchUrl);
    expect(
      screen.getByRole("link", {
        name: "Download simple customer instructions",
      }),
    ).toHaveAttribute("href", "/downloads/navigan-aws-discovery-setup.md");
    expect(screen.queryByText("private-fixture")).not.toBeInTheDocument();
    expect(cloudConnections.verify).not.toHaveBeenCalled();
  });

  it("uses the browser upload fallback if quick launch fails or the URL is untrusted", async () => {
    await prepare(
      "https://example.invalid/cloudformation/home#/stacks/quickcreate?templateURL=fixture",
    );
    expect(
      screen.queryByRole("link", { name: "Authorize in AWS Console" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Download discovery template" }),
    ).toBeInTheDocument();
  });

  it("checks automatically, retries only pending authorization and stops after verification", async () => {
    await prepare(launchUrl);
    vi.mocked(cloudConnections.verify)
      .mockRejectedValueOnce(
        new ApiError("Pending", 422, "CLOUD_CONNECTION_NOT_AUTHORIZED"),
      )
      .mockResolvedValueOnce(connection);
    vi.useFakeTimers();
    try {
      fireEvent.click(
        screen.getByRole("link", { name: "Authorize in AWS Console" }),
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15000);
      });
      expect(cloudConnections.verify).toHaveBeenCalledTimes(1);
      expect(screen.queryByText("Pending")).not.toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15000);
      });
      expect(cloudConnections.verify).toHaveBeenCalledTimes(2);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60000);
      });
      expect(cloudConnections.verify).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops checking when the setup panel closes", async () => {
    await prepare(launchUrl);
    vi.useFakeTimers();
    try {
      fireEvent.click(
        screen.getByRole("link", { name: "Authorize in AWS Console" }),
      );
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30000);
      });
      expect(cloudConnections.verify).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});
