// Browser UI checks with synthetic Cognito sessions and intercepted API fixtures.
// Never uses live credentials or calls the production API.
import { chromium } from "playwright";
import { readFile, mkdir } from "node:fs/promises";
import assert from "node:assert/strict";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_EXECUTABLE
    ? { executablePath: process.env.CHROMIUM_EXECUTABLE }
    : {}),
});
const dist = { AWS: "EKS", AZURE: "AKS", GCP: "GKE", OCI: "OKE" };
const rows = Object.entries(dist).map(([provider, distribution], i) => ({
  environmentId: `ENV-demo-${i}`,
  customerId: "CUS-demo",
  customerName: "Example Industries",
  cloudProvider: provider,
  kubernetesDistribution: distribution,
  environmentName: `Production ${distribution}`,
  environmentType: "PROD",
  status: ["ACTIVE", "DRAFT", "SUBMITTED", "UNDER_REVIEW"][i],
  version: 1,
  approvedVersion: i ? null : 1,
  createdAt: "2026-09-07T10:00:00Z",
  updatedAt: "2026-09-07T10:00:00Z",
  description: "Approved infrastructure baseline",
  configurationSchemaVersion: "1.0",
  configuration: {
    location: { region: provider === "AWS" ? "ap-south-1" : "example-region" },
  },
  workflow: {},
  createdBy: "browser-test",
}));
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const errors = [];
let reviewer = false;
const guidedId = "ENV-v2";
const guidedActions = [];
page.on("pageerror", (e) => errors.push(e.message));
const base = process.env.TEST_BASE_URL || "http://127.0.0.1:3101";
const customer = {
  customerId: "CUS-demo",
  name: "Example Industries",
  status: "ACTIVE",
  version: 1,
  cloudProviders: Object.keys(dist),
  onboardingRequestId: "ONB-fixture",
  contacts: [],
};
const discovery = JSON.parse(
  await readFile("tests/fixtures/onboarding-discovery.json", "utf8"),
);
// Use references that also satisfy the EKS configuration schema.
const inventory = discovery.regions[0];
inventory.kubernetesVersions = [
  { version: "1.35", support: "STANDARD_SUPPORT", default: true },
];
for (const resource of [
  ...inventory.vpcs,
  ...inventory.subnets,
  ...inventory.securityGroups,
  ...inventory.natGateways,
]) {
  if (resource.vpcId === "vpc-ready") resource.vpcId = "vpc-abc";
}
inventory.securityGroups[0].securityGroupId = "sg-ac";
inventory.securityGroups[1].securityGroupId = "sg-bd";
inventory.kmsKeys[0].keyArn = "arn:aws:kms:ap-south-1:123456789012:key/abcd";
for (const role of [...discovery.iamRoles, ...discovery.provisioningRoles])
  role.roleArn = "arn:aws:iam::123456789012:role/" + role.roleName;
discovery.provisioningSecrets[0].name =
  "navigan/provisioning/CUS-demo/123456789012/external-id";
discovery.counts = {
  vpcs: inventory.vpcs.length,
  subnets: inventory.subnets.length,
  securityGroups: inventory.securityGroups.length,
  kmsKeys: 1,
  roles: discovery.iamRoles.length,
  provisioningRoles: 1,
  provisioningSecrets: 1,
};
discovery.onboardingReadiness = {
  schemaVersion: "1.0",
  customerId: customer.customerId,
  accountId: discovery.account.accountId,
  roleArn: discovery.roleArn,
  fetchedAt: discovery.fetchedAt,
  status: "REVIEW_REQUIRED",
  checks: [
    {
      code: "IDENTITY",
      group: "Identity & trust",
      scope: "ACCOUNT",
      status: "VERIFIED",
      message: "Discovery role session verified",
      action: "Preserve customer trust",
    },
    {
      code: "NETWORK",
      group: "Network & endpoints",
      scope: "REGION",
      status: "UNKNOWN",
      message: "Same-network access requires verification",
      action: "Review routes and endpoint policies",
    },
    {
      code: "QUOTA",
      group: "Fargate executor",
      scope: "REGION",
      status: "OBSERVED",
      message: "Applied quota observed",
      action: "Verify live capacity before bootstrap",
    },
  ],
};

