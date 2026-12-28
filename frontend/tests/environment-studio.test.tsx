import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, it, expect, vi } from "vitest";
import { EnvironmentEditor } from "@/modules/environment-management/components/environment-form";
import { apiClient } from "@/shared/api/client";
import { environments } from "@/modules/environment-management/services/environments";
import { engineer, customer } from "./fixtures";
import { baselineFrom } from "@/modules/environment-management/components/aws-discovery-panel";
import type {
  AwsDiscovery,
  Environment,
} from "@/modules/environment-management/model/types";
vi.mock("@/shared/auth/auth-provider", () => ({
  useAuth: () => ({ identity: engineer }),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/modules/environment-management/services/environments", () => ({
  environments: {
    metadata: vi.fn(),
    schema: vi.fn(),
    get: vi.fn(),
    list: vi.fn(),
    version: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    discoverAws: vi.fn(),
    action: vi.fn(),
  },
}));
vi.mock("@/modules/environment-management/services/cloud-connections", () => ({
  awsRegions: ["ap-south-1", "eu-west-1"],
  cloudConnections: { list: vi.fn() },
}));
import { cloudConnections } from "@/modules/environment-management/services/cloud-connections";
const discovery = {
  cloudProvider: "AWS",
  kubernetesDistribution: "EKS",
  account: { accountId: "123456789012", principalArn: "arn:test" },
  roleArn: "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
  regions: [
    {
      region: "ap-south-1",
      availabilityZones: [],
      vpcs: [
        { vpcId: "vpc-one-zone", name: "default", isDefault: true },
        { vpcId: "vpc-ready", name: "platform", isDefault: false },
      ],
      subnets: [
        {
          subnetId: "subnet-a",
          name: "private-a",
          vpcId: "vpc-one-zone",
          availabilityZone: "ap-south-1a",
          availableIpAddressCount: 100,
          mapPublicIpOnLaunch: false,
          routeTableId: "rtb-a",
          type: "PRIVATE",
          egressTarget: "nat-a",
        },
        {
          subnetId: "subnet-b",
          name: "private-b",
          vpcId: "vpc-ready",
          availabilityZone: "ap-south-1a",
          availableIpAddressCount: 90,
          mapPublicIpOnLaunch: false,
          routeTableId: "rtb-b",
          type: "PRIVATE",
          egressTarget: "nat-b",
          egressRouteActive: true,
        },
        {
          subnetId: "subnet-c",
          name: "private-c",
          vpcId: "vpc-ready",
          availabilityZone: "ap-south-1b",
          availableIpAddressCount: 80,
          mapPublicIpOnLaunch: false,
          routeTableId: "rtb-c",
          type: "PRIVATE",
          egressTarget: "nat-b",
          egressRouteActive: true,
        },
      ],
      securityGroups: [
        {
          securityGroupId: "sg-cluster",
          name: "cluster",
          description: "cluster traffic",
          vpcId: "vpc-ready",
        },
        {
          securityGroupId: "sg-node",
          name: "nodes",
          description: "node traffic",
          vpcId: "vpc-ready",
        },
      ],
      vpcEndpoints: [],
      natGateways: [
        {
          natGatewayId: "nat-b",
          vpcId: "vpc-ready",
          subnetId: "subnet-public",
          state: "available",
        },
      ],
      kmsKeys: [
        {
          aliasName: "alias/eks",
          keyArn: "arn:aws:kms:key/eks",
          eligibility: "READY",
        },
      ],
      eksClusters: [],
      ecrRepositories: [],
      serviceQuotas: [
        {
          serviceCode: "codebuild",
          quotaCode: "L-9D07B6EF",
          quotaName: "Concurrently running builds for Linux/Small environment",
          value: 1,
          adjustable: true,
        },
      ],
      ebsEncryptionByDefault: true,
    },
  ],
  iamRoles: [
    {
      roleName: "NaviganEKSClusterRole",
      roleArn: "arn:cluster",
      roleType: "CLUSTER",
      eligibility: "READY",
    },
    {
      roleName: "NaviganEKSNodeRole",
      roleArn: "arn:node",
      roleType: "NODE",
      eligibility: "READY",
    },
  ],
  provisioningRoles: [
    { roleName: "NaviganProvisioningRole", roleArn: "arn:provisioning" },
  ],
  provisioningSecrets: [
    { name: "navigan/provisioning/CUS-test", arn: "arn:secret" },
  ],
  counts: {},
  fetchedAt: "2026-09-09T12:00:00Z",
} as AwsDiscovery;

