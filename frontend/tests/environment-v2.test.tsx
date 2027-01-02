import { webcrypto } from "node:crypto";
import { environmentNames } from "@/modules/environment-management/components/aws-discovery-panel";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, it, expect, vi } from "vitest";
import { EnvironmentV2 } from "@/modules/environment-management/components/environment-v2";
import { ApiError, apiClient } from "@/shared/api/client";
import { architect, customer, engineer } from "./fixtures";

import discovery from "./fixtures/onboarding-discovery.json";
import type { AwsDiscovery } from "@/modules/environment-management/model/types";
let inventory: AwsDiscovery;
const post = vi.mocked(apiClient.post);
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
let identity = engineer;
let scope = "all";
vi.mock("@/shared/auth/auth-provider", () => ({
  useAuth: () => ({ identity }),
}));
vi.mock("@/shared/components/workspace-scope-context", () => ({
  useWorkspaceScope: () => ({ customerId: scope }),
}));
vi.mock("@/shared/api/client", async (original) => ({
  ...(await original<typeof import("@/shared/api/client")>()),
  apiClient: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}));

const active = { ...customer, status: "ACTIVE" };
const other = { ...active, customerId: "CUS-two", name: "Second customer" };
const account = {
  connectionId: "CAC-" + "a".repeat(32),
  customerId: active.customerId,
  cloudProvider: "AWS",
  accountId: "123456789012",
  roleArn: "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
  defaultRegion: "ap-south-1",
  status: "VERIFIED",
  verifiedAt: "2026-12-28T00:00:00Z",
};
const connectionPath = "/environments/cloud-connections";
const get = vi.mocked(apiClient.get);
let accounts: (typeof account)[];
let types: string[];
let unavailable: string;
let items: (typeof active)[];

function mount(
  draftId?: string,
  screenMode: "directory" | "new" | "drafts" = "new",
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 90000 } },
  });
  const view = () => (
    <QueryClientProvider client={client}>
      <EnvironmentV2 draftId={draftId} view={screenMode} />
    </QueryClientProvider>
  );
  const { rerender } = render(view());
  return () => rerender(view());
}
const change = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const check = () => screen.getByRole("button", { name: "Discover resources" });
async function selectCustomer() {
  await screen.findByRole("option", { name: active.name });
  change("Customer", active.customerId);
}
async function fill() {
  await selectCustomer();
  await screen.findByRole("option", { name: /123456789012/ });
  change("Connected cloud account", account.connectionId);
  change("Environment name", "Payments");
  change("Environment type", "UAT");
}