try {
  const response = await page.request.get(base + "/api/runtime-config");
  assert.equal(
    response.status(),
    200,
    "Browser fixture requires valid public runtime settings.",
  );
  const { oidcClientId, oidcAuthority } = await response.json();
  assert.ok(
    oidcClientId && oidcAuthority,
    "Browser fixture requires configured Cognito identity.",
  );
  await page.addInitScript(
    ({ oidcClientId, oidcAuthority }) => {
      const reviewing = sessionStorage.getItem("review-fixture") === "true";
      const claims = {
        sub: reviewing ? "architect-test" : "browser-test",
        username: "browser-test",
        roles: JSON.stringify([
          reviewing ? "PLATFORM_ARCHITECT" : "CLOUD_ENGINEER",
        ]),
        customer_ids: "[]",
        platform_scope: "true",
        customer_create: "true",
        exp: Math.floor(Date.now() / 1000) + 3600,
        iat: Math.floor(Date.now() / 1000),
        auth_time: Math.floor(Date.now() / 1000),
        iss: oidcAuthority,
      };
      const token = (use) =>
        [
          btoa(JSON.stringify({ alg: "RS256", typ: "JWT" })),
          btoa(
            JSON.stringify({
              ...claims,
              token_use: use,
              aud: oidcClientId,
              client_id: oidcClientId,
              email: "preview@example.com",
              name: "Preview Engineer",
            }),
          ),
          "synthetic-test-signature",
        ].join(".");
      const prefix = "CognitoIdentityServiceProvider." + oidcClientId;
      sessionStorage.setItem(prefix + ".LastAuthUser", "browser-test");
      sessionStorage.setItem(
        prefix + ".browser-test.accessToken",
        token("access"),
      );
      sessionStorage.setItem(prefix + ".browser-test.idToken", token("id"));
      sessionStorage.setItem(prefix + ".browser-test.clockDrift", "0");
    },
    { oidcClientId, oidcAuthority },
  );
  const pagination = (items) => ({
    items,
    pagination: {
      page: 0,
      pageSize: 20,
      totalElements: items.length,
      totalPages: 1,
    },
  });
  await page.route("https://**/*", (route) => route.abort());
  await page.route("**/api/platform/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/platform", "");
    let data;
    if (path === "/access/me")
      data = {
        user: {
          userId: reviewer ? "architect-test" : "browser-test",
          displayName: reviewer ? "Preview Architect" : "Preview Engineer",
        },
        authorizationRevision: 1,
        privileges: reviewer
          ? [
              "environment.view",
              "environment.approve",
              "environment.activate",
              "customer.view",
            ]
          : [
              "environment.view",
              "environment.create",
              "environment.edit",
              "environment.submit",
              "customer.view",
            ],
        scopes: [{ type: "PLATFORM" }],
        source: "DYNAMIC",
      };
    else if (path === "/customers") data = pagination([customer]);
    else if (path === "/customers/CUS-demo") data = customer;
    else if (path === "/environments/cloud-connections")
      data = {
        items: [
          {
            connectionId: "CAC-" + "a".repeat(32),
            customerId: "CUS-demo",
            cloudProvider: "AWS",
            accountId: "123456789012",
            roleArn: "arn:aws:iam::123456789012:role/NaviganDiscoveryRole",
            defaultRegion: "ap-south-1",
            status: "VERIFIED",
            verifiedAt: "2026-12-28T00:00:00Z",
          },
        ],
        legacyCandidates: [
          {
            customerId: "CUS-demo",
            cloudProvider: "AWS",
            accountId: "222222222222",
            defaultRegion: "ap-south-1",
            regions: ["ap-south-1"],
            environmentCount: 1,
          },
        ],
      };
    else if (
      path === "/environments/discover/aws" &&
      route.request().method() === "POST"
    ) {
      assert.deepEqual(route.request().postDataJSON(), {
        customerId: "CUS-demo",
        connectionId: "CAC-" + "a".repeat(32),
        regions: ["ap-south-1"],
        ...(["/environment-v2", "/environment-v2/new"].includes(
          new URL(page.url()).pathname,
        )
          ? { inventoryOnly: true }
          : {}),
      });
      data = discovery;
    } else if (path === "/environments/metadata")
      data = {
        environmentTypes: ["DEV", "TEST", "PROD"],
        distributions: Object.entries(dist).map(
          ([cloudProvider, kubernetesDistribution]) => ({
            cloudProvider,
            kubernetesDistribution,
            schemaVersions: ["1.0"],
          }),
        ),
      };
    else if (path.startsWith("/environments/configuration-schemas/")) {
      const distribution = path.split("/")[3];
      data = JSON.parse(
        await readFile(
          `../src/navigan/modules/environment_management/schemas/${distribution.toLowerCase()}-1.0.json`,
          "utf8",
        ),
      );
    } else if (
      path === "/environments" &&
      route.request().method() === "POST"
    ) {
      const input = route.request().postDataJSON();
      const row = {
        ...rows[0],
        ...input,
        environmentId:
          input.configuration.extensions?.creationWorkflow === "environment-v2"
            ? guidedId
            : "ENV-created",
        status: "DRAFT",
        approvedVersion: null,
      };
      if (row.environmentId === guidedId) {
        assert.ok(route.request().headers()["idempotency-key"]);
        assert.equal(
          input.configuration.extensions.wizardDraft.selection.vpcId,
          "vpc-abc",
        );
        assert.equal(
          input.configuration.extensions.creationConnectionId,
          "CAC-" + "a".repeat(32),
        );
        guidedActions.push("draft");
      }
      rows.push(row);
      return route.fulfill({ status: 201, json: row });
    } else if (path === "/environments/summary") {
      data = {
        total: rows.length,
        byStatus: Object.fromEntries(
          Object.entries(Object.groupBy(rows, (row) => row.status)).map(
            ([key, group]) => [key, group.length],
          ),
        ),
        byProvider: Object.fromEntries(
          Object.entries(Object.groupBy(rows, (row) => row.cloudProvider)).map(
            ([key, group]) => [key, group.length],
          ),
        ),
      };
    } else if (path === "/environments")
      data = pagination(
        rows.filter(
          (row) =>
            (!url.searchParams.get("status") ||
              row.status === url.searchParams.get("status")) &&
            (!url.searchParams.get("creationWorkflow") ||
              row.configuration?.extensions?.creationWorkflow ===
                url.searchParams.get("creationWorkflow")) &&
            (!url.searchParams.get("cloudProvider") ||
              row.cloudProvider === url.searchParams.get("cloudProvider")),
        ),
      );
    else {
      const [, , id, kind] = path.split("/");
      const row = rows.find((r) => r.environmentId === id);
      if (id === guidedId && route.request().method() !== "GET") {
        const body = route.request().postDataJSON();
        assert.equal(body.version, row.version);
        assert.equal(
          route.request().headers()["if-match"],
          String(row.version),
        );
        assert.ok(route.request().headers()["idempotency-key"]);
        guidedActions.push(kind || "update");
        if (!kind) {
          assert.equal(route.request().method(), "PUT");
          assert.equal(row.status, "DRAFT");
          assert.equal(body.configuration.extensions.wizardDraft, undefined);
          assert.equal(
            body.configuration.extensions.creationWorkflow,
            "environment-v2",
          );
          assert.equal(body.configuration.tags.CostCenter, "CC-123");
          Object.assign(row, body);
        } else {
          const [expected, next] = {
            submit: ["DRAFT", "SUBMITTED"],
            approve: ["SUBMITTED", "APPROVED"],
            activate: ["APPROVED", "ACTIVE"],
          }[kind];
          assert.equal(row.status, expected);
          assert.equal(reviewer, kind !== "submit");
          row.status = next;
          if (kind === "submit")
            row.workflow = {
              submitted: { by: "browser-test", at: row.createdAt },
            };
          if (kind === "approve") row.pendingApprovedVersion = row.version + 1;
          if (kind === "activate") {
            row.approvedVersion = row.pendingApprovedVersion;
            row.pendingApprovedVersion = null;
            row.approvedStatus = "ACTIVE";
          }
        }
        row.version++;
        data = row;
      } else data = kind ? pagination([]) : row;
    }
    await route.fulfill({
      status: data ? 200 : 404,
      json: data || {
        error: {
          code: "NOT_FOUND",
          message: "Missing fixture",
          details: {},
          correlationId: "test",
        },
      },
    });
  });
  await mkdir("test-results", { recursive: true });
  await page.goto(base + "/cloud-accounts?customerId=CUS-demo");
  await page
    .getByText("Existing · verification required", { exact: true })
    .waitFor();
  await page.screenshot({
    path: "test-results/cloud-accounts-desktop.png",
    fullPage: true,
  });
  await page
    .getByRole("button", { name: "Verify existing connection" })
    .click();
  assert.equal(
    await page.getByLabel("AWS account ID", { exact: true }).inputValue(),
    "222222222222",
  );
  assert.ok(
    await page.getByRole("button", { name: "Verify and connect" }).isDisabled(),
  );
  await page.screenshot({
    path: "test-results/cloud-accounts-adopt.png",
    fullPage: true,
  });

  // Simulate a legacy setup in this browser for the very same account.
  const legacyKey =
    "navigan.bootstrap.request." +
    JSON.stringify([
      "browser-test",
      customer.customerId,
      discovery.account.accountId,
      inventory.region,
      discovery.roleArn,
      "CAC-" + "a".repeat(32),
    ]);
  const legacyRequest = "BRQ-" + "b".repeat(32);
  await page.evaluate(
    ([key, id]) => sessionStorage.setItem(key, id),
    [legacyKey, legacyRequest],
  );
  const writes = [];
  const setupCalls = [];
  const trackWrites = (request) => {
    if (request.url().includes("/environments/bootstrap-remediations"))
      setupCalls.push(request.method());
    if (
      request.url().includes("/api/platform/") &&
      request.method() !== "GET"
    ) {
      writes.push(request.method() + " " + new URL(request.url()).pathname);
    }
  };
  page.on("request", trackWrites);
  await page.getByRole("link", { name: "Environment-2.0" }).click();
  const action = (name) => page.getByRole("button", { name, exact: true });
  const newEnvironment = page.getByRole("link", {
    name: "New Environment",
    exact: true,
  });
  await page.getByRole("link", { name: "Open Production EKS" }).waitFor();
  await page
    .getByRole("img", { name: "Environments by cloud provider" })
    .waitFor();
  assert.equal(await page.locator("#environment-details").count(), 0);
  assert.equal(
    await newEnvironment.getAttribute("href"),
    "/environment-v2/new",
  );
  await page.evaluate(() => document.fonts.ready);
  for (const width of [1920, 1440, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
    for (const mode of ["List", "Board"]) {
      await action(mode + " view").click();
      await page
        .locator(
          mode === "List"
            ? ".environment-directory-results table"
            : ".environment-board-card",
        )
        .first()
        .waitFor();
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({
        path:
          "test-results/environment-v2-" +
          mode.toLowerCase() +
          "-" +
          width +
          ".png",
        fullPage: true,
      });
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
        mode + " must fit the viewport",
      );
    }
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page
    .getByRole("combobox", { name: "Cloud provider", exact: true })
    .selectOption("AWS");
  await page
    .getByRole("link", { name: "Production AKS", exact: true })
    .waitFor({ state: "detached" });
  await action("List view").click();
  await page.getByRole("link", { name: "Open Production EKS" }).waitFor();
  assert.equal(
    await page
      .getByRole("combobox", { name: "Cloud provider", exact: true })
      .inputValue(),
    "AWS",
  );
  assert.equal(
    await page.locator(".environment-directory-results tbody tr").count(),
    1,
  );
  await page.getByRole("link", { name: "View drafts", exact: true }).click();
  await page.getByRole("heading", { name: "No matching drafts" }).waitFor();
  await page
    .getByRole("img", { name: "Environments by cloud provider" })
    .waitFor();
  await page.screenshot({
    path: "test-results/environment-v2-empty-drafts.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: /Under review.*environment/ }).click();
  await page.getByRole("link", { name: "Open Production OKE" }).waitFor();
  await page
    .locator(".environment-directory-results tbody tr:only-child")
    .waitFor();
  assert.equal(
    await page
      .getByRole("combobox", { name: "Status", exact: true })
      .inputValue(),
    "UNDER_REVIEW",
  );
  assert.deepEqual(writes, []);
  assert.deepEqual(setupCalls, []);
  await newEnvironment.click();
  await page
    .getByRole("heading", { name: "New Environment", exact: true })
    .waitFor();
  assert.equal(new URL(page.url()).pathname, "/environment-v2/new");
  await page
    .locator("#environment-details")
    .getByRole("combobox", { name: "Customer", exact: true })
    .selectOption("CUS-demo");
  await page
    .getByLabel("Connected cloud account")
    .selectOption("CAC-" + "a".repeat(32));
  assert.equal(
    await page
      .getByRole("combobox", { name: "Region", exact: true })
      .inputValue(),
    "ap-south-1",
  );
  await page.getByLabel("Environment name").fill("Payments UAT");
  await page.getByLabel("Environment type").selectOption("TEST");

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
    await page.screenshot({
      path: `test-results/environment-v2-${width}.png`,
      fullPage: true,
    });
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
      "Environment-2.0 must fit the viewport",
    );
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
  const clickAction = (name) =>
    page.getByRole("button", { name, exact: true }).click({ timeout: 9000 });
  assert.deepEqual(writes, [], "Entering details must be read-only");
  await clickAction("Discover resources");
  await page
    .getByRole("heading", { name: "Which resources do you want to use?" })
    .waitFor({ timeout: 9000 });
  await page
    .getByText("Next, choose your network and security settings", {
      exact: true,
    })
    .waitFor({ timeout: 9000 });
  assert.ok(
    await page.getByRole("button", { name: "Select resources" }).isEnabled(),
  );
  await page.getByRole("radio", { name: "Use dedicated resources" }).check();
  assert.equal(
    await page.getByRole("button", { name: "Select resources" }).count(),
    0,
  );
  assert.ok(
    await page.getByRole("button", { name: "Check again" }).isEnabled(),
  );
  await page
    .getByText("3 items need attention", { exact: true })
    .waitFor({ timeout: 9000 });
  const download = page.waitForEvent("download", { timeout: 9000 });
  await clickAction("Download checklist");
  const checklist = await readFile(await (await download).path(), "utf8");
  assert.match(
    checklist,
    /NaviganEksClusterRole-demo-payments-uat-[a-f0-9]{16}/,
  );
  const plan = page.getByRole("button", { name: "Request dedicated plan" });
  const consent = page.getByRole("checkbox", {
    name: /Request a new plan for review/,
  });
  assert.ok(await plan.isDisabled());
  await consent.check();
  assert.ok(await plan.isEnabled());
  await consent.uncheck();
  assert.ok(await plan.isDisabled());
  assert.ok(!checklist.includes(discovery.roleArn));
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
    const bar = page.locator(".environment-save-bar[data-guided]");
    await page.evaluate(() => window.scrollTo(0, 0));
    await expectVisibleFooter();
    await bar.getByRole("button", { name: "Review setup" }).click();
    await page.waitForFunction(() =>
      document.activeElement?.classList.contains("env-v2-attention"),
    );
    await expectVisibleFooter();
    async function expectVisibleFooter() {
      assert.ok(
        await bar.evaluate(
          (el) =>
            getComputedStyle(el).position === "sticky" &&
            el.getBoundingClientRect().bottom <= window.innerHeight + 1 &&
            el.getBoundingClientRect().top >= 0,
        ),
        "The setup guide must remain visible",
      );
      assert.match(
        await bar.innerText(),
        /AWS checked[\s\S]*3 items to resolve[\s\S]*Next/,
      );
    }
    await page.screenshot({
      path: "test-results/environment-v2-guide-" + width + ".png",
    });
    await page.screenshot({
      path: "test-results/environment-v2-options-" + width + ".png",
      fullPage: true,
    });
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
      "Resource options must fit mobile",
    );
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("radio", { name: "Use existing resources" }).check();
  await clickAction("Select resources");
  await page.getByLabel(/^Cost center/).fill("CC-123");
  await page
    .locator('section[aria-labelledby="aws-baseline-selection"] select')
    .filter({ has: page.locator('option[value="vpc-abc"]') })
    .selectOption("vpc-abc");
  await clickAction("Select suggested NAT-routed subnets");
  await page
    .getByLabel("Add Cluster security groups *", { exact: true })
    .selectOption("sg-ac");
  await page
    .getByLabel("Add Node security groups *", { exact: true })
    .selectOption("sg-bd");
  await clickAction("Review environment");
  assert.deepEqual(writes, ["POST /api/platform/environments/discover/aws"]);

  await page.screenshot({
    path: "test-results/environment-v2-review.png",
    fullPage: true,
  });
  await clickAction("Save draft & exit");
  await page
    .getByText("Draft saved", { exact: true })
    .waitFor({ timeout: 9000 });
  assert.equal(new URL(page.url()).pathname, "/environment-v2");
  await page.getByRole("heading", { name: "Environment-2.0 drafts" }).waitFor();
  assert.equal(
    await page.getByRole("link", { name: "Continue setup" }).count(),
    1,
  );
  await page.screenshot({
    path: "test-results/environment-v2-draft-saved.png",
    fullPage: true,
  });
  await action("Board view").click();
  await page.getByRole("link", { name: "Continue setup" }).click();
  await page
    .getByRole("heading", { name: "Continue environment setup" })
    .waitFor({ timeout: 9000 });
  assert.equal(
    await page.getByLabel("Environment name").inputValue(),
    "Payments UAT",
  );
  await clickAction("Discover resources");
  await clickAction("Select resources");
  assert.equal(await page.getByLabel(/^Cost center/).inputValue(), "CC-123");
  await clickAction("Review environment");
  assert.deepEqual(
    setupCalls,
    [],
    "Discovery and draft reopening must ignore previous setup requests",
  );
  page.off("request", trackWrites);
  assert.equal(
    await page.evaluate((key) => sessionStorage.getItem(key), legacyKey),
    legacyRequest,
  );
  await page.evaluate((key) => sessionStorage.removeItem(key), legacyKey);
  await clickAction("Submit for approval");
  await page
    .getByText("Awaiting independent review", { exact: true })
    .waitFor({ timeout: 9000 });
  assert.equal(
    await page.getByRole("button", { name: "Approve", exact: true }).count(),
    0,
  );
  reviewer = true;
  await page.evaluate(() => sessionStorage.setItem("review-fixture", "true"));
  await page.reload();
  await clickAction("Approve");
  await clickAction("Confirm approve");
  await page
    .getByText("Awaiting activation", { exact: true })
    .waitFor({ timeout: 9000 });
  await clickAction("Activate");
  await clickAction("Confirm activate");
  await page
    .getByText("Awaiting activation", { exact: true })
    .waitFor({ state: "detached", timeout: 9000 });
  assert.deepEqual(guidedActions, [
    "draft",
    "update",
    "submit",
    "approve",
    "activate",
  ]);
  assert.equal(
    rows.find((row) => row.environmentId === guidedId).status,
    "ACTIVE",
  );
  await page.screenshot({
    path: "test-results/environment-v2-active.png",
    fullPage: true,
  });
  reviewer = false;
  await page.evaluate(() => sessionStorage.removeItem("review-fixture"));
  await page.goto(base + "/environments");
  await page.getByRole("link", { name: "Environments", exact: true }).click();
  await page
    .getByRole("link", { name: "Open Production EKS", exact: true })
    .waitFor();
  await page.screenshot({
    path: "test-results/environments-desktop.png",
    fullPage: true,
  });
  await page
    .getByRole("link", { name: "New environment", exact: true })
    .click();
  await page.getByLabel(/^Customer/).selectOption("CUS-demo");
  // Native select options are attached but not individually visible when closed.
  const accountSelect = page.getByLabel(/Connected AWS account/i);
  await accountSelect.selectOption({ label: "123456789012 · Connected" });
  assert.equal(await accountSelect.inputValue(), "CAC-" + "a".repeat(32));
  assert.equal(await page.getByLabel(/Discovery role ARN/i).count(), 0);
  assert.equal(await page.getByLabel(/^External ID/i).count(), 0);
  assert.equal(
    await page.getByRole("link", { name: "Manage cloud accounts" }).count(),
    0,
  );
  await page.screenshot({
    path: "test-results/environment-eks-form.png",
    fullPage: true,
  });
  await page.getByLabel(/^Environment name/).fill("AWS Sandbox");
  await page.getByLabel(/^Environment type/).selectOption("DEV");
  await page.getByLabel(/^Cost center/).fill("CC-123");
  await page.screenshot({
    path: "test-results/environment-step-1.png",
    fullPage: true,
  });
  assert.equal(await page.locator(".environment-stepper li").count(), 4);
  await page
    .getByRole("button", { name: "Check readiness", exact: true })
    .click();
  await page
    .getByRole("heading", { name: "Consolidated account readiness" })
    .waitFor();
  await page.screenshot({
    path: "test-results/environment-step-2.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: "Select infrastructure" }).click();
  assert.ok(
    await page.getByRole("button", { name: "Review environment" }).isDisabled(),
  );
  // Native selects contribute option text to their enclosing label in Chromium.
  // Select the unique VPC control containing the reviewed fixture option.
  const vpcSelect = page
    .locator('section[aria-labelledby="aws-baseline-selection"] select')
    .filter({ has: page.locator('option[value="vpc-abc"]') });
  await vpcSelect.waitFor();
  assert.equal(await vpcSelect.count(), 1);
  await vpcSelect.selectOption("vpc-abc");
  assert.equal(await vpcSelect.inputValue(), "vpc-abc");
  await page
    .getByRole("button", { name: "Select suggested NAT-routed subnets" })
    .click();
  await page
    .getByLabel("Add Cluster security groups *", { exact: true })
    .selectOption("sg-ac");
  await page
    .getByLabel("Add Node security groups *", { exact: true })
    .selectOption("sg-bd");
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({
    path: "test-results/environment-infrastructure.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: "Review environment" }).click();
  await page
    .getByRole("heading", { name: "Confirm the environment baseline" })
    .waitFor();
  await page.screenshot({
    path: "test-results/environment-step-3.png",
    fullPage: true,
  });

  await page
    .getByRole("button", { name: "Save draft & exit", exact: true })
    .click();
  await page
    .getByRole("heading", { name: "AWS Sandbox", exact: true })
    .waitFor();
  await page.screenshot({
    path: "test-results/environment-details.png",
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(base + "/environments");
  await page
    .getByRole("link", { name: "Open Production EKS", exact: true })
    .waitFor();
  await page.screenshot({
    path: "test-results/environments-mobile.png",
    fullPage: true,
  });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    ),
    false,
  );
  const { width: mobileWidth } = page.viewportSize();
  for (const [label, element] of [
    [
      "Account control",
      page.getByRole("button", { name: /^Open account menu for/ }),
    ],
    ["Environment filters", page.locator(".environment-filter-grid")],
  ]) {
    const bounds = await element.boundingBox();
    assert.ok(
      bounds && bounds.x >= 0 && bounds.x + bounds.width <= mobileWidth,
      label + " must fit the mobile viewport.",
    );
  }
  await page.goto(base + "/cloud-accounts?customerId=CUS-demo");
  await page
    .getByText("Existing · verification required", { exact: true })
    .waitFor();
  await page.screenshot({
    path: "test-results/cloud-accounts-mobile.png",
    fullPage: true,
  });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    ),
    false,
    "Cloud accounts must fit mobile",
  );
  await page.goto(base + "/environments/new");
  await page.getByLabel(/^Customer/).selectOption("CUS-demo");
  await page
    .getByLabel(/Connected AWS account/i)
    .selectOption({ label: "123456789012 · Connected" });
  await page.screenshot({
    path: "test-results/environment-create-mobile.png",
    fullPage: true,
  });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    ),
    false,
    "Environment creation must fit mobile",
  );
  assert.deepEqual(errors, []);
  console.log(
    "Environment-2.0 dashboard, filters, list, board, New Environment, discovery, dedicated checklist, draft, resume, submission, independent approval and activation, legacy AWS creation and mobile layout passed.",
  );
} catch (error) {
  await page.screenshot({
    path: "test-results/environment-failure.png",
    fullPage: true,
  });
  console.error(
    "Browser fixture page:",
    await page.locator("body").innerText(),
  );
  throw error;
} finally {
  await browser.close();
}