const mount = () =>
  render(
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
      <EnvironmentEditor />
    </QueryClientProvider>,
  );
async function identityFields() {
  await screen.findByRole("option", { name: /Example Corporation/ });
  fireEvent.change(screen.getByLabelText("Customer *"), {
    target: { value: customer.customerId },
  });
  fireEvent.change(screen.getByLabelText("Environment name *"), {
    target: { value: "studio-dev" },
  });
  fireEvent.change(screen.getByLabelText("Environment type *"), {
    target: { value: "DEV" },
  });
  fireEvent.change(screen.getByLabelText(/^Cost center/), {
    target: { value: "CC-123" },
  });
}
async function connect() {
  await identityFields();
  fireEvent.click(
    screen.getByRole("button", { name: "Advanced: legacy manual discovery" }),
  );
  fireEvent.change(screen.getByLabelText(/^AWS account ID/), {
    target: { value: "123456789012" },
  });
  fireEvent.change(screen.getByLabelText(/^Discovery role ARN/), {
    target: { value: discovery.roleArn },
  });
  fireEvent.change(screen.getByLabelText(/^External ID/), {
    target: { value: "fixture-external-id" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Check account readiness" }),
  );
  await screen.findByText(/AWS account 123456789012 connected/);
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(cloudConnections.list).mockResolvedValue([]);
  vi.spyOn(apiClient, "get").mockResolvedValue({
    data: {
      items: [{ ...customer, status: "ACTIVE" }],
      pagination: { page: 0, pageSize: 50, totalElements: 1, totalPages: 1 },
    },
  });
  vi.mocked(environments.metadata).mockResolvedValue({
    environmentTypes: ["DEV", "UAT"],
    distributions: [],
  });
  vi.mocked(environments.schema).mockResolvedValue({ type: "object" });
  vi.mocked(environments.discoverAws).mockResolvedValue(discovery);
  vi.mocked(environments.create).mockResolvedValue({
    environmentId: "ENV-studio",
    version: 1,
  } as never);
});
describe("Environment setup studio preserves workflow", () => {
  it("retains the shared title and saves an incomplete draft without calling discovery or submit", async () => {
    mount();
    expect(
      screen.getByRole("heading", { name: "Create environment" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Back to environments" }),
    ).toHaveAttribute("href", "/environments");
    await identityFields();
    expect(
      screen.getByRole("link", { name: "Download guided AWS account setup" }),
    ).toHaveAttribute(
      "href",
      "/downloads/navigan-aws-account-setup-v1.0.0.zip",
    );
    expect(screen.getByLabelText("Guided AWS account setup")).toHaveTextContent(
      "The preview does not apply changes.",
    );
    expect(
      screen.queryByRole("button", { name: "Review and Submit" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save as Draft" }));
    await waitFor(() => expect(environments.create).toHaveBeenCalledTimes(1));
    expect(environments.create).toHaveBeenCalledWith(
      expect.objectContaining({
        customerId: customer.customerId,
        environmentName: "studio-dev",
        configuration: { tags: { CostCenter: "CC-123" } },
      }),
      expect.objectContaining({ key: expect.any(String) }),
    );
    expect(environments.discoverAws).not.toHaveBeenCalled();
    expect(environments.action).not.toHaveBeenCalled();
  });
  it("renders readiness from the same account discovery and hides stale evidence after changing the connection", async () => {
    vi.mocked(environments.discoverAws).mockResolvedValue({
      ...discovery,
      onboardingReadiness: {
        schemaVersion: "1.0",
        customerId: customer.customerId,
        accountId: discovery.account.accountId,
        roleArn: discovery.roleArn,
        fetchedAt: discovery.fetchedAt,
        status: "BLOCKED",
        checks: [
          {
            code: "FARGATE_ON_DEMAND_QUOTA",
            group: "Account plan & quotas",
            scope: "REGION",
            region: "ap-south-1",
            status: "BLOCKED",
            message: "Applied quota insufficient",
            action: "Verify Fargate quota",
          },
        ],
      },
    });
    mount();
    await connect();
    expect(
      screen.getByRole("heading", { name: "Consolidated account readiness" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Applied quota insufficient")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    fireEvent.change(screen.getByLabelText(/^External ID/), {
      target: { value: "changed-external-id" },
    });
    expect(
      screen.queryByRole("heading", { name: "Consolidated account readiness" }),
    ).not.toBeInTheDocument();
  });
  it("opens discovered infrastructure, keeps selections on collapse, and only enables review after applying", async () => {
    const { container } = mount();
    await connect();
    expect(environments.discoverAws).toHaveBeenCalledWith(
      expect.objectContaining({
        customerId: customer.customerId,
        accountId: "123456789012",
        regions: ["ap-south-1"],
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Select infrastructure" }),
    );
    const panel = container.querySelector<HTMLDetailsElement>(
      "details.environment-studio-infrastructure",
    )!;
    expect(panel.open).toBe(true);
    expect(
      screen.getByRole("button", { name: "Apply selected baseline" }),
    ).toBeDisabled();
    const vpc = screen.getByLabelText("VPC *");
    expect(vpc).toHaveValue("");
    fireEvent.change(vpc, { target: { value: "vpc-ready" } });
    fireEvent.click(
      screen.getByRole("button", {
        name: "Select suggested NAT-routed subnets",
      }),
    );
    const clusterGroup = screen.getByLabelText(
      "Add Cluster security groups *",
      {
        selector: "select",
      },
    );
    const nodeGroup = screen.getByLabelText("Add Node security groups *", {
      selector: "select",
    });
    fireEvent.change(clusterGroup, { target: { value: "sg-cluster" } });
    fireEvent.change(nodeGroup, { target: { value: "sg-node" } });
    expect(
      screen.getByRole("button", { name: "Apply selected baseline" }),
    ).toBeEnabled();
    fireEvent.click(
      screen.getByRole("button", { name: "Apply selected baseline" }),
    );
    expect(environments.create).not.toHaveBeenCalled();
    expect(environments.action).not.toHaveBeenCalled();
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      value: vi.fn(),
    });
    expect(
      screen.getByRole("heading", { name: "Confirm the environment baseline" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Submit for Review" }));
    await waitFor(() =>
      expect(environments.action).toHaveBeenCalledWith(
        "ENV-studio",
        "submit",
        { version: 1, comments: "Submitted from environment review." },
        expect.objectContaining({ version: 1, key: expect.any(String) }),
      ),
    );
  });
  it("shows discovery errors in the connection panel without enabling review", async () => {
    vi.mocked(environments.discoverAws).mockRejectedValue(
      new Error("Read-only discovery unavailable"),
    );
    mount();
    await identityFields();
    fireEvent.click(
      screen.getByRole("button", { name: "Advanced: legacy manual discovery" }),
    );
    fireEvent.change(screen.getByLabelText(/^AWS account ID/), {
      target: { value: "123456789012" },
    });
    fireEvent.change(screen.getByLabelText(/^Discovery role ARN/), {
      target: { value: discovery.roleArn },
    });
    fireEvent.change(screen.getByLabelText(/^External ID/), {
      target: { value: "fixture-external-id" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Check account readiness" }),
    );
    await screen.findByText("Read-only discovery unavailable");
    expect(
      screen.queryByRole("button", { name: "Review and Submit" }),
    ).not.toBeInTheDocument();
    expect(environments.create).not.toHaveBeenCalled();
  });
});

it("shows both deployed callers for administrator review and clears stale account evidence", async () => {
  vi.mocked(environments.discoverAws).mockResolvedValueOnce({
    ...discovery,
    connectorTrust: {
      accountId: discovery.account.accountId,
      customerId: customer.customerId,
      automatic: "NOT_LISTED",
      manual: "LISTED",
      roles: {
        automatic: "arn:aws:iam::111111111111:role/Auto",
        manual: "arn:aws:iam::111111111111:role/Manual",
      },
    },
  });
  mount();
  await connect();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  const review = screen.getByLabelText("Installer trust review");
  expect(review).toHaveTextContent("Not listed");
  expect(review).toHaveTextContent("Listed in trust");
  expect(review).not.toHaveTextContent("fixture-external-id");
  fireEvent.change(screen.getByLabelText(/^AWS account ID/), {
    target: { value: "222222222222" },
  });
  expect(screen.queryByLabelText("Installer trust review")).toBeNull();
});

it("reuses a verified customer connection without revealing or submitting External ID or role fields", async () => {
  const connectionId = "CAC-" + "a".repeat(32);
  vi.mocked(cloudConnections.list).mockResolvedValue([
    {
      connectionId,
      customerId: customer.customerId,
      cloudProvider: "AWS",
      accountId: "123456789012",
      roleArn: discovery.roleArn,
      defaultRegion: "ap-south-1",
      status: "VERIFIED",
      verifiedAt: "2026-12-28T00:00:00Z",
    },
  ]);
  mount();
  await identityFields();
  await screen.findByRole("option", { name: "123456789012 · Connected" });
  expect(
    screen.queryByLabelText(/^Discovery role ARN/),
  ).not.toBeInTheDocument();
  expect(screen.queryByLabelText(/^External ID/)).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText(/Connected AWS account/), {
    target: { value: connectionId },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Check account readiness" }),
  );
  await screen.findByText(/AWS account 123456789012 connected/);
  expect(environments.discoverAws).toHaveBeenCalledWith({
    customerId: customer.customerId,
    connectionId,
    regions: ["ap-south-1"],
  });
});

it("uses the immutable approved snapshot even when activation increments the environment row version", async () => {
  const id = "ENV-approved";
  const configuration = baselineFrom(
    discovery,
    {
      vpcId: "vpc-ready",
      subnetIds: ["subnet-b", "subnet-c"],
      clusterSecurityGroupIds: ["sg-cluster"],
      nodeSecurityGroupIds: ["sg-node"],
      clusterRoleArn: "arn:cluster",
      nodeRoleArn: "arn:node",
      kmsKeyArn: "arn:aws:kms:key/eks",
      egressMode: "NAT",
    },
    "DEV",
    "owner",
    "CC-123",
  );
  const current = {
    environmentId: id,
    customerId: customer.customerId,
    environmentName: "Approved baseline",
    status: "ACTIVE",
    approvedStatus: "ACTIVE",
    approvedVersion: 4,
    version: 5,
    cloudProvider: "AWS",
    kubernetesDistribution: "EKS",
    configuration: {},
  } as Environment;
  const snapshot = {
    ...current,
    status: "APPROVED",
    version: 4,
    configuration,
  } as Environment;
  vi.mocked(environments.list).mockResolvedValue({
    items: [current],
    pagination: { page: 0, pageSize: 50, totalPages: 1, totalElements: 1 },
  });
  vi.mocked(environments.get).mockResolvedValue(current);
  vi.mocked(environments.version).mockResolvedValue(snapshot);
  mount();
  await connect();
  fireEvent.click(
    screen.getByRole("button", { name: "Select infrastructure" }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Reuse approved baseline" }),
  );
  await screen.findByRole("option", { name: "Approved baseline · v4" });
  fireEvent.change(screen.getByLabelText("Approved environment"), {
    target: { value: id },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Check and select approved resources" }),
  );
  await waitFor(() =>
    expect(screen.getByLabelText("VPC *")).toHaveValue("vpc-ready"),
  );
  expect(environments.version).toHaveBeenCalledWith(id, 4);
  expect(environments.get).toHaveBeenCalledTimes(2);
  expect(
    screen.getByRole("button", { name: "Apply selected baseline" }),
  ).toBeEnabled();
});