describe("Environment-2.0 details", () => {
  beforeEach(() => {
    if (!crypto.subtle)
      Object.defineProperty(crypto, "subtle", {
        value: webcrypto.subtle,
        configurable: true,
      });
    identity = engineer;
    scope = "all";
    accounts = [account];
    types = ["TEST", "UAT"];
    items = [active, other];
    unavailable = "";
    sessionStorage.clear();
    inventory = structuredClone(discovery) as AwsDiscovery;
    inventory.provisioningSecrets[0].name =
      "navigan/provisioning/CUS-test-123/123456789012/external-id";
    inventory.regions[0].kubernetesVersions = [
      { version: "1.35", support: "STANDARD_SUPPORT", default: true },
    ];
    post.mockImplementation(async (path) => {
      if (path === "/environments/discover/aws") return { data: inventory };
      throw new Error("Unexpected write");
    });
    get.mockImplementation(async (path) => {
      if (path === unavailable) throw new Error("Service unavailable");
      if (path === "/customers")
        return {
          data: {
            items,
            pagination: {
              page: 0,
              pageSize: 100,
              totalPages: 1,
              totalElements: items.length,
            },
          },
        };
      if (path.startsWith("/customers/"))
        return { data: items.find((c) => path.endsWith(c.customerId)) };
      if (path === "/environments/summary")
        return {
          data: { total: 1, byStatus: { DRAFT: 1 }, byProvider: { AWS: 1 } },
        };
      if (path === "/environments/metadata")
        return {
          data: {
            environmentTypes: types,
            distributions: [
              {
                cloudProvider: "AWS",
                kubernetesDistribution: "EKS",
                schemaVersions: ["1.0"],
              },
            ],
          },
        };
      if (path.startsWith("/environments/configuration-schemas/"))
        return { data: {} };
      if (path === connectionPath) return { data: { items: accounts } };
      throw new Error("Unexpected API request");
    });
  });

  it.each([
    architect,
    { ...engineer, privileges: [] },
    { ...architect, privileges: ["environment.create"] },
  ])("blocks direct access before loading form data", (profile) => {
    identity = profile;
    mount();
    expect(screen.getByRole("alert")).toHaveTextContent("Cloud Engineer");
    expect(get).not.toHaveBeenCalled();
  });

  it("uses the existing APIs, checks fresh data, and invalidates confirmation on edits", async () => {
    mount();
    expect(check()).toBeDisabled();
    expect(screen.getByLabelText("Region")).toBeDisabled();
    expect(screen.getByLabelText("Environment name")).toHaveAttribute(
      "maxlength",
      "150",
    );
    await fill();
    expect(screen.getByLabelText("Region")).toHaveValue("ap-south-1");
    expect(screen.queryByText(/NaviganDiscoveryRole|external ID/i)).toBeNull();
    change("Environment name", "   ");
    expect(check()).toBeDisabled();
    change(/^Environment name/, "Payments UAT");
    fireEvent.click(check());
    expect(
      await screen.findByRole("button", { name: "Select resources" }),
    ).toBeEnabled();
    expect(
      get.mock.calls.filter(([path]) => path === connectionPath),
    ).toHaveLength(2);
    expect(get).toHaveBeenCalledWith(connectionPath, {
      params: { customerId: active.customerId },
    });
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith("/environments/discover/aws", {
      customerId: active.customerId,
      connectionId: account.connectionId,
      regions: ["ap-south-1"],
      inventoryOnly: true,
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Environment details" }),
    );
    expect(apiClient.put).not.toHaveBeenCalled();
    change("Region", "us-west-2");
    expect(
      screen.queryByRole("button", { name: "Select resources" }),
    ).toBeNull();
    expect(check()).toBeEnabled();
  });

  async function discover(action = "Select resources") {
    mount();
    await fill();
    fireEvent.click(check());
    return screen.findByRole("button", { name: action });
  }
  it.each(["role", "account", "region"])(
    "rejects wrong %s inventory",
    async (field) => {
      if (field === "region") inventory.regions[0].region = "us-west-2";
      if (field === "account") inventory.account.accountId = "999999999999";
      if (field === "role") inventory.roleArn += "-changed";
      mount();
      await fill();
      fireEvent.click(check());
      await screen.findByText(/Discovery did not match/);
      expect(
        screen.queryByRole("button", { name: "Select resources" }),
      ).toBeNull();
      expect(check()).toBeEnabled();
    },
  );
  it.each([
    "key",
    "network",
    "versions",
    "secret",
    "provisioning role",
    "account plan",
  ])(
    "blocks on one missing %s and offers an administrator checklist",
    async (field) => {
      const region = inventory.regions[0];
      if (field === "key") region.kmsKeys = [];
      if (field === "secret")
        inventory.provisioningSecrets[0].name =
          "navigan/provisioning/other/123456789012/external-id";
      if (field === "provisioning role")
        inventory.provisioningRoles[0].roleName =
          "OtherNaviganProvisioningRole";
      if (field === "account plan")
        inventory.onboardingReadiness = {
          schemaVersion: "1.0",
          customerId: active.customerId,
          accountId: account.accountId,
          roleArn: account.roleArn,
          fetchedAt: inventory.fetchedAt,
          status: "BLOCKED",
          checks: [
            {
              code: "ACCOUNT_PLAN",
              scope: "ACCOUNT",
              group: "Account",
              status: "BLOCKED",
              message: "Plan inactive",
              action: "Verify plan",
            },
          ],
        };
      if (field === "network") region.securityGroups = [];
      if (field === "versions") delete region.kubernetesVersions;
      expect(await discover("Check again")).toBeEnabled();
      expect(
        screen.queryByRole("button", { name: "Select resources" }),
      ).toBeNull();
      expect(
        screen.getByText(/Send the checklist to the customer/),
      ).toBeVisible();
      expect(
        screen.getByRole("button", {
          name: "Download checklist",
        }),
      ).toBeEnabled();
      expect(
        screen.queryByRole("button", { name: "Request setup approval" }),
      ).toBeNull();
      if (field === "secret") {
        expect(
          screen.getByText(/Ask the Navigan team to register/),
        ).toBeVisible();
      }
      expect(post).toHaveBeenCalledTimes(1);
    },
  );
  const oldRequest = "BRQ-" + "7".repeat(32);
  const sessionKey =
    "navigan.bootstrap.request." +
    JSON.stringify([
      engineer.subject,
      active.customerId,
      account.accountId,
      account.defaultRegion,
      account.roleArn,
      account.connectionId,
    ]);
  function missingRoles() {
    inventory.iamRoles = [];
    inventory.provisioningRoles = [];
    inventory.provisioningSecrets = [];
  }
  const setupReads = () =>
    get.mock.calls.filter(([path]) => path.includes("bootstrap-remediations"));

  it("ignores session requests and uses only fresh discovery for both resource choices", async () => {
    sessionStorage.setItem(sessionKey, oldRequest);
    const complete = structuredClone(inventory);
    missingRoles();
    mount();
    await fill();
    fireEvent.click(check());
    await screen.findByText("AWS inventory");
    expect(setupReads()).toEqual([]);
    expect(screen.getByText("4 items need attention")).toBeVisible();
    fireEvent.click(
      screen.getByRole("radio", { name: "Use dedicated resources" }),
    );
    expect(
      screen.getByRole("button", { name: "Download checklist" }),
    ).toBeEnabled();
    expect(
      screen.queryByRole("button", { name: "Request setup approval" }),
    ).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "Environment details" }),
    );
    change("Environment name", "Another environment");
    inventory = complete;
    fireEvent.click(check());
    expect(
      await screen.findByRole("button", { name: "Select resources" }),
    ).toBeEnabled();
    expect(
      screen.queryByRole("button", { name: "Request setup approval" }),
    ).toBeNull();
    expect(setupReads()).toEqual([]);
    expect(post.mock.calls.map(([path, body]) => [path, body])).toEqual(
      Array(2).fill([
        "/environments/discover/aws",
        {
          customerId: active.customerId,
          connectionId: account.connectionId,
          regions: [account.defaultRegion],
          inventoryOnly: true,
        },
      ]),
    );
    expect(sessionStorage.getItem(sessionKey)).toBe(oldRequest);
  });

  it("discovers the selected account independently when one customer uses two accounts", async () => {
    const second = {
      ...account,
      connectionId: "CAC-" + "b".repeat(32),
      accountId: "222222222222",
      roleArn: "arn:aws:iam::222222222222:role/NaviganDiscoveryRole",
    };
    accounts = [account, second];
    sessionStorage.setItem(sessionKey, oldRequest);
    expect(await discover()).toBeEnabled();
    fireEvent.click(
      screen.getByRole("button", { name: "Environment details" }),
    );
    change("Connected cloud account", second.connectionId);
    change("Environment name", "Payments test");
    const next = structuredClone(inventory);
    next.account.accountId = second.accountId;
    next.roleArn = second.roleArn;
    inventory = next;
    missingRoles();
    fireEvent.click(check());
    expect(await screen.findByText("4 items need attention")).toBeVisible();
    expect(screen.getByText("AWS account " + second.accountId)).toBeVisible();
    expect(post.mock.calls.map(([path, body]) => [path, body])).toEqual(
      [account, second].map(({ connectionId }) => [
        "/environments/discover/aws",
        {
          customerId: active.customerId,
          connectionId,
          regions: [account.defaultRegion],
          inventoryOnly: true,
        },
      ]),
    );
    expect(setupReads()).toEqual([]);
  });

  it("drops consent when rediscovery finds that no setup is needed", async () => {
    const complete = structuredClone(inventory);
    missingRoles();
    const refresh = await discover("Check again");
    fireEvent.click(screen.getByRole("checkbox", { name: /Request a plan/ }));
    expect(
      screen.getByRole("button", { name: "Request setup approval" }),
    ).toBeEnabled();
    inventory = complete;
    fireEvent.click(refresh);
    expect(
      await screen.findByRole("button", { name: "Select resources" }),
    ).toBeEnabled();
    expect(
      screen.queryByRole("button", { name: "Request setup approval" }),
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
    expect(setupReads()).toEqual([]);
  });

  it("refuses an existing approved plan returned instead of a new setup request", async () => {
    missingRoles();
    await discover("Check again");
    post.mockImplementationOnce(async (_path, body) => ({
      data: {
        ...(body as object),
        requestId: oldRequest,
        status: "APPROVED",
        version: 2,
        confirmedBy: engineer.subject,
        confirmedAt: inventory.fetchedAt,
        requestedBy: engineer.subject,
        requestedAt: inventory.fetchedAt,
        correlationId: "test",
      },
    }));
    fireEvent.click(screen.getByRole("checkbox", { name: /Request a plan/ }));
    fireEvent.click(
      screen.getByRole("button", { name: "Request setup approval" }),
    );
    expect(
      await screen.findByText(/Could not verify a new setup request/),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Request setup approval" }),
    ).toBeDisabled();
    expect(setupReads()).toEqual([]);
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("keeps an account conflict separate from the checklist and the new draft", async () => {
    missingRoles();
    await discover("Check again");
    post.mockRejectedValueOnce(
      new ApiError("Already open", 409, "REMEDIATION_ALREADY_OPEN", undefined, {
        requestId: oldRequest,
      }),
    );
    fireEvent.click(screen.getByRole("checkbox", { name: /Request a plan/ }));
    fireEvent.click(
      screen.getByRole("button", { name: "Request setup approval" }),
    );
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(setupReads()).toEqual([]);
    expect(
      await screen.findByText(/Another setup request is open/),
    ).toBeVisible();
    expect(screen.getByText("4 items need attention")).toBeVisible();
    expect(screen.getByRole("button", { name: "Check again" })).toBeEnabled();
    expect(screen.queryByText("Setup request status")).toBeNull();
    expect(sessionStorage.getItem(sessionKey)).toBeNull();
    post.mockResolvedValueOnce({ data: draft });
    fireEvent.click(screen.getByRole("button", { name: "Save draft & exit" }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(3));
    expect(post.mock.calls[2][0]).toBe("/environments");
    expect(JSON.stringify(post.mock.calls[2][1])).not.toContain(oldRequest);
  });

  it("explains selection and keeps setup request lookup optional and read-only", async () => {
    expect(await discover()).toBeEnabled();
    expect(
      screen.getByText("Next, choose your network and security settings"),
    ).toBeVisible();
    expect(
      screen.queryByText("Resume an existing bootstrap request"),
    ).toBeNull();
    const summary = screen.getByText("Already have a setup request ID?");
    expect(summary.closest("details")).not.toHaveAttribute("open");
    fireEvent.click(summary);
    const status = screen.getByRole("button", { name: "Check status" });
    expect(status).toBeDisabled();
    change("Setup request ID", "BRQ-not-valid");
    expect(status).toBeDisabled();
    const requestId = "BRQ-" + "9".repeat(32);
    get.mockResolvedValueOnce({
      data: {
        requestId,
        customerId: active.customerId,
        accountId: account.accountId,
        region: account.defaultRegion,
        discoveryRoleArn: account.roleArn,
        missingResources: ["EKS_NODE_ROLE"],
        requestedActions: ["CREATE_EKS_NODE_ROLE"],
        status: "REQUESTED",
        confirmedBy: engineer.subject,
        confirmedAt: inventory.fetchedAt,
        requestedBy: engineer.subject,
        requestedAt: inventory.fetchedAt,
        version: 1,
        correlationId: "test",
      },
    });
    change("Setup request ID", requestId);
    fireEvent.click(status);
    expect(
      await screen.findByText("Awaiting Platform Architect approval"),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Select resources" }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "View next action" }),
    ).toBeEnabled();
    expect(
      screen.getByText(/A Platform Architect reviews planning/),
    ).toBeVisible();
    expect(
      screen.queryByText("Next, choose your network and security settings"),
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledWith(
      "/environments/bootstrap-remediations/" + requestId,
    );
  });
  it("keeps dedicated names stable and distinct across environments, regions and accounts", async () => {
    const names = (
      name: string,
      id = account.accountId,
      region = account.defaultRegion,
    ) => environmentNames(active.customerId, id, region, name);
    const dev3 = await names("Treadstone-DMO-DEV3");
    const dev2 = await names("Treadstone-DMO-DEV2");
    expect(dev3.EKS_CLUSTER_ROLE).toMatch(/dev3-[0-9a-f]{16}$/);
    expect(dev3).toEqual(await names("Treadstone-DMO-DEV3"));
    expect(dev2.PROVISIONING_ROLE).toEqual(dev3.PROVISIONING_ROLE);
    expect(dev2.EXTERNAL_ID_SECRET).toEqual(dev3.EXTERNAL_ID_SECRET);
    for (const other of [
      dev2,
      await names("Treadstone-DMO-DEV3", "222222222222"),
      await names("Treadstone-DMO-DEV3", account.accountId, "us-east-1"),
      await names("Treadstone DMO DEV3"),
    ]) {
      for (const key of [
        "EKS_CLUSTER_ROLE",
        "EKS_NODE_ROLE",
        "KMS_KEY",
      ] as const)
        expect(dev3[key]).not.toEqual(other[key]);
    }
  });
  it("plans only missing dedicated resources on explicit request even with shared gaps", async () => {
    sessionStorage.setItem(sessionKey, oldRequest);
    inventory.provisioningSecrets = [];
    inventory.provisioningRoles = [];
    inventory.iamRoles[0].roleName =
      "NaviganEksClusterRole-test-123-payments-74cf2916d599145d";
    inventory.regions[0].kmsKeys = [];
    await discover("Check again");
    const pick = () =>
      fireEvent.click(
        screen.getByRole("radio", { name: "Use dedicated resources" }),
      );
    pick();
    const submit = () =>
      screen.getByRole("button", { name: "Request dedicated plan" });
    const consent = () =>
      fireEvent.click(
        screen.getByRole("checkbox", { name: /Request a new plan/ }),
      );
    expect(submit()).toBeDisabled();
    consent();
    fireEvent.click(
      screen.getByRole("radio", { name: "Use existing resources" }),
    );
    pick();
    expect(submit()).toBeDisabled();
    expect(setupReads()).toEqual([]);
    expect(post).toHaveBeenCalledTimes(1);
    const id = "BRQ-" + "e".repeat(32);
    post.mockImplementationOnce(async (_path, body) => {
      const data = {
        ...(body as object),
        requestId: id,
        version: 1,
        status: "REQUESTED",
        confirmedBy: engineer.subject,
        requestedBy: engineer.subject,
        confirmedAt: inventory.fetchedAt,
        requestedAt: inventory.fetchedAt,
        correlationId: "fresh",
      };
      const fallback = get.getMockImplementation()!;
      get.mockImplementation(async (path, options) =>
        path.startsWith("/environments/bootstrap-remediations/")
          ? { data }
          : fallback(path, options),
      );
      return { data };
    });
    post.mockImplementationOnce(async (_path, body) => ({
      data: { ...draft, ...(body as object) },
    }));
    consent();
    fireEvent.click(submit());
    expect(
      await screen.findByText(/Awaiting Platform Architect approval/),
    ).toBeVisible();
    expect(post.mock.calls[1][1]).toEqual({
      customerId: active.customerId,
      accountId: account.accountId,
      region: account.defaultRegion,
      discoveryRoleArn: account.roleArn,
      dedicatedEnvironment: "Payments",
      dedicatedApply: true,
      dedicatedConnectionId: account.connectionId,
      missingResources: ["EKS_NODE_ROLE", "KMS_KEY"],
      requestedActions: ["CREATE_EKS_NODE_ROLE", "CREATE_KMS_KEY"],
      desiredResources: {
        EKS_NODE_ROLE: "NaviganEksNodeRole-test-123-payments-74cf2916d599145d",
        KMS_KEY: "alias/navigan-test-123-eks-payments-74cf2916d599145d",
      },
      confirmed: true,
    });
    expect(
      await screen.findByText("Draft saved with this request"),
    ).toBeVisible();
    expect(post).toHaveBeenCalledTimes(3);
    expect(post.mock.calls[2]).toMatchObject({
      0: "/environments",
      1: {
        configuration: {
          extensions: {
            creationWorkflow: "environment-v2",
            bootstrapRequest: { requestId: id },
            wizardDraft: { strategy: "DEDICATED" },
          },
        },
      },
    });
    expect(sessionStorage.getItem(sessionKey)).toBe(oldRequest);
    vi.mocked(apiClient.put).mockImplementationOnce(async (_path, body) => ({
      data: { ...draft, ...(body as object), version: 2 },
    }));
    fireEvent.click(screen.getByRole("button", { name: "Save draft & exit" }));
    await waitFor(() =>
      expect(apiClient.put).toHaveBeenCalledWith(
        "/environments/ENV-payments",
        expect.objectContaining({
          version: 1,
          configuration: expect.objectContaining({
            extensions: expect.objectContaining({
              bootstrapRequest: expect.objectContaining({ requestId: id }),
            }),
          }),
        }),
        expect.objectContaining({
          headers: expect.objectContaining({
            "If-Match": "1",
            "Idempotency-Key": expect.not.stringMatching(
              String(
                (post.mock.calls[2][2]?.headers as Record<string, string>)[
                  "Idempotency-Key"
                ],
              ),
            ),
          }),
        }),
      ),
    );
    expect(
      screen.getByRole("button", { name: "Stop tracking and check AWS again" }),
    ).toBeEnabled();
    // Returning to the same saved draft after the customer's planning window
    // closes must offer rediscovery, without a new grant or automatic request.
    const lookup = get.getMockImplementation()!;
    get.mockImplementation(async (path, options) => {
      if (path.endsWith(id + "/execution"))
        return {
          data: {
            enabled: true,
            dedicatedEnvironment: "Payments",
            dedicatedApply: true,
            version: 1,
            status: "AWAITING_PLAN_AUTHORIZATION",
            planningWindow: {
              startBefore: "2020-01-01T00:00:00Z",
              expiresAt: "2020-01-01T00:10:00Z",
            },
          },
        };
      const response = (await lookup(path, options)) as { data: object };
      if (!path.endsWith(id)) return response;
      return {
        data: { ...response.data, status: "APPROVED", version: 2 },
      };
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Refresh request status" }),
    );
    const rediscover = await screen.findByRole("button", {
      name: "Check AWS for a new plan",
    });
    expect(
      screen.queryByRole("button", { name: "Open customer authorization" }),
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(3);
    fireEvent.click(rediscover);
    expect(
      await screen.findByRole("button", { name: "Request dedicated plan" }),
    ).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(4);
    expect(post.mock.calls[3]).toEqual(post.mock.calls[0]);
  });
  it("does not offer a dedicated plan when only shared access is missing", async () => {
    const names = await environmentNames(
      active.customerId,
      account.accountId,
      account.defaultRegion,
      "Payments",
    );
    inventory.iamRoles[0].roleName = names.EKS_CLUSTER_ROLE;
    inventory.iamRoles[1].roleName = names.EKS_NODE_ROLE;
    inventory.regions[0].kmsKeys[0].aliasName = names.KMS_KEY;
    inventory.provisioningRoles = [];
    inventory.provisioningSecrets = [];
    await discover("Check again");
    fireEvent.click(
      screen.getByRole("radio", { name: "Use dedicated resources" }),
    );
    expect(screen.getByText("2 items need attention")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Request dedicated plan" }),
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
  });
  it("does not request a replacement for a blocked matching key", async () => {
    inventory.regions[0].kmsKeys[0].aliasName =
      "alias/navigan-test-123-eks-payments-74cf2916d599145d";
    inventory.regions[0].kmsKeys[0].eligibility = "BLOCKED";
    await discover("Check again");
    fireEvent.click(
      screen.getByRole("radio", { name: "Use dedicated resources" }),
    );
    expect(screen.getByText(/A matching name is already in use/)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Request dedicated plan" }),
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
  });
  it("requires the exact dedicated assets, refreshes read-only, and permits switching back", async () => {
    expect(await discover()).toBeEnabled();
    fireEvent.click(
      screen.getByRole("radio", { name: "Use dedicated resources" }),
    );
    expect(
      screen.queryByRole("button", { name: "Select resources" }),
    ).toBeNull();
    expect(screen.getByText("3 items need attention")).toBeVisible();
    expect(
      screen.getByText(/NaviganEksClusterRole-test-123-payments/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/alias\/navigan-test-123-eks-payments/),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("radio", { name: "Use existing resources" }),
    );
    expect(
      screen.getByRole("button", { name: "Select resources" }),
    ).toBeEnabled();
    fireEvent.click(
      screen.getByRole("radio", { name: "Use dedicated resources" }),
    );
    const refreshed = structuredClone(inventory);
    refreshed.iamRoles[0].roleName =
      "NaviganEksClusterRole-test-123-payments-74cf2916d599145d";
    refreshed.iamRoles[1].roleName =
      "NaviganEksNodeRole-test-123-payments-74cf2916d599145d";
    refreshed.regions[0].kmsKeys[0].aliasName =
      "alias/navigan-test-123-eks-payments-74cf2916d599145d";
    refreshed.provisioningSecrets[0].name =
      "navigan/provisioning/CUS-test-123/123456789012/external-id";
    inventory = refreshed;
    fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(
      await screen.findByRole("button", { name: "Select resources" }),
    ).toBeEnabled();
    expect(
      screen.queryByRole("button", { name: "Download checklist" }),
    ).toBeNull();
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
  });
  it("requires explicit consent for the supported bootstrap request and never executes it", async () => {
    inventory.iamRoles = [];
    inventory.provisioningRoles = [];
    inventory.provisioningSecrets = [];
    expect(await discover("Check again")).toBeEnabled();
    expect(
      screen.queryByRole("button", { name: "Select resources" }),
    ).toBeNull();
    const request = screen.getByRole("button", {
      name: "Request setup approval",
    });
    expect(request).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: /Request a plan/ }));
    const requestId = "BRQ-" + "1".repeat(32);
    const meta = {
      requestId,
      status: "REQUESTED",
      confirmedBy: engineer.subject,
      confirmedAt: inventory.fetchedAt,
      requestedBy: engineer.subject,
      requestedAt: inventory.fetchedAt,
      version: 1,
      correlationId: "test",
    };
    post.mockImplementationOnce(async (_path, body) => {
      const data = { ...(body as object), ...meta };
      const fallback = get.getMockImplementation()!;
      get.mockImplementation(async (path, options) =>
        path.startsWith("/environments/bootstrap-remediations/")
          ? { data }
          : fallback(path, options),
      );
      return { data };
    });
    fireEvent.click(request);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(3));
    expect(post.mock.calls[1][0]).toBe("/environments/bootstrap-remediations");
    expect(post.mock.calls[1][1]).toMatchObject({
      customerId: active.customerId,
      accountId: account.accountId,
      confirmed: true,
      missingResources: [
        "EKS_CLUSTER_ROLE",
        "EKS_NODE_ROLE",
        "PROVISIONING_ROLE",
        "EXTERNAL_ID_SECRET",
      ],
    });
    expect(
      await screen.findByText(/Awaiting Platform Architect approval/),
    ).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith(
      "/environments/bootstrap-remediations/" + requestId,
    );
    expect(await screen.findByText(/Draft save failed/)).toBeVisible();
    expect(post).toHaveBeenCalledTimes(3);
    expect(sessionStorage.getItem(sessionKey)).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "Environment details" }),
    );
    change("Environment name", "Payments QA");
    fireEvent.click(check());
    expect(await screen.findByText("4 items need attention")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Request setup approval" }),
    ).toBeDisabled();
    expect(setupReads()).toHaveLength(1);
    expect(post.mock.calls[3]).toEqual(post.mock.calls[0]);
    fireEvent.click(screen.getByText("Already have a setup request ID?"));
    expect(screen.getByLabelText("Setup request ID")).toHaveValue("");
  });
  const draft = {
    environmentId: "ENV-payments",
    customerId: active.customerId,
    customerName: active.name,
    cloudProvider: "AWS",
    kubernetesDistribution: "EKS",
    environmentName: "Payments",
    environmentType: "UAT",
    description: "",
    status: "DRAFT",
    version: 1,
    configurationSchemaVersion: "1.0",
    createdAt: account.verifiedAt,
    createdBy: engineer.subject,
    workflow: {},
    configuration: { extensions: { creationWorkflow: "environment-v2" } },
  };
  it("opens the customer portfolio without starting a setup or discovery", async () => {
    scope = active.customerId;
    get.mockResolvedValueOnce({
      data: {
        items: [
          draft,
          {
            ...draft,
            customerId: other.customerId,
            environmentName: "Outside selection",
          },
        ],
        pagination: { page: 0, pageSize: 20, totalPages: 1, totalElements: 2 },
      },
    });
    mount(undefined, "directory");
    expect(
      await screen.findByRole("link", { name: "Open Payments" }),
    ).toHaveAttribute("href", "/environments/ENV-payments");
    expect(screen.queryByText("Outside selection")).toBeNull();
    expect(
      screen.getByRole("heading", { name: "Environments by lifecycle" }),
    ).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "Environments by cloud provider" }),
    ).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "Active environments" }),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "New Environment" }),
    ).toHaveAttribute("href", "/environment-v2/new");
    expect(screen.getByRole("link", { name: "View drafts" })).toHaveAttribute(
      "href",
      "/environment-v2?drafts=1",
    );
    expect(
      screen.queryByRole("button", { name: "Discover resources" }),
    ).toBeNull();
    expect(get).toHaveBeenCalledWith(
      "/environments",
      expect.objectContaining({
        params: expect.objectContaining({
          customerId: scope,
          sort: "createdAt,desc",
        }),
      }),
    );
    expect(get).not.toHaveBeenCalledWith(connectionPath, expect.anything());
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Board view" }));
    expect(screen.getByRole("link", { name: "Payments" })).toHaveAttribute(
      "href",
      "/environments/ENV-payments",
    );
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("keeps the dashboard visible for an empty guided draft search", async () => {
    get.mockResolvedValueOnce({
      data: {
        items: [],
        pagination: { page: 0, pageSize: 20, totalPages: 0, totalElements: 0 },
      },
    });
    mount(undefined, "drafts");
    expect(await screen.findByText("No matching drafts")).toBeVisible();
    expect(screen.getByRole("button", { name: "Board view" })).toBeVisible();
    expect(
      screen.getByRole("link", { name: "All environments" }),
    ).toHaveAttribute("href", "/environment-v2");
    expect(screen.getByLabelText("Cloud provider")).toHaveValue("AWS");
    expect(screen.getByLabelText("Status")).toHaveValue("DRAFT");
    expect(screen.getByLabelText("Status")).toBeDisabled();
    expect(screen.getByLabelText("Find a draft")).toBeVisible();
    expect(post).not.toHaveBeenCalled();
  });

  it("does not fetch a directory when the engineer only has create access", () => {
    identity = { ...engineer, privileges: ["environment.create"] };
    mount(undefined, "directory");
    expect(
      screen.getByRole("link", { name: "New Environment" }),
    ).toHaveAttribute("href", "/environment-v2/new");
    expect(get).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
  });

  it("blocks direct access to guided drafts without edit access", () => {
    identity = {
      ...engineer,
      privileges: ["environment.create", "environment.view"],
    };
    mount(undefined, "drafts");
    expect(screen.getByRole("alert")).toHaveTextContent("Cloud Engineer");
    expect(get).not.toHaveBeenCalled();
  });

  it("opens a scoped Environment-2.0 draft list and links directly to the guided entry", async () => {
    scope = active.customerId;
    get.mockResolvedValueOnce({
      data: {
        items: [
          draft,
          {
            ...draft,
            environmentName: "Approved revision",
            approvedVersion: 1,
          },
          {
            ...draft,
            customerId: other.customerId,
            environmentName: "Outside scope",
          },
        ],
        pagination: { page: 0, pageSize: 20, totalPages: 1, totalElements: 3 },
      },
    });
    mount(undefined, "drafts");
    expect(
      await screen.findByRole("link", { name: "Continue setup" }),
    ).toHaveAttribute("href", "/environment-v2?draft=" + draft.environmentId);
    expect(screen.queryByText("Approved revision")).toBeNull();
    expect(screen.queryByText("Outside scope")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Board view" }));
    expect(
      screen.getByRole("link", { name: "Continue setup" }),
    ).toHaveAttribute("href", "/environment-v2?draft=" + draft.environmentId);
    expect(get).toHaveBeenCalledWith(
      "/environments",
      expect.objectContaining({
        params: expect.objectContaining({
          customerId: scope,
          status: "DRAFT",
          creationWorkflow: "environment-v2",
        }),
      }),
    );
    expect(post).not.toHaveBeenCalled();
  });

  it("shows the last step and the next action even when installation access is unknown", async () => {
    inventory.connectorTrust = {
      customerId: active.customerId,
      accountId: account.accountId,
      automatic: "UNVERIFIED",
      manual: "LISTED",
    };
    await discover();
    expect(screen.getByText("AWS checked")).toBeVisible();
    expect(screen.getByText(/2 of 4 · Ready to select/)).toBeVisible();
    expect(
      screen.getByText(/Choose the network, roles and encryption key/),
    ).toBeVisible();
    fireEvent.click(screen.getByText(/Later · Cluster installation/));
    expect(screen.getByText("Access not checked")).toBeVisible();
    expect(screen.getByText(/Role listed/)).toBeVisible();
    expect(screen.queryByText(/Listed trust is not/)).toBeNull();
  });

  it("presents a saved draft reference for explicit lookup only after rediscovery", async () => {
    const scopeFields = {
      customerId: active.customerId,
      connectionId: account.connectionId,
      accountId: account.accountId,
      roleArn: account.roleArn,
      region: account.defaultRegion,
    };
    get.mockResolvedValueOnce({
      data: {
        ...draft,
        configuration: {
          extensions: {
            creationWorkflow: "environment-v2",
            wizardDraft: {
              ...scopeFields,
              strategy: "EXISTING",
              desiredResources: {},
            },
            bootstrapRequest: { ...scopeFields, requestId: oldRequest },
          },
        },
      },
    });
    mount(draft.environmentId);
    await waitFor(() => expect(check()).toBeEnabled());
    fireEvent.click(check());
    await screen.findByText("AWS inventory");
    expect(setupReads()).toEqual([]);
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1]).toMatchObject({ inventoryOnly: true });
    expect(screen.getByLabelText("Setup request ID")).toBeVisible();
    expect(screen.getByLabelText("Setup request ID")).toHaveValue(oldRequest);
    expect(screen.getByRole("button", { name: "Check status" })).toBeEnabled();
    fireEvent.click(
      screen.getByRole("button", { name: "Environment details" }),
    );
    change("Environment type", "TEST");
    fireEvent.click(check());
    await screen.findByText("AWS inventory");
    fireEvent.click(screen.getByText("Already have a setup request ID?"));
    expect(screen.getByLabelText("Setup request ID")).toHaveValue("");
    expect(setupReads()).toEqual([]);
  });

  it.each(["scope", "legacy", "approved", "submitted"])(
    "blocks ineligible %s draft links",
    async (field) => {
      if (field === "scope") scope = other.customerId;
      get.mockResolvedValueOnce({
        data: {
          ...draft,
          ...(field === "legacy" ? { configuration: {} } : {}),
          ...(field === "approved" ? { approvedVersion: 1 } : {}),
          ...(field === "submitted" ? { status: "SUBMITTED" } : {}),
        },
      });
      mount(draft.environmentId);
      expect(await screen.findByRole("alert")).toHaveTextContent("unavailable");
      expect(get).toHaveBeenCalledTimes(1);
      expect(post).not.toHaveBeenCalled();
    },
  );

  it("checks the current account again before saving", async () => {
    await discover();
    const save = screen.getByRole("button", { name: "Save draft & exit" });
    await waitFor(() => expect(save).toBeEnabled());
    accounts = [];
    fireEvent.click(save);
    await screen.findByText(/No verified AWS account/);
    expect(post).toHaveBeenCalledTimes(1);
    expect(apiClient.put).not.toHaveBeenCalled();
  });
  async function review() {
    fireEvent.click(await discover());
    change(/^Cost center/, "CC-123");
    fireEvent.change(
      screen.getByRole("option", { name: /vpc-ready/ }).closest("select")!,
      { target: { value: "vpc-ready" } },
    );
    fireEvent.click(
      screen.getByRole("button", {
        name: "Select suggested NAT-routed subnets",
      }),
    );
    change("Add Cluster security groups *", "sg-cluster");
    change("Add Node security groups *", "sg-node");
    fireEvent.click(screen.getByRole("button", { name: "Review environment" }));
  }
  it("keeps submission disabled without the submit privilege", async () => {
    identity = {
      ...engineer,
      privileges: ["environment.create", "environment.view"],
    };
    await review();
    expect(
      screen.getByRole("button", { name: "Submission permission required" }),
    ).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
  });
  it("links to the saved environment after a submission error without creating another draft", async () => {
    await review();
    post
      .mockResolvedValueOnce({ data: draft })
      .mockRejectedValueOnce(new Error("Submission interrupted"));
    fireEvent.click(
      screen.getByRole("button", { name: "Submit for approval" }),
    );
    expect(
      await screen.findByRole("link", { name: "Open saved environment" }),
    ).toHaveAttribute("href", "/environments/ENV-payments");
    expect(post.mock.calls.map(([path]) => path)).toEqual([
      "/environments/discover/aws",
      "/environments",
      "/environments/ENV-payments/submit",
    ]);
  });
  it("filters by customer and connection status, and clears all inputs on customer switch", async () => {
    accounts = [
      account,
      { ...account, customerId: other.customerId, accountId: "888888888888" },
      ...["PENDING", "OFFBOARD_REQUESTED", "OFFBOARDING", "OFFBOARDED"].map(
        (status) => ({ ...account, status, accountId: "777777777777" }),
      ),
    ];
    mount();
    await fill();
    expect(screen.queryByText(/777777777777|888888888888/)).toBeNull();
    accounts = [account];
    change("Customer", other.customerId);
    const link = await screen.findByRole("link", { name: "Cloud Accounts" });
    expect(link).toHaveAttribute("href", "/cloud-accounts?customerId=CUS-two");
    for (const label of [
      "Connected cloud account",
      "Region",
      "Environment name",
      "Environment type",
    ])
      expect(screen.getByLabelText(label)).toHaveValue("");
    expect(check()).toBeDisabled();
    expect(screen.queryByText(/123456789012/)).toBeNull();
  });

  it("honors the global customer and discards the old form when scope changes", async () => {
    scope = active.customerId;
    const update = mount();
    await screen.findByRole("option", { name: /123456789012/ });
    expect(screen.getByLabelText("Customer")).toBeDisabled();
    change("Connected cloud account", account.connectionId);
    change("Environment name", "Customer one");
    scope = other.customerId;
    update();
    await screen.findByText(/No verified AWS account/);
    expect(screen.getByLabelText("Customer")).toHaveValue(other.customerId);
    expect(screen.getByLabelText("Environment name")).toHaveValue("");
    expect(check()).toBeDisabled();
  });

  it("never lists connections for inactive or unsupported customers", async () => {
    items = [
      { ...active, status: "SUSPENDED" },
      { ...other, cloudProviders: ["AZURE"] },
    ];
    mount();
    await screen.findByRole("option", { name: other.name });
    expect(screen.queryByRole("option", { name: active.name })).toBeNull();
    change("Customer", other.customerId);
    await screen.findByText(/AWS \/ EKS is unavailable/);
    expect(get.mock.calls.some(([path]) => path === connectionPath)).toBe(
      false,
    );
    expect(check()).toBeDisabled();
  });

  it("requires an explicit region for an unsupported account default", async () => {
    accounts = [{ ...account, defaultRegion: "unknown" }];
    mount();
    await fill();
    expect(screen.getByLabelText("Region")).toHaveValue("");
    expect(check()).toBeDisabled();
    change("Region", "eu-west-1");
    expect(check()).toBeEnabled();
  });

  it("clears the previous check and region override when switching accounts", async () => {
    const second = {
      ...account,
      connectionId: "CAC-" + "b".repeat(32),
      accountId: "222222222222",
      roleArn: "arn:aws:iam::222222222222:role/NaviganDiscoveryRole",
      defaultRegion: "us-west-2",
    };
    accounts = [account, second];
    mount();
    await fill();
    change("Region", "eu-west-1");
    fireEvent.click(check());
    inventory.regions[0].region = "eu-west-1";
    await screen.findByRole("button", { name: "Select resources" });
    fireEvent.click(
      screen.getByRole("button", { name: "Environment details" }),
    );
    change("Connected cloud account", second.connectionId);
    expect(
      screen.queryByRole("button", { name: "Select resources" }),
    ).toBeNull();
    expect(screen.getByLabelText("Region")).toHaveValue(second.defaultRegion);
    expect(screen.getByLabelText("Environment name")).toHaveValue("Payments");
    expect(check()).toBeEnabled();
  });

  it.each(["role", "status", "type", "customer"])(
    "fails closed when the %s changes during checks",
    async (field) => {
      mount();
      await fill();
      if (field === "role")
        accounts = [{ ...account, roleArn: account.roleArn + "-replacement" }];
      if (field === "status")
        accounts = [{ ...account, status: "OFFBOARD_REQUESTED" }];
      if (field === "type") types = ["TEST"];
      if (field === "customer") items = [other];
      fireEvent.click(check());
      await waitFor(() =>
        expect(screen.queryByText("Discovering…")).toBeNull(),
      );
      expect(
        screen.queryByRole("button", { name: "Select resources" }),
      ).toBeNull();
      expect(post).not.toHaveBeenCalled();
      expect(screen.getByRole("alert")).toBeInTheDocument();
      expect(check()).toBeDisabled();
    },
  );

  it.each([connectionPath, "/customers", "/environments/metadata"])(
    "fails closed on %s errors and allows retry",
    async (path) => {
      mount();
      await fill();
      unavailable = path;
      fireEvent.click(check());
      await screen.findByText("Service unavailable");
      expect(
        screen.queryByRole("button", { name: "Select resources" }),
      ).toBeNull();
      expect(check()).toBeDisabled();
      unavailable = "";
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(check()).toBeEnabled());
      expect(
        screen.queryByRole("button", { name: "Select resources" }),
      ).toBeNull();
    },
  );
});
