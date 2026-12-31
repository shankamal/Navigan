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
import { ApiError, apiClient } from "@/shared/api/client";
import { environments } from "@/modules/environment-management/services/environments";
import { engineer, customer } from "./fixtures";
import { baselineFrom } from "@/modules/environment-management/components/aws-discovery-panel";
import type {
  AwsDiscovery,
  BootstrapRemediation,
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
    requestBootstrapRemediation: vi.fn(),
    getBootstrapRemediation: vi.fn(),
  },
}));
vi.mock("@/modules/environment-management/services/cloud-connections", () => ({
  awsRegions: ["ap-south-1", "eu-west-1"],
  cloudConnections: { list: vi.fn() },
}));
import { cloudConnections } from "@/modules/environment-management/services/cloud-connections";
import discoveryFixture from "./fixtures/onboarding-discovery.json";
const discovery = discoveryFixture as AwsDiscovery;

const mount = (id?: string) =>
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
      <EnvironmentEditor id={id} />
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
const connectionId = "CAC-" + "a".repeat(32);
const verifiedAccount = {
  connectionId,
  customerId: customer.customerId,
  cloudProvider: "AWS" as const,
  accountId: "123456789012",
  roleArn: discovery.roleArn,
  defaultRegion: "ap-south-1",
  status: "VERIFIED" as const,
  verifiedAt: "2026-12-28T00:00:00Z",
};
async function selectVerifiedAccount() {
  await screen.findByRole("option", { name: "123456789012 · Connected" });
  fireEvent.change(screen.getByLabelText(/Connected AWS account/), {
    target: { value: connectionId },
  });
}
async function connect() {
  await identityFields();
  await selectVerifiedAccount();
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
  await screen.findByText(/AWS account 123456789012 connected/);
}
beforeEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
  vi.mocked(cloudConnections.list).mockResolvedValue([verifiedAccount]);
  vi.spyOn(apiClient, "get").mockImplementation(async (url) => ({
    data: String(url).endsWith("/execution")
      ? { enabled: false, status: "UNAVAILABLE" }
      : {
          items: [{ ...customer, status: "ACTIVE" }],
          pagination: {
            page: 0,
            pageSize: 50,
            totalElements: 1,
            totalPages: 1,
          },
        },
  }));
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
      screen.queryByRole("link", { name: "Download guided AWS account setup" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: "Advanced: legacy manual discovery",
      }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Manage cloud accounts" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Review environment" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save draft & exit" }));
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
    fireEvent.change(screen.getByLabelText(/Connected AWS account/), {
      target: { value: "" },
    });
    expect(
      screen.queryByRole("heading", { name: "Consolidated account readiness" }),
    ).not.toBeInTheDocument();
  });
  it("opens infrastructure as a separate stage, keeps selections on Back, and only enables review after all selections pass", async () => {
    const { container } = mount();
    await connect();
    expect(environments.discoverAws).toHaveBeenCalledWith(
      expect.objectContaining({
        customerId: customer.customerId,
        connectionId,
        regions: ["ap-south-1"],
      }),
    );
    expect(
      screen.queryByRole("button", { name: "Review environment" }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Select infrastructure" }),
    );
    expect(
      container.querySelector("section.wizard-infrastructure-stage"),
    ).toBeVisible();
    expect(
      screen
        .getAllByRole("listitem")
        .filter((item) => item.closest(".environment-stepper")),
    ).toHaveLength(4);
    expect(
      screen.getByRole("button", { name: "Review environment" }),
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
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Select infrastructure" }),
    );
    expect(vpc).toHaveValue("vpc-ready");
    expect(
      screen.getByRole("button", { name: "Review environment" }),
    ).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Review environment" }));
    expect(environments.create).not.toHaveBeenCalled();
    expect(environments.action).not.toHaveBeenCalled();
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      value: vi.fn(),
    });
    expect(
      screen.getByRole("heading", { name: "Confirm the environment baseline" }),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Submit for approval" }),
    );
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
    await selectVerifiedAccount();
    fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
    await screen.findByText("Read-only discovery unavailable");
    expect(
      screen.queryByRole("button", { name: "Review environment" }),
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
  fireEvent.change(screen.getByLabelText(/Connected AWS account/), {
    target: { value: "" },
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
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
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
    screen.getByRole("button", { name: "Review environment" }),
  ).toBeEnabled();
});

it("does not fall back to manual discovery when the customer has no verified account", async () => {
  vi.mocked(cloudConnections.list).mockResolvedValue([]);
  mount();
  await identityFields();
  await screen.findByText(/No verified AWS accounts for this customer/);
  expect(
    screen.getByRole("button", { name: "Check readiness" }),
  ).toBeDisabled();
  expect(screen.queryByLabelText(/^External ID/)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Manage cloud accounts" }),
  ).not.toBeInTheDocument();
});

const requestId = "BRQ-" + "b".repeat(32);
const bootstrapRequest = {
  requestId,
  customerId: customer.customerId,
  accountId: discovery.account.accountId,
  region: "ap-south-1",
  discoveryRoleArn: discovery.roleArn,
  status: "REQUESTED",
  version: 1,
} as BootstrapRemediation;

it("reuses unchanged discovery on Back and Continue, and rechecks explicitly", async () => {
  mount();
  await connect();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
  await screen.findByText(/AWS account 123456789012 connected/);
  expect(environments.discoverAws).toHaveBeenCalledTimes(1);
  fireEvent.click(
    screen.getByRole("button", { name: "Refresh AWS inventory" }),
  );
  await waitFor(() =>
    expect(environments.discoverAws).toHaveBeenCalledTimes(2),
  );
  expect(environments.action).not.toHaveBeenCalled();
});

it("resumes an already-open bootstrap request, tracks approval separately and prevents cross-account display", async () => {
  vi.mocked(environments.discoverAws).mockResolvedValue({
    ...discovery,
    iamRoles: [],
    provisioningRoles: [],
  });
  vi.mocked(environments.requestBootstrapRemediation).mockRejectedValue(
    new ApiError("Already open", 409, "REMEDIATION_ALREADY_OPEN", undefined, {
      requestId,
    }),
  );
  vi.mocked(environments.getBootstrapRemediation).mockResolvedValue(
    bootstrapRequest,
  );
  mount();
  await connect();
  fireEvent.click(
    screen.getByRole("button", { name: "Resolve prerequisites" }),
  );
  fireEvent.click(screen.getByLabelText(/Platform-assisted setup/));
  fireEvent.click(screen.getByLabelText(/I confirm that I am requesting/));
  fireEvent.click(
    screen.getByRole("button", { name: "Request bootstrap approval" }),
  );
  await screen.findByText("Awaiting Platform Architect approval");
  expect(environments.getBootstrapRemediation).toHaveBeenCalledWith(requestId);
  expect(environments.requestBootstrapRemediation).toHaveBeenCalledTimes(1);
  expect(
    screen.queryByRole("button", { name: "Review environment" }),
  ).not.toBeInTheDocument();
  expect(environments.action).not.toHaveBeenCalled();
  vi.mocked(environments.getBootstrapRemediation).mockResolvedValue({
    ...bootstrapRequest,
    status: "APPROVED",
    version: 2,
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Refresh request status" }),
  );
  await screen.findByText("Approved for planning only");
  expect(
    await screen.findByText("Next: prepare the approved bootstrap plan"),
  ).toBeVisible();
  const instructions = screen
    .getByText("Administrator setup instructions")
    .closest("summary")!;
  expect(instructions).toBeVisible();
  const disclosure = instructions.closest("details")!;
  expect(disclosure).not.toHaveAttribute("open");
  fireEvent.click(instructions);
  expect(disclosure).toHaveAttribute("open");
  expect(
    within(disclosure).getByRole("link", {
      name: "Download bootstrap v1.1.9",
    }),
  ).toHaveClass("button", "button-secondary");
  expect(
    screen.queryByRole("button", { name: "Generate Terraform plan" }),
  ).not.toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Preview infrastructure" }),
  );
  expect(
    screen.getByRole("button", { name: "Review environment" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  vi.mocked(environments.getBootstrapRemediation).mockResolvedValue({
    ...bootstrapRequest,
    accountId: "999999999999",
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Refresh request status" }),
  );
  await screen.findByText(/Request status unavailable or does not match/);
  expect(
    screen.queryByText("Approved for planning only"),
  ).not.toBeInTheDocument();
});

it("restores a request in the same browser tab or loads a known request ID without creating another", async () => {
  vi.mocked(environments.getBootstrapRemediation).mockResolvedValue(
    bootstrapRequest,
  );
  const first = mount();
  await connect();
  fireEvent.click(screen.getByText("Resume an existing bootstrap request"));
  fireEvent.change(screen.getByLabelText("Request ID"), {
    target: { value: requestId },
  });
  fireEvent.click(screen.getByRole("button", { name: "Check request" }));
  await screen.findByText("Awaiting Platform Architect approval");
  first.unmount();
  mount();
  await connect();
  await screen.findByText("Awaiting Platform Architect approval");
  expect(environments.requestBootstrapRemediation).not.toHaveBeenCalled();
});

it("saves only a scoped non-secret bootstrap reference in a draft and resumes it without browser storage", async () => {
  vi.mocked(environments.getBootstrapRemediation).mockResolvedValue(
    bootstrapRequest,
  );
  const first = mount();
  await connect();
  fireEvent.click(screen.getByText("Resume an existing bootstrap request"));
  fireEvent.change(screen.getByLabelText("Request ID"), {
    target: { value: requestId },
  });
  fireEvent.click(screen.getByRole("button", { name: "Check request" }));
  await screen.findByText("Awaiting Platform Architect approval");
  fireEvent.click(screen.getByRole("button", { name: "Save draft & exit" }));
  await waitFor(() => expect(environments.create).toHaveBeenCalledTimes(1));
  const configuration = vi.mocked(environments.create).mock.calls[0][0]
    .configuration;
  expect(configuration).toMatchObject({
    tags: { CostCenter: "CC-123" },
    extensions: {
      bootstrapRequest: {
        requestId,
        customerId: customer.customerId,
        connectionId,
        accountId: discovery.account.accountId,
        region: "ap-south-1",
        roleArn: discovery.roleArn,
      },
    },
  });
  first.unmount();
  sessionStorage.clear();
  vi.mocked(environments.get).mockResolvedValue({
    environmentId: "ENV-studio",
    customerId: customer.customerId,
    customerName: customer.name,
    environmentName: "studio-dev",
    environmentType: "DEV",
    cloudProvider: "AWS",
    kubernetesDistribution: "EKS",
    version: 1,
    status: "DRAFT",
    configurationSchemaVersion: "1.0",
    configuration,
  } as Environment);
  mount("ENV-studio");
  await screen.findByRole("option", { name: "123456789012 · Connected" });
  expect(screen.getByLabelText(/Connected AWS account/)).toHaveValue(
    connectionId,
  );
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
  await screen.findByText("Awaiting Platform Architect approval");
  expect(environments.action).not.toHaveBeenCalled();
  expect(environments.requestBootstrapRemediation).not.toHaveBeenCalled();
});

it("saves an incomplete infrastructure choice and restores it without substituting resources", async () => {
  const first = mount();
  await connect();
  fireEvent.click(
    screen.getByRole("button", { name: "Select infrastructure" }),
  );
  fireEvent.change(screen.getByLabelText("VPC *"), {
    target: { value: "vpc-ready" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Select suggested NAT-routed subnets" }),
  );
  fireEvent.change(
    screen.getByLabelText("Add Cluster security groups *", {
      selector: "select",
    }),
    { target: { value: "sg-cluster" } },
  );
  expect(
    screen.getByRole("button", { name: "Review environment" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Save draft & exit" }));
  await waitFor(() => expect(environments.create).toHaveBeenCalledTimes(1));
  const configuration = vi.mocked(environments.create).mock.calls[0][0]
    .configuration;
  expect(configuration).toMatchObject({
    extensions: {
      wizardDraft: {
        customerId: customer.customerId,
        accountId: discovery.account.accountId,
        connectionId,
        region: "ap-south-1",
        selection: {
          vpcId: "vpc-ready",
          subnetIds: ["subnet-b", "subnet-c"],
          clusterSecurityGroupIds: ["sg-cluster"],
        },
      },
    },
  });
  expect(JSON.stringify(configuration)).not.toMatch(/externalId/i);
  expect(configuration.network).toBeUndefined();
  first.unmount();
  sessionStorage.clear();
  vi.mocked(environments.get).mockResolvedValue({
    environmentId: "ENV-studio",
    customerId: customer.customerId,
    customerName: customer.name,
    environmentName: "studio-dev",
    environmentType: "DEV",
    cloudProvider: "AWS",
    kubernetesDistribution: "EKS",
    version: 1,
    status: "DRAFT",
    configurationSchemaVersion: "1.0",
    configuration,
  } as Environment);
  mount("ENV-studio");
  await screen.findByRole("option", { name: "123456789012 · Connected" });
  expect(screen.getByLabelText(/Connected AWS account/)).toHaveValue(
    connectionId,
  );
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
  await screen.findByText(/AWS account 123456789012 connected/);
  fireEvent.click(
    screen.getByRole("button", { name: "Select infrastructure" }),
  );
  expect(screen.getByLabelText("VPC *")).toHaveValue("vpc-ready");
  expect(
    screen.getByRole("button", { name: "Review environment" }),
  ).toBeDisabled();
  expect(environments.action).not.toHaveBeenCalled();
});

it("restores the exact existing baseline and reviews against the approved version", async () => {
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
  const env = {
    environmentId: "ENV-revision",
    customerId: customer.customerId,
    customerName: customer.name,
    environmentName: "revision-dev",
    environmentType: "DEV",
    cloudProvider: "AWS",
    kubernetesDistribution: "EKS",
    status: "DRAFT",
    approvedStatus: "ACTIVE",
    approvedVersion: 4,
    version: 6,
    configurationSchemaVersion: "1.0",
    configuration,
  } as Environment;
  vi.mocked(environments.get).mockResolvedValue(env);
  vi.mocked(environments.version).mockResolvedValue({
    ...env,
    version: 4,
    status: "APPROVED",
  });
  mount(env.environmentId);
  await screen.findByRole("option", { name: "123456789012 · Connected" });
  await waitFor(() =>
    expect(screen.getByLabelText(/Connected AWS account/)).toHaveValue(
      connectionId,
    ),
  );
  fireEvent.change(screen.getByLabelText(/^Cost center/), {
    target: { value: "CC-456" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Check readiness" }));
  await screen.findByText(/AWS account 123456789012 connected/);
  fireEvent.click(
    screen.getByRole("button", { name: "Select infrastructure" }),
  );
  expect(screen.getByLabelText("VPC *")).toHaveValue("vpc-ready");
  expect(
    screen.getByRole("button", { name: "Review environment" }),
  ).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Review environment" }));
  await screen.findByRole("region", { name: "Configuration changes" });
  expect(environments.version).toHaveBeenCalledWith(env.environmentId, 4);
  const diff = screen.getByRole("region", { name: "Configuration changes" });
  expect(within(diff).getByText("CC-123")).toBeInTheDocument();
  expect(within(diff).getByText("CC-456")).toBeInTheDocument();
  expect(environments.action).not.toHaveBeenCalled();
});

it("keeps review gated despite valid infrastructure selections when account provisioning is missing", async () => {
  vi.mocked(environments.discoverAws).mockResolvedValue({
    ...discovery,
    provisioningSecrets: [],
  });
  vi.mocked(environments.getBootstrapRemediation).mockResolvedValue({
    ...bootstrapRequest,
    status: "APPROVED",
    version: 2,
  });
  mount();
  await connect();
  fireEvent.click(screen.getByText("Resume an existing bootstrap request"));
  fireEvent.change(screen.getByLabelText("Request ID"), {
    target: { value: requestId },
  });
  fireEvent.click(screen.getByRole("button", { name: "Check request" }));
  await screen.findByText("Approved for planning only");
  fireEvent.click(
    screen.getByRole("button", { name: "Preview infrastructure" }),
  );
  fireEvent.change(screen.getByLabelText("VPC *"), {
    target: { value: "vpc-ready" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Select suggested NAT-routed subnets" }),
  );
  fireEvent.change(
    screen.getByLabelText("Add Cluster security groups *", {
      selector: "select",
    }),
    { target: { value: "sg-cluster" } },
  );
  fireEvent.change(
    screen.getByLabelText("Add Node security groups *", { selector: "select" }),
    { target: { value: "sg-node" } },
  );
  expect(
    screen.getByText(
      "Account prerequisites are incomplete. Return to Account readiness before review.",
    ),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Review environment" }),
  ).toBeDisabled();
  expect(environments.action).not.toHaveBeenCalled();
  expect(environments.create).not.toHaveBeenCalled();
});
