"use client";

import { EnvironmentRing } from "./environment-metrics";
import { GovernedBootstrap } from "./governed-bootstrap";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "@/shared/api/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  Layers3,
  CheckCircle2,
  ChevronDown,
  CloudCog,
  Download,
  KeyRound,
  LockKeyhole,
  Network,
  RefreshCw,
  Search,
  ShieldCheck,
  X,
} from "lucide-react";
import { Button, ErrorNotice, formatDate } from "@/shared/components/ui";
import { environments } from "../services/environments";
import { awsRegions, cloudConnections } from "../services/cloud-connections";
import { AccountPlanNotice } from "./account-plan-notice";
import type {
  AwsDiscovery,
  AwsDiscoveryInput,
  BootstrapRemediation,
  JsonValue,
  Environment,
  OnboardingReadiness,
} from "../model/types";

const readinessLabels = {
  BLOCKED: "Blocked",
  UNKNOWN: "Needs verification",
  OBSERVED: "Observed",
  VERIFIED: "Verified",
} as const;

export function AccountReadinessReport({
  report,
  selectedVpc,
  guided = false,
}: {
  report: OnboardingReadiness;
  guided?: boolean;
  selectedVpc: string;
}) {
  const checks = report.checks.filter(
    (check) =>
      check.scope !== "VPC" || !selectedVpc || check.vpcId === selectedVpc,
  );
  const blocked = checks.filter((check) => check.status === "BLOCKED");
  const unknown = checks.filter((check) => check.status === "UNKNOWN");
  const observed = checks.filter(
    (check) => check.status === "VERIFIED" || check.status === "OBSERVED",
  );
  const pending = [...blocked, ...unknown];
  const groups = [...new Set(pending.map((check) => check.group))];
  const renderFindings = (findings: typeof checks) =>
    findings.map((check) => (
      <article
        className="onboarding-finding"
        key={
          check.code +
          ":" +
          (check.region ?? "account") +
          ":" +
          (check.vpcId ?? "")
        }
      >
        <strong>
          {readinessLabels[check.status]} ·{" "}
          {check.vpcId ?? check.region ?? "Account"}
        </strong>
        <p>{check.message}</p>
        <small>{check.action}</small>
      </article>
    ));
  return (
    <section
      className="discovery-selection onboarding-readiness"
      aria-labelledby="account-readiness-heading"
    >
      <div className="environment-section-heading">
        <div>
          <h3 id="account-readiness-heading">
            {guided ? "AWS account checks" : "Consolidated account readiness"}
          </h3>
          <p className="muted">
            {report.accountId} · {selectedVpc || "All candidate VPCs"} ·{" "}
            {formatDate(report.fetchedAt)}
          </p>
        </div>
        <span className="security-chip needs-review">
          {blocked.length
            ? "Blockers found"
            : unknown.length
              ? "Review required"
              : "No open findings"}
        </span>
      </div>
      <div className="onboarding-readiness-metrics">
        <article>
          <strong>{observed.length}</strong>
          <span>Observed or verified</span>
        </article>
        <article className="needs-review">
          <strong>{unknown.length}</strong>
          <span>Need verification</span>
        </article>
        <article className={blocked.length ? "needs-review" : ""}>
          <strong>{blocked.length}</strong>
          <span>Blocked</span>
        </article>
      </div>
      <p className="muted">
        {guided
          ? "Review open items with the cloud administrator before using this account."
          : "Discovery is not setup approval or live bootstrap proof."}
      </p>
      <details className="onboarding-finding-group" open={blocked.length > 0}>
        <summary>
          <strong>
            Readiness findings and required actions ({pending.length})
          </strong>
          <ChevronDown size={16} />
        </summary>
        <div className="onboarding-finding">
          {groups.map((group) => (
            <details key={group} className="onboarding-finding-group">
              <summary>
                <strong>{group}</strong>
                <span>
                  {pending.filter((check) => check.group === group).length} to
                  review
                </span>
                <ChevronDown size={16} />
              </summary>
              {renderFindings(pending.filter((check) => check.group === group))}
            </details>
          ))}
          <details className="onboarding-finding-group">
            <summary>
              Observed details ({observed.length}) <ChevronDown size={16} />
            </summary>
            {renderFindings(observed)}
          </details>
        </div>
        <p className="muted onboarding-finding">
          {guided
            ? "After any changes, check the AWS inventory again."
            : "Resolve missing prerequisites in Infrastructure below. Discovery does not initiate changes."}
        </p>
      </details>
    </section>
  );
}

export interface AwsBaselineSelection {
  vpcId: string;
  subnetIds: string[];
  clusterSecurityGroupIds: string[];
  nodeSecurityGroupIds: string[];
  clusterRoleArn: string;
  nodeRoleArn: string;
  kmsKeyArn: string;
  egressMode: "NAT" | "PRIVATE_ENDPOINTS" | "";
}

interface ReadinessCheck {
  id: string;
  label: string;
  passed: boolean;
  details: string;
}

type ManagedResourceType =
  | "EKS_CLUSTER_ROLE"
  | "EKS_NODE_ROLE"
  | "KMS_KEY"
  | "PROVISIONING_ROLE"
  | "EXTERNAL_ID_SECRET";

type ResourceStrategy = "EXISTING" | "DEDICATED";

const managedResourceDefinitions: Array<{
  type: ManagedResourceType;
  label: string;
  action: string;
  placeholder: string;
}> = [
  {
    type: "EKS_CLUSTER_ROLE",
    label: "Dedicated EKS cluster role",
    action: "CREATE_EKS_CLUSTER_ROLE",
    placeholder: "NaviganEKSClusterRole-dev",
  },
  {
    type: "EKS_NODE_ROLE",
    label: "Dedicated EKS node role",
    action: "CREATE_EKS_NODE_ROLE",
    placeholder: "NaviganEKSNodeRole-dev",
  },
  {
    type: "KMS_KEY",
    label: "Dedicated KMS alias",
    action: "CREATE_KMS_KEY",
    placeholder: "alias/navigan-dev-eks",
  },
  {
    type: "PROVISIONING_ROLE",
    label: "Navigan provisioning role",
    action: "CREATE_PROVISIONING_ROLE",
    placeholder: "NaviganProvisioningRole",
  },
  {
    type: "EXTERNAL_ID_SECRET",
    label: "Provisioning secret name",
    action: "REGISTER_EXTERNAL_ID_SECRET",
    placeholder: "navigan/provisioning/customer-dev/external-id",
  },
];

function dedicatedResourceDefaults(customerId: string, accountId = "") {
  const suffix = customerId
    .replace(/^CUS-/i, "")
    .replace(/[^A-Za-z0-9-]/g, "-")
    .slice(0, 24);
  return {
    EKS_CLUSTER_ROLE: `NaviganEksClusterRole-${suffix}`,
    EKS_NODE_ROLE: `NaviganEksNodeRole-${suffix}`,
    KMS_KEY: `alias/navigan-${suffix.toLowerCase()}-eks`,
    PROVISIONING_ROLE: "NaviganProvisioningRole",
    EXTERNAL_ID_SECRET: `navigan/provisioning/${customerId}/${accountId || "aws-account-id"}/external-id`,
  } satisfies Record<ManagedResourceType, string>;
}

export function requestedResourceVariables(
  desiredResources: Partial<Record<ManagedResourceType, string>>,
) {
  return {
    create_eks_cluster_role: Boolean(desiredResources.EKS_CLUSTER_ROLE),
    eks_cluster_role_name:
      desiredResources.EKS_CLUSTER_ROLE || "NaviganEksClusterRole",
    create_eks_node_role: Boolean(desiredResources.EKS_NODE_ROLE),
    eks_node_role_name: desiredResources.EKS_NODE_ROLE || "NaviganEksNodeRole",
    create_eks_kms_key: Boolean(desiredResources.KMS_KEY),
    recommended_kms_alias: desiredResources.KMS_KEY || "alias/navigan-eks",
    confirm_create_recommended_resources: false,
  };
}

function privateSubnetsForVpc(discovery: AwsDiscovery, vpcId: string) {
  return discovery.regions[0].subnets.filter(
    (item) => item.vpcId === vpcId && item.type === "PRIVATE",
  );
}

type Region = AwsDiscovery["regions"][number];
function availableNatForSubnet(
  region: Region,
  subnet: Region["subnets"][number],
) {
  return (
    subnet.egressRouteActive === true &&
    region.natGateways.some(
      (nat) =>
        nat.vpcId === subnet.vpcId &&
        nat.state === "available" &&
        nat.natGatewayId === subnet.egressTarget,
    )
  );
}

export function recommendedPrivateSubnets(
  discovery: AwsDiscovery,
  vpcId: string,
) {
  const region = discovery.regions[0];
  const byZone = new Map<string, Region["subnets"][number]>();
  const eligible = privateSubnetsForVpc(discovery, vpcId).filter(
    (subnet) =>
      !subnet.mapPublicIpOnLaunch &&
      subnet.availableIpAddressCount > 0 &&
      availableNatForSubnet(region, subnet),
  );
  for (const subnet of eligible) {
    const current = byZone.get(subnet.availabilityZone);
    if (
      !current ||
      subnet.availableIpAddressCount > current.availableIpAddressCount
    )
      byZone.set(subnet.availabilityZone, subnet);
  }
  return [...byZone.values()]
    .sort((a, b) => b.availableIpAddressCount - a.availableIpAddressCount)
    .slice(0, 3);
}

function eligibleEgress(region: Region, vpcId: string) {
  const endpoints = region.vpcEndpoints.filter(
    (item) => item.vpcId === vpcId && item.state === "available",
  );
  const has = (service: string) =>
    endpoints.some(
      (item) =>
        item.serviceName === `com.amazonaws.${region.region}.${service}` &&
        (service === "s3" || item.privateDnsEnabled === true),
    );
  return {
    nat: region.natGateways.some(
      (item) => item.vpcId === vpcId && item.state === "available",
    ),
    endpoints: ["ecr.api", "ecr.dkr", "s3", "sts", "secretsmanager"].every(has),
  };
}

export function defaultAwsBaselineSelection(
  discovery: AwsDiscovery,
): AwsBaselineSelection {
  const region = discovery.regions[0];
  const clusterRoles = discovery.iamRoles.filter(
    (item) => item.roleType === "CLUSTER" && item.eligibility === "READY",
  );
  const nodeRoles = discovery.iamRoles.filter(
    (item) => item.roleType === "NODE" && item.eligibility === "READY",
  );
  const keys = region.kmsKeys.filter((item) => item.eligibility === "READY");
  return {
    vpcId: region.vpcs.length === 1 ? region.vpcs[0].vpcId : "",
    subnetIds: [],
    clusterSecurityGroupIds: [],
    nodeSecurityGroupIds: [],
    clusterRoleArn: clusterRoles.length === 1 ? clusterRoles[0].roleArn : "",
    nodeRoleArn: nodeRoles.length === 1 ? nodeRoles[0].roleArn : "",
    kmsKeyArn: keys.length === 1 ? keys[0].keyArn : "",
    egressMode: "",
  };
}

// Reuse only the exact active approved revision in the same tenant, account and
// region. Revalidate every selected reference against fresh discovery, never copy
// credentials, provisioning references, tags or arbitrary configuration.
export function reusableAwsBaseline(
  environment: Environment,
  discovery: AwsDiscovery,
  customerId: string,
): AwsBaselineSelection | undefined {
  if (
    environment.customerId !== customerId ||
    environment.status !== "ACTIVE" ||
    environment.approvedStatus !== "ACTIVE" ||
    environment.approvedVersion !== environment.version ||
    environment.cloudProvider !== "AWS" ||
    environment.kubernetesDistribution !== "EKS"
  )
    return;
  const record = (v: unknown): Record<string, unknown> =>
    v && typeof v === "object" && !Array.isArray(v)
      ? (v as Record<string, unknown>)
      : {};
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  const ids = (v: unknown, key: string) =>
    Array.isArray(v) ? v.map((item) => str(record(item)[key])) : [];
  const c = environment.configuration;
  const network = record(c.network),
    security = record(c.security),
    iam = record(c.iam);
  if (
    record(c.account).accountId !== discovery.account.accountId ||
    record(c.location).region !== discovery.regions[0].region
  )
    return;
  const cluster = ids(network.clusterSubnets, "subnetId"),
    nodes = ids(network.nodeSubnets, "subnetId");
  if (JSON.stringify([...cluster].sort()) !== JSON.stringify([...nodes].sort()))
    return;
  const mode = record(c.connectivity).egressMode;
  if (mode !== "NAT" && mode !== "PRIVATE_ENDPOINTS") return;
  const selection: AwsBaselineSelection = {
    vpcId: str(record(network.vpc).vpcId),
    subnetIds: cluster,
    clusterSecurityGroupIds: ids(
      security.clusterSecurityGroups,
      "securityGroupId",
    ),
    nodeSecurityGroupIds: ids(security.nodeSecurityGroups, "securityGroupId"),
    clusterRoleArn: str(record(iam.clusterRole).roleArn),
    nodeRoleArn: str(record(iam.nodeRole).roleArn),
    kmsKeyArn: str(record(record(c.encryption).nodeVolumeKmsKey).keyArn),
    egressMode: mode,
  };
  return validateAwsBaselineSelection(discovery, selection, "review").ready
    ? selection
    : undefined;
}

// Draft intent is never treated as discovery evidence. Only resource identifiers
// and scoped connection metadata may survive save & exit (no credentials).
export interface WizardDraft {
  customerId: string;
  accountId: string;
  roleArn: string;
  region: string;
  connectionId: string;
  selection?: AwsBaselineSelection;
  strategy: ResourceStrategy;
  desiredResources: Partial<Record<ManagedResourceType, string>>;
}

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}
const string = (value: unknown) => (typeof value === "string" ? value : "");
const strings = (value: unknown) =>
  Array.isArray(value)
    ? value.filter((v): v is string => typeof v === "string")
    : [];
function safeSelection(value: unknown): AwsBaselineSelection {
  const v = object(value);
  return {
    vpcId: string(v.vpcId),
    subnetIds: strings(v.subnetIds),
    clusterSecurityGroupIds: strings(v.clusterSecurityGroupIds),
    nodeSecurityGroupIds: strings(v.nodeSecurityGroupIds),
    clusterRoleArn: string(v.clusterRoleArn),
    nodeRoleArn: string(v.nodeRoleArn),
    kmsKeyArn: string(v.kmsKeyArn),
    egressMode:
      v.egressMode === "NAT" || v.egressMode === "PRIVATE_ENDPOINTS"
        ? v.egressMode
        : "",
  };
}
export function savedWizardDraft(
  configuration: unknown,
  customerId: string,
): WizardDraft | undefined {
  const c = object(configuration);
  const extensions = object(c.extensions);
  const draft = object(extensions.wizardDraft);
  if (
    draft.customerId === customerId &&
    /^\d{12}$/.test(string(draft.accountId)) &&
    string(draft.roleArn) &&
    string(draft.region)
  ) {
    const desired = object(draft.desiredResources);
    return {
      customerId,
      accountId: string(draft.accountId),
      roleArn: string(draft.roleArn),
      region: string(draft.region),
      connectionId: string(draft.connectionId),
      selection: draft.selection ? safeSelection(draft.selection) : undefined,
      strategy: draft.strategy === "DEDICATED" ? "DEDICATED" : "EXISTING",
      desiredResources: Object.fromEntries(
        managedResourceDefinitions
          .filter(({ type }) => typeof desired[type] === "string")
          .map(({ type }) => [type, string(desired[type])]),
      ),
    };
  }
  const accountId = string(object(c.account).accountId);
  const roleArn = string(object(extensions.discovery).roleArn);
  const region = string(object(c.location).region);
  if (!/^\d{12}$/.test(accountId) || !region) return;
  const network = object(c.network),
    security = object(c.security),
    iam = object(c.iam);
  const ids = (values: unknown, key: string) =>
    Array.isArray(values)
      ? values.map((v) => string(object(v)[key])).filter(Boolean)
      : [];
  const cluster = ids(network.clusterSubnets, "subnetId"),
    nodes = ids(network.nodeSubnets, "subnetId");
  // The current EKS baseline uses a common set of private subnets. A legacy
  // split selection must be explicitly resolved rather than silently merged.
  const matchingSubnets =
    JSON.stringify([...cluster].sort()) === JSON.stringify([...nodes].sort());
  return {
    customerId,
    accountId,
    roleArn,
    region,
    connectionId: "",
    strategy: "EXISTING",
    desiredResources: {},
    selection: safeSelection({
      vpcId: object(network.vpc).vpcId,
      subnetIds: matchingSubnets ? cluster : [],
      clusterSecurityGroupIds: ids(
        security.clusterSecurityGroups,
        "securityGroupId",
      ),
      nodeSecurityGroupIds: ids(security.nodeSecurityGroups, "securityGroupId"),
      clusterRoleArn: object(iam.clusterRole).roleArn,
      nodeRoleArn: object(iam.nodeRole).roleArn,
      kmsKeyArn: object(object(c.encryption).nodeVolumeKmsKey).keyArn,
      egressMode: object(c.connectivity).egressMode,
    }),
  };
}

export function reconcilePendingSelection(
  discovery: AwsDiscovery,
  saved: AwsBaselineSelection,
) {
  const region = discovery.regions[0];
  const next = { ...saved };
  const invalid: string[] = [];
  const keep = (value: string, ok: boolean, label: string) => {
    if (value && !ok) invalid.push(label + ": " + value);
    return ok ? value : "";
  };
  next.vpcId = keep(
    saved.vpcId,
    region.vpcs.some((v) => v.vpcId === saved.vpcId),
    "VPC",
  );
  const keepIds = (
    values: string[],
    predicate: (id: string) => boolean,
    label: string,
  ) => values.filter((id) => Boolean(keep(id, predicate(id), label)));
  next.subnetIds = keepIds(
    saved.subnetIds,
    (id) =>
      region.subnets.some(
        (v) =>
          v.subnetId === id &&
          v.vpcId === next.vpcId &&
          v.type === "PRIVATE" &&
          !v.mapPublicIpOnLaunch &&
          v.availableIpAddressCount > 0,
      ),
    "Subnet",
  );
  const group = (id: string) =>
    region.securityGroups.some(
      (v) => v.securityGroupId === id && v.vpcId === next.vpcId,
    );
  next.clusterSecurityGroupIds = keepIds(
    saved.clusterSecurityGroupIds,
    group,
    "Cluster security group",
  );
  next.nodeSecurityGroupIds = keepIds(
    saved.nodeSecurityGroupIds,
    group,
    "Node security group",
  );
  next.clusterRoleArn = keep(
    saved.clusterRoleArn,
    discovery.iamRoles.some(
      (v) =>
        v.roleArn === saved.clusterRoleArn &&
        v.roleType === "CLUSTER" &&
        v.eligibility === "READY",
    ),
    "Cluster role",
  );
  next.nodeRoleArn = keep(
    saved.nodeRoleArn,
    discovery.iamRoles.some(
      (v) =>
        v.roleArn === saved.nodeRoleArn &&
        v.roleType === "NODE" &&
        v.eligibility === "READY",
    ),
    "Node role",
  );
  next.kmsKeyArn = keep(
    saved.kmsKeyArn,
    region.kmsKeys.some(
      (v) => v.keyArn === saved.kmsKeyArn && v.eligibility === "READY",
    ),
    "KMS key",
  );
  const paths = eligibleEgress(region, next.vpcId);
  next.egressMode =
    (saved.egressMode === "NAT" && paths.nat) ||
    (saved.egressMode === "PRIVATE_ENDPOINTS" && paths.endpoints)
      ? saved.egressMode
      : "";
  if (saved.egressMode && !next.egressMode)
    invalid.push("Private connectivity: " + saved.egressMode);
  return { selection: next, invalid };
}

export function validateAwsBaselineSelection(
  discovery: AwsDiscovery,
  selection: AwsBaselineSelection,
  costCenter: string,
) {
  const region = discovery.regions[0];
  const selectedSubnets = region.subnets.filter((item) =>
    selection.subnetIds.includes(item.subnetId),
  );
  const selectedZones = new Set(
    selectedSubnets.map((item) => item.availabilityZone),
  );
  const allPrivate = selectedSubnets.every(
    (item) =>
      item.type === "PRIVATE" &&
      item.vpcId === selection.vpcId &&
      !item.mapPublicIpOnLaunch &&
      item.availableIpAddressCount > 0,
  );
  const clusterGroupsValid = selection.clusterSecurityGroupIds.every((id) =>
    region.securityGroups.some(
      (item) => item.securityGroupId === id && item.vpcId === selection.vpcId,
    ),
  );
  const nodeGroupsValid = selection.nodeSecurityGroupIds.every((id) =>
    region.securityGroups.some(
      (item) => item.securityGroupId === id && item.vpcId === selection.vpcId,
    ),
  );
  const clusterRoleReady = discovery.iamRoles.some(
    (item) =>
      item.roleArn === selection.clusterRoleArn &&
      item.roleType === "CLUSTER" &&
      item.eligibility === "READY",
  );
  const nodeRoleReady = discovery.iamRoles.some(
    (item) =>
      item.roleArn === selection.nodeRoleArn &&
      item.roleType === "NODE" &&
      item.eligibility === "READY",
  );
  const kmsReady = region.kmsKeys.some(
    (item) =>
      item.keyArn === selection.kmsKeyArn && item.eligibility === "READY",
  );
  const installerQuota = region.serviceQuotas.find(
    (quota) =>
      quota.serviceCode === "fargate" &&
      quota.quotaName === "Fargate On-Demand vCPU resource count",
  );
  const checks: ReadinessCheck[] = [
    {
      id: "installer-capacity",
      label: "Fargate installer capacity (2 vCPU)",
      passed: installerQuota !== undefined && installerQuota.value >= 2,
      details:
        installerQuota === undefined
          ? "Applied Fargate quota unavailable. Verify capacity before the first bootstrap."
          : installerQuota.value < 2
            ? "Applied quota is below 2 vCPU. Request sufficient Fargate capacity before starting bootstrap."
            : `Applied Fargate vCPU quota: ${installerQuota.value}. Live capacity is checked when starting the installer.`,
    },
    {
      id: "vpc",
      label: "VPC",
      passed: region.vpcs.some((item) => item.vpcId === selection.vpcId),
      details: selection.vpcId
        ? "Selected from the discovered account and region"
        : "Select one VPC",
    },
    {
      id: "subnets",
      label: "Private subnets",
      passed:
        selectedSubnets.length >= 2 &&
        selectedSubnets.length === selection.subnetIds.length &&
        selectedZones.size >= 2 &&
        allPrivate,
      details: `${selectedSubnets.length} selected across ${selectedZones.size} availability zones`,
    },
    {
      id: "roles",
      label: "EKS IAM roles",
      passed: clusterRoleReady && nodeRoleReady,
      details:
        clusterRoleReady && nodeRoleReady
          ? "Verified cluster and node roles selected"
          : "Select verified EKS cluster and node roles",
    },
    {
      id: "security-groups",
      label: "Security groups",
      passed:
        selection.clusterSecurityGroupIds.length > 0 &&
        selection.nodeSecurityGroupIds.length > 0 &&
        clusterGroupsValid &&
        nodeGroupsValid,
      details: `${selection.clusterSecurityGroupIds.length} cluster · ${selection.nodeSecurityGroupIds.length} node`,
    },
    {
      id: "kms",
      label: "Node-volume encryption",
      passed: kmsReady,
      details: kmsReady
        ? "Verified customer-managed encryption key selected"
        : "Select a verified symmetric encryption key",
    },
    {
      id: "egress",
      label: "Private connectivity",
      passed:
        selection.egressMode === "NAT"
          ? selectedSubnets.length >= 2 &&
            selectedSubnets.every((subnet) =>
              availableNatForSubnet(region, subnet),
            )
          : selection.egressMode === "PRIVATE_ENDPOINTS" &&
            eligibleEgress(region, selection.vpcId).endpoints,
      details:
        selection.egressMode === "NAT"
          ? "Selected subnets must have an observed active route to an available NAT gateway in this VPC; live access still requires verification"
          : selection.egressMode === "PRIVATE_ENDPOINTS"
            ? "Required available endpoints in selected VPC observed; verify endpoint policies, DNS and GitOps access"
            : "No eligible egress option discovered",
    },
    {
      id: "tags",
      label: "Required tags",
      passed: Boolean(costCenter.trim()),
      details: costCenter.trim()
        ? `Cost center ${costCenter.trim()} included`
        : "Enter the customer cost center",
    },
  ];
  return {
    checks,
    ready: checks.every(
      (item) => item.id === "installer-capacity" || item.passed,
    ),
  };
}

export function baselineFrom(
  discovery: AwsDiscovery,
  selection: AwsBaselineSelection,
  environmentType: string,
  owner: string,
  costCenter: string,
) {
  const region = discovery.regions[0];
  const subnets = region.subnets
    .filter((item) => selection.subnetIds.includes(item.subnetId))
    .map((item) => ({
      subnetId: item.subnetId,
      vpcId: item.vpcId,
      availabilityZone: item.availabilityZone,
      name: item.name || item.subnetId,
      cidrBlock: item.cidrBlock || undefined,
      type: item.type,
      routeTableId: item.routeTableId,
      egressTarget: item.egressTarget,
      availableIpAddressCount: item.availableIpAddressCount,
    }));
  const securityGroups = (ids: string[]) =>
    region.securityGroups
      .filter((item) => ids.includes(item.securityGroupId))
      .map((item) => ({
        securityGroupId: item.securityGroupId,
        vpcId: item.vpcId || selection.vpcId,
      }));
  const selectedNatGateways = region.natGateways.filter(
    (item) => item.vpcId === selection.vpcId && item.state === "available",
  );
  return {
    account: { accountId: discovery.account.accountId },
    location: { region: region.region },
    network: {
      vpc: { vpcId: selection.vpcId },
      clusterSubnets: subnets,
      nodeSubnets: subnets,
    },
    security: {
      clusterSecurityGroups: securityGroups(selection.clusterSecurityGroupIds),
      nodeSecurityGroups: securityGroups(selection.nodeSecurityGroupIds),
    },
    iam: {
      clusterRole: { roleArn: selection.clusterRoleArn },
      nodeRole: { roleArn: selection.nodeRoleArn },
    },
    encryption: { nodeVolumeKmsKey: { keyArn: selection.kmsKeyArn } },
    connectivity: { egressMode: selection.egressMode },
    tags: {
      Owner: owner,
      CostCenter: costCenter.trim(),
      Environment: environmentType,
    },
    extensions: {
      discovery: {
        fetchedAt: discovery.fetchedAt,
        roleArn: discovery.roleArn,
        selectedVpcEndpointServices:
          selection.egressMode === "PRIVATE_ENDPOINTS"
            ? region.vpcEndpoints
                .filter(
                  (item) =>
                    item.vpcId === selection.vpcId &&
                    item.state === "available",
                )
                .map((item) => item.serviceName)
            : [],
        selectedNatGatewayIds:
          selection.egressMode === "NAT"
            ? selectedNatGateways
                .filter((item) =>
                  subnets.some(
                    (subnet) => subnet.egressTarget === item.natGatewayId,
                  ),
                )
                .map((item) => item.natGatewayId)
            : [],
      },
      provisioningContract: {
        contractVersion: "2.0",
        platform: "EKS",
        clusterRequestOwns: [
          "kubernetesVersion",
          "endpointAccess",
          "nodePools",
          "addons",
        ],
        profileOwns: [
          "account",
          "region",
          "network",
          "security",
          "iam",
          "encryption",
          "connectivity",
        ],
        discoveredQuotaLimits: region.serviceQuotas.map((quota) => ({
          quotaCode: quota.quotaCode,
          value: quota.value,
        })),
        ebsEncryptionByDefault: region.ebsEncryptionByDefault,
        kubernetesVersions: region.kubernetesVersions ?? [],
        instanceTypes: (region.instanceTypes ?? []).map(
          (instance) => instance.instanceType,
        ),
        provisioningRoles: discovery.provisioningRoles,
        provisioningSecrets: discovery.provisioningSecrets,
      },
    },
  } as Record<string, JsonValue>;
}

function ChoiceList({
  legend,
  help,
  items,
  selected,
  onChange,
}: {
  legend: string;
  help: string;
  items: { id: string; name: string; metadata: string }[];
  selected: string[];
  onChange: (ids: string[]) => void;
}) {
  return (
    <fieldset className="discovery-options">
      <legend>{legend}</legend>
      <p className="discovery-help">{help}</p>
      <div className="discovery-option-grid">
        {items.map((item) => {
          const checked = selected.includes(item.id);
          return (
            <label
              key={item.id}
              className={
                checked ? "discovery-option selected" : "discovery-option"
              }
            >
              <input
                type="checkbox"
                checked={checked}
                onChange={(event) =>
                  onChange(
                    event.target.checked
                      ? [...selected, item.id]
                      : selected.filter((id) => id !== item.id),
                  )
                }
              />
              <span>
                <strong>{item.name}</strong>
                <small>{item.metadata}</small>
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

function CompactMultiSelect({
  legend,
  help,
  items,
  selected,
  onChange,
}: {
  legend: string;
  help: string;
  items: { id: string; name: string; metadata: string }[];
  selected: string[];
  onChange: (ids: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const normalizedQuery = query.trim().toLowerCase();
  const available = items.filter(
    (item) =>
      !selected.includes(item.id) &&
      (!normalizedQuery ||
        `${item.name} ${item.id} ${item.metadata}`
          .toLowerCase()
          .includes(normalizedQuery)),
  );
  const selectedItems = selected
    .map((id) => items.find((item) => item.id === id))
    .filter((item): item is (typeof items)[number] => Boolean(item));

  return (
    <fieldset className="compact-selector">
      <legend>{legend}</legend>
      <p className="discovery-help">{help}</p>
      <div className="compact-selector-search">
        <Search size={16} aria-hidden="true" />
        <input
          aria-label={`Search ${legend}`}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search by name, ID or description"
        />
      </div>
      <select
        aria-label={`Add ${legend}`}
        value=""
        onChange={(event) => {
          if (!event.target.value) return;
          onChange([...selected, event.target.value]);
          setQuery("");
        }}
      >
        <option value="">
          {available.length
            ? `Select from ${available.length} matching groups…`
            : "No matching groups available"}
        </option>
        {available.map((item) => (
          <option key={item.id} value={item.id}>
            {item.name} · {item.id}
          </option>
        ))}
      </select>
      <div className="compact-selected" aria-live="polite">
        {selectedItems.length ? (
          selectedItems.map((item) => (
            <span className="compact-chip" key={item.id}>
              <span>
                <strong>{item.name}</strong>
                <small>{item.id}</small>
              </span>
              <button
                type="button"
                aria-label={`Remove ${item.name}`}
                onClick={() =>
                  onChange(selected.filter((id) => id !== item.id))
                }
              >
                <X size={14} aria-hidden="true" />
              </button>
            </span>
          ))
        ) : (
          <span className="compact-empty">No security groups selected</span>
        )}
      </div>
    </fieldset>
  );
}

// Non-secret navigation reference only. The request API and current discovery
// remain authoritative for status, ownership and provisioning readiness.
export interface BootstrapRequestReference {
  requestId: string;
  customerId: string;
  accountId: string;
  region: string;
  roleArn: string;
  connectionId: string;
}

function parseBootstrapReference(
  value: Record<string, JsonValue> | undefined,
  customerId: string,
): BootstrapRequestReference | undefined {
  if (
    !value ||
    value.customerId !== customerId ||
    typeof value.requestId !== "string" ||
    !/^BRQ-[a-f0-9]{32}$/i.test(value.requestId) ||
    typeof value.accountId !== "string" ||
    !/^\d{12}$/.test(value.accountId) ||
    typeof value.region !== "string" ||
    !awsRegions.includes(value.region) ||
    typeof value.roleArn !== "string" ||
    typeof value.connectionId !== "string" ||
    !/^CAC-[a-f0-9]{32}$/i.test(value.connectionId)
  )
    return undefined;
  return {
    requestId: value.requestId,
    customerId,
    accountId: value.accountId,
    region: value.region,
    roleArn: value.roleArn,
    connectionId: value.connectionId,
  };
}

export function verifyDiscoveryScope(
  value: AwsDiscovery,
  customerId: string,
  accountId: string,
  roleArn: string,
  region: string,
) {
  const report = value.onboardingReadiness;
  const trust = value.connectorTrust;
  if (
    value.account.accountId !== accountId ||
    value.roleArn !== roleArn ||
    value.regions.length !== 1 ||
    value.regions[0].region !== region ||
    (trust &&
      (trust.customerId !== customerId || trust.accountId !== accountId)) ||
    (report &&
      (report.customerId !== customerId ||
        report.accountId !== accountId ||
        report.roleArn !== roleArn ||
        report.fetchedAt !== value.fetchedAt ||
        report.checks.some((check) => check.region && check.region !== region)))
  ) {
    throw new Error(
      "Discovery did not match this customer, account, role or region. Check the connection and try again.",
    );
  }
}

function networkGaps(discovery: AwsDiscovery, vpcId = "") {
  const region = discovery.regions[0];
  const vpcs = region.vpcs.filter((v) => !vpcId || v.vpcId === vpcId);
  if (!vpcs.length)
    return [
      "VPC",
      "Private subnets across two zones",
      "Security groups",
      "Private connectivity",
    ];
  const gaps = vpcs.map(({ vpcId: id }) => {
    const issues: string[] = [];
    const subnets = privateSubnetsForVpc(discovery, id).filter(
      (s) => !s.mapPublicIpOnLaunch && s.availableIpAddressCount > 0,
    );
    if (new Set(subnets.map((s) => s.availabilityZone)).size < 2)
      issues.push("Private subnets across two zones");
    if (!region.securityGroups.some((group) => group.vpcId === id))
      issues.push("Cluster and node security groups");
    if (
      !eligibleEgress(region, id).endpoints &&
      recommendedPrivateSubnets(discovery, id).length < 2
    )
      issues.push("NAT routes or private endpoints");
    return { id, issues };
  });
  if (gaps.some((g) => g.issues.length === 0)) return [];
  return gaps.flatMap((g) => g.issues.map((issue) => g.id + " · " + issue));
}

// Dedicated EKS roles and encryption aliases are environment-specific. Account
// provisioning identity and its secret reference have fixed platform names.
export async function environmentNames(
  customerId: string,
  accountId: string,
  region: string,
  name: string,
) {
  // The API independently recomputes the same names from the entire scope.
  const full = name.trim();
  const input = new TextEncoder().encode(
    JSON.stringify([customerId, accountId, region, full]),
  );
  const digest = await crypto.subtle.digest("SHA-256", input);
  const token = Array.from(new Uint8Array(digest).slice(0, 8), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
  const readable =
    full
      .replace(/[^a-zA-Z0-9]+/g, "-")
      .toLowerCase()
      .replace(/^-+|-+$/g, "")
      .slice(-15)
      .replace(/^-+|-+$/g, "") || "env";
  const owner = customerId.replace(/^CUS-/, "").slice(0, 8).toLowerCase();
  const suffix = readable + "-" + token;
  return {
    ...dedicatedResourceDefaults(customerId, accountId),
    EKS_CLUSTER_ROLE: "NaviganEksClusterRole-" + owner + "-" + suffix,
    EKS_NODE_ROLE: "NaviganEksNodeRole-" + owner + "-" + suffix,
    KMS_KEY: "alias/navigan-" + owner + "-eks-" + suffix,
  };
}

function guidedSelection(discovery: AwsDiscovery, draft?: WizardDraft) {
  const restored =
    draft?.selection && reconcilePendingSelection(discovery, draft.selection);
  const selection =
    restored?.selection ?? defaultAwsBaselineSelection(discovery);
  if (draft?.strategy === "DEDICATED") {
    const names = draft.desiredResources;
    const role = (type: "CLUSTER" | "NODE", name?: string) =>
      discovery.iamRoles.find(
        (r) =>
          r.eligibility === "READY" &&
          r.roleType === type &&
          r.roleName === name,
      )?.roleArn ?? "";
    selection.clusterRoleArn = role("CLUSTER", names.EKS_CLUSTER_ROLE);
    selection.nodeRoleArn = role("NODE", names.EKS_NODE_ROLE);
    selection.kmsKeyArn =
      discovery.regions[0].kmsKeys.find(
        (k) => k.eligibility === "READY" && k.aliasName === names.KMS_KEY,
      )?.keyArn ?? "";
  }
  return { selection, invalid: restored?.invalid ?? [] };
}

export function AwsDiscoveryPanel({
  customerId,
  environmentType,
  owner,
  costCenter,
  disabled,
  actionTarget,
  guideTarget,
  onCreated,
  actorId,
  initialBootstrapReference,
  initialConfiguration,
  initialInventory,
  dedicatedNames,
  environmentName = "",
  onDraftIntent,
  onTrackRequest,
  canReview = true,
  onApply,
  onDiscovered,
  stage = 0,
  onInvalidate,
  identityComplete = true,
  onStage,
  allowLegacy = false,
}: {
  customerId: string;
  environmentType: string;
  owner: string;
  costCenter: string;
  disabled: boolean;
  actionTarget?: HTMLDivElement | null;
  guideTarget?: HTMLDivElement | null;
  onCreated?: (reference: BootstrapRequestReference) => void;
  actorId: string;
  initialBootstrapReference?: Record<string, JsonValue>;
  initialConfiguration?: Record<string, JsonValue>;
  initialInventory?: AwsDiscovery;
  dedicatedNames?: WizardDraft["desiredResources"];
  environmentName?: string;
  onDraftIntent?: (draft?: WizardDraft) => void;
  onTrackRequest?: (reference?: BootstrapRequestReference) => void;
  canReview?: boolean;
  onApply: (configuration: Record<string, JsonValue>) => void;
  onDiscovered?: (discovery: AwsDiscovery) => void;
  stage?: number;
  onInvalidate?: (connectionChanged?: boolean) => void;
  identityComplete?: boolean;
  onStage?: (stage: number) => void;
  allowLegacy?: boolean;
}) {
  const [savedReference] = useState(() =>
    parseBootstrapReference(initialBootstrapReference, customerId),
  );
  const savedRequest = useRef(savedReference);
  const [initialDraft] = useState(() =>
    savedWizardDraft(initialConfiguration, customerId),
  );
  const guided = Boolean(initialInventory);
  const queryCache = useQueryClient();
  const [initialChoice] = useState(
    () => initialInventory && guidedSelection(initialInventory, initialDraft),
  );
  const pendingSelection = useRef(
    initialChoice?.selection ?? initialDraft?.selection,
  );
  const [invalidSelections, setInvalidSelections] = useState<string[]>(
    initialChoice?.invalid ?? [],
  );
  const [setupOpen, setSetupOpen] = useState(false);
  const [input, setInput] = useState<AwsDiscoveryInput>({
    customerId,
    accountId: initialDraft?.accountId ?? savedReference?.accountId ?? "",
    roleArn: initialDraft?.roleArn ?? savedReference?.roleArn ?? "",
    externalId: "",
    regions: [initialDraft?.region ?? savedReference?.region ?? "ap-south-1"],
  });
  const [result, setResult] = useState<AwsDiscovery | undefined>(
    initialInventory,
  );
  const [connectionRevision, setConnectionRevision] = useState(0);
  const [evidenceRevision, setEvidenceRevision] = useState(guided ? 0 : -1);
  const [selection, setSelection] = useState<AwsBaselineSelection | undefined>(
    initialChoice?.selection,
  );
  const revisionRef = useRef(0);
  const selectionRevision = useRef(0);
  const [reuseOpen, setReuseOpen] = useState(false);
  const [reuseError, setReuseError] = useState("");
  const [reuseId, setReuseId] = useState("");
  const [manualConnection, setManualConnection] = useState(false);
  const [connectionId, setConnectionId] = useState(
    initialDraft?.connectionId || savedReference?.connectionId || "",
  );
  const registered = useQuery({
    queryKey: ["customer-cloud-connections", customerId],
    queryFn: () => cloudConnections.list(customerId),
    enabled: Boolean(customerId) && !manualConnection,
  });
  const registeredAccounts =
    registered.data?.filter(
      (item) => item.status === "VERIFIED" && item.customerId === customerId,
    ) ?? [];
  const selectedConnection = registeredAccounts.find(
    (item) =>
      item.connectionId === connectionId &&
      item.accountId === input.accountId &&
      item.roleArn === input.roleArn,
  );
  // Restore only an exact, currently verified tenant/account/role binding.
  useEffect(() => {
    if (manualConnection || connectionId || !input.accountId || !input.roleArn)
      return;
    const matches = registeredAccounts.filter(
      (a) => a.accountId === input.accountId && a.roleArn === input.roleArn,
    );
    if (matches.length === 1) setConnectionId(matches[0].connectionId);
  }, [
    registeredAccounts,
    connectionId,
    manualConnection,
    input.accountId,
    input.roleArn,
  ]);
  const selectConnection = (id: string) => {
    const account = registeredAccounts.find((item) => item.connectionId === id);
    if (id !== connectionId) {
      savedRequest.current = undefined;
      onTrackRequest?.(undefined);
    }
    const sameScope =
      !!account &&
      account.accountId === input.accountId &&
      (!input.roleArn || account.roleArn === input.roleArn);
    if (!sameScope) {
      pendingSelection.current = undefined;
      setSelection(undefined);
      setInvalidSelections([]);
      setSetupOpen(false);
      setResourceStrategy("EXISTING");
      setDesiredResources({});
    }
    setConnectionId(id);
    setInput({
      customerId,
      accountId: account?.accountId ?? "",
      roleArn: account?.roleArn ?? "",
      externalId: "",
      regions: [
        sameScope ? input.regions[0] : (account?.defaultRegion ?? "ap-south-1"),
      ],
    });
    revisionRef.current += 1;
    setConnectionRevision(revisionRef.current);

    setResult(undefined);
    onInvalidate?.(true);
  };
  const approved = useQuery({
    queryKey: ["onboarding-approved-baselines", customerId],
    queryFn: () =>
      environments.list({
        customerId,
        status: "ACTIVE",
        cloudProvider: "AWS",
        page: 0,
        pageSize: 50,
        sort: "environmentName,asc",
      }),
    enabled: reuseOpen && Boolean(customerId),
  });
  const [resourceStrategy, setResourceStrategy] = useState<ResourceStrategy>(
    initialDraft?.strategy ?? "EXISTING",
  );
  const [setupChoice, setSetupChoice] = useState<"MANUAL" | "PLATFORM">(
    "MANUAL",
  );
  const [automaticSetupConfirmed, setAutomaticSetupConfirmed] = useState(false);
  const [desiredResources, setDesiredResources] = useState<
    Partial<Record<ManagedResourceType, string>>
  >(initialDraft?.desiredResources ?? {});
  useEffect(() => {
    if (!onDraftIntent) return;
    onDraftIntent(
      input.accountId && input.roleArn && input.regions[0]
        ? {
            customerId,
            accountId: input.accountId,
            roleArn: input.roleArn,
            region: input.regions[0],
            connectionId,
            selection: selection ?? pendingSelection.current,
            strategy: resourceStrategy,
            desiredResources,
          }
        : undefined,
    );
  }, [
    customerId,
    input.accountId,
    input.roleArn,
    input.regions,
    connectionId,
    selection,
    resourceStrategy,
    desiredResources,
    onDraftIntent,
  ]);
  const mutation = useMutation({
    mutationFn: async (_revision: number) => {
      const requested = { ...input, customerId };
      const value = await environments.discoverAws(
        manualConnection
          ? requested
          : {
              customerId,
              connectionId,
              regions: requested.regions,
              ...(guided ? { inventoryOnly: true as const } : {}),
            },
      );
      if (guided)
        verifyDiscoveryScope(
          value,
          customerId,
          requested.accountId,
          requested.roleArn,
          requested.regions[0],
        );
      else if (
        value.account.accountId !== requested.accountId ||
        value.roleArn !== requested.roleArn ||
        value.regions[0]?.region !== requested.regions[0]
      ) {
        throw new Error(
          "Discovery returned a different account, role or region. Reconnect before continuing.",
        );
      }
      return value;
    },
    onSuccess: (value, revision) => {
      if (revision !== revisionRef.current) return;
      setResult(value);
      setEvidenceRevision(revision);
      const retained = guided
        ? guidedSelection(value, {
            customerId,
            accountId: input.accountId,
            roleArn: input.roleArn,
            region: input.regions[0],
            connectionId,
            selection: pendingSelection.current,
            strategy: resourceStrategy,
            desiredResources,
          })
        : pendingSelection.current &&
          reconcilePendingSelection(value, pendingSelection.current);
      const next = retained
        ? retained.selection
        : defaultAwsBaselineSelection(value);
      setInvalidSelections(retained ? retained.invalid : []);
      if (resourceStrategy === "DEDICATED" && !retained) {
        next.clusterRoleArn =
          value.iamRoles.find(
            (item) =>
              item.roleName === desiredResources.EKS_CLUSTER_ROLE &&
              item.roleType === "CLUSTER" &&
              item.eligibility === "READY",
          )?.roleArn || "";
        next.nodeRoleArn =
          value.iamRoles.find(
            (item) =>
              item.roleName === desiredResources.EKS_NODE_ROLE &&
              item.roleType === "NODE" &&
              item.eligibility === "READY",
          )?.roleArn || "";
        next.kmsKeyArn =
          value.regions[0]?.kmsKeys.find(
            (item) =>
              item.aliasName === desiredResources.KMS_KEY &&
              item.eligibility === "READY",
          )?.keyArn || "";
      }
      pendingSelection.current = next;
      setSelection(next);
      onDiscovered?.(value);
      onStage?.(1);
    },
  });
  const currentEvidence =
    !!result &&
    (manualConnection || !!selectedConnection) &&
    (!guided || !registered.error) &&
    evidenceRevision === connectionRevision &&
    !mutation.isPending &&
    !mutation.error &&
    result.account.accountId === input.accountId &&
    result.roleArn === input.roleArn &&
    result.regions[0]?.region === input.regions[0];
  const refreshDiscovery = () => {
    if (guided) {
      setAutomaticSetupConfirmed(false);
      remediationMutation.reset();
    }
    revisionRef.current += 1;
    setConnectionRevision(revisionRef.current);

    onInvalidate?.(true);
    mutation.mutate(revisionRef.current);
  };
  const region = result?.regions[0];
  const readyClusterRoles =
    result?.iamRoles.filter(
      (item) => item.roleType === "CLUSTER" && item.eligibility === "READY",
    ) ?? [];
  const readyNodeRoles =
    result?.iamRoles.filter(
      (item) => item.roleType === "NODE" && item.eligibility === "READY",
    ) ?? [];
  const readyKmsKeys =
    region?.kmsKeys.filter((item) => item.eligibility === "READY") ?? [];
  const accountSetupRequired =
    Boolean(result) &&
    (!readyClusterRoles.length ||
      !readyNodeRoles.length ||
      !readyKmsKeys.length ||
      !(result?.provisioningRoles.length ?? 0) ||
      !(result?.provisioningSecrets.length ?? 0));
  const generatedDefaults = dedicatedResourceDefaults(
    customerId,
    input.accountId,
  );
  const provisioningRoles =
    result?.provisioningRoles.filter(
      (role) =>
        !guided || role.roleName === generatedDefaults.PROVISIONING_ROLE,
    ) ?? [];
  const secretReferences =
    result?.provisioningSecrets.filter(
      (secret) =>
        !guided || secret.name === generatedDefaults.EXTERNAL_ID_SECRET,
    ) ?? [];
  const discoveredMissingResources = [
    ...(!readyClusterRoles.length ? ["EKS_CLUSTER_ROLE"] : []),
    ...(!readyNodeRoles.length ? ["EKS_NODE_ROLE"] : []),
    ...(!readyKmsKeys.length ? ["KMS_KEY"] : []),
    ...(!provisioningRoles.length ? ["PROVISIONING_ROLE"] : []),
    ...(!secretReferences.length ? ["EXTERNAL_ID_SECRET"] : []),
    ...(!(guided
      ? region?.kubernetesVersions?.some((v) => v.support !== "UNSUPPORTED")
      : region?.kubernetesVersions?.length)
      ? ["KUBERNETES_VERSIONS"]
      : []),
  ];
  const bootstrapResourceNames =
    resourceStrategy === "DEDICATED"
      ? desiredResources
      : Object.fromEntries(
          discoveredMissingResources
            .filter(
              (resource): resource is ManagedResourceType =>
                resource in generatedDefaults,
            )
            .map((resource) => [resource, generatedDefaults[resource]]),
        );
  const namedResourceTypes = managedResourceDefinitions
    .filter(({ type }) => Boolean(desiredResources[type]?.trim()))
    .map(({ type }) => type);
  const desiredResourceReady = (type: ManagedResourceType) => {
    const name = desiredResources[type];
    if (!name || !result) return false;
    if (type === "EKS_CLUSTER_ROLE")
      return result.iamRoles.some(
        (item) =>
          item.roleName === name &&
          item.roleType === "CLUSTER" &&
          item.eligibility === "READY",
      );
    if (type === "EKS_NODE_ROLE")
      return result.iamRoles.some(
        (item) =>
          item.roleName === name &&
          item.roleType === "NODE" &&
          item.eligibility === "READY",
      );
    if (type === "KMS_KEY")
      return result.regions.some((item) =>
        item.kmsKeys.some(
          (key) => key.aliasName === name && key.eligibility === "READY",
        ),
      );
    if (type === "PROVISIONING_ROLE")
      return result.provisioningRoles.some((item) => item.roleName === name);
    return result.provisioningSecrets.some((item) => item.name === name);
  };
  const outstandingNamedResourceTypes = namedResourceTypes.filter(
    (type) => !desiredResourceReady(type),
  );
  const missingResources = [
    ...new Set([
      ...discoveredMissingResources,
      ...outstandingNamedResourceTypes,
    ]),
  ];
  const actionByResource = Object.fromEntries(
    managedResourceDefinitions.map(({ type, action }) => [type, action]),
  );
  const requiresSetup = guided
    ? missingResources.length > 0
    : accountSetupRequired || outstandingNamedResourceTypes.length > 0;
  const inventoryIssues = guided && result ? networkGaps(result) : [];
  if (
    guided &&
    result?.onboardingReadiness?.checks.some(
      (check) => check.code === "ACCOUNT_PLAN" && check.status === "BLOCKED",
    )
  ) {
    inventoryIssues.push("Active AWS account plan");
  }
  // bootstrap_contract.validate_fresh_scope permits only a fresh three-role
  // setup with registration, exact platform names and an existing KMS key.
  const assisted =
    guided &&
    !inventoryIssues.length &&
    missingResources.length === 4 &&
    readyKmsKeys.length > 0 &&
    (
      [
        "EKS_CLUSTER_ROLE",
        "EKS_NODE_ROLE",
        "PROVISIONING_ROLE",
        "EXTERNAL_ID_SECRET",
      ] as const
    ).every(
      (key) =>
        missingResources.includes(key) &&
        bootstrapResourceNames[key] === generatedDefaults[key] &&
        !result?.iamRoles.some(
          (role) => role.roleName === generatedDefaults[key],
        ),
    );
  const gaps = [
    ...inventoryIssues,
    ...missingResources.map((resource) => {
      const entry = managedResourceDefinitions.find(
        (item) => item.type === resource,
      );
      return entry
        ? entry.label.replace(/^Dedicated /, "") +
            " · " +
            bootstrapResourceNames[entry.type]
        : "Supported Kubernetes versions and EKS discovery permissions";
    }),
  ];
  const matchingResources =
    guided && resourceStrategy === "DEDICATED"
      ? managedResourceDefinitions.filter(
          ({ type }) =>
            namedResourceTypes.includes(type) &&
            !outstandingNamedResourceTypes.includes(type),
        )
      : [];
  const dedicated = guided && resourceStrategy === "DEDICATED";
  const planTypes = ["EKS_CLUSTER_ROLE", "EKS_NODE_ROLE", "KMS_KEY"] as const;
  const dedicatedGaps = planTypes.filter((kind) =>
    outstandingNamedResourceTypes.includes(kind),
  );
  const oldNames =
    dedicated &&
    planTypes.some(
      (kind) =>
        !dedicatedNames?.[kind] ||
        desiredResources[kind] !== dedicatedNames[kind],
    );
  const nameConflict = dedicatedGaps.some((kind) =>
    kind === "KMS_KEY"
      ? region?.kmsKeys.some((k) => k.aliasName === desiredResources[kind])
      : result?.iamRoles.some(
          (r) =>
            r.roleName.toLowerCase() === desiredResources[kind]?.toLowerCase(),
        ),
  );
  const dedicatedPlan =
    dedicated &&
    !oldNames &&
    !nameConflict &&
    !inventoryIssues.length &&
    !!connectionId &&
    dedicatedGaps.length > 0 &&
    !missingResources.includes("KUBERNETES_VERSIONS");
  const planResources = dedicated ? dedicatedGaps : missingResources;
  const requestedActions = planResources.map(
    (resource) =>
      actionByResource[resource] ||
      (resource === "KUBERNETES_VERSIONS"
        ? "REPAIR_DISCOVERY_PERMISSIONS"
        : "CREATE_RESOURCE"),
  );
  const requestScope = JSON.stringify([
    actorId,
    customerId,
    input.accountId,
    input.regions[0],
    input.roleArn,
    connectionId,
    ...(guided ? [environmentName, resourceStrategy] : []),
  ]);
  const storageKey = "navigan.bootstrap.request." + requestScope;
  const [trackedRequest, setTrackedRequest] = useState<{
    scope: string;
    id: string;
  }>();
  const [progress, setProgress] = useState<{ id: string; status: string }>();
  const requestPanel = useRef<HTMLElement>(null);
  const setupPanel = useRef<HTMLDivElement>(null);
  function showAction(target: HTMLElement | null) {
    if (!target) return;
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
    target.scrollIntoView?.({
      block: target === setupPanel.current ? "end" : "center",
    });
  }
  const [resumeId, setResumeId] = useState("");
  const rememberRequest = (scope: string, id: string) => {
    if (!/^BRQ-[a-f0-9]{32}$/i.test(id)) return;
    setTrackedRequest({ scope, id });
    if (guided) return;
    try {
      sessionStorage.setItem("navigan.bootstrap.request." + scope, id);
    } catch {
      /* browser storage may be unavailable */
    }
  };
  useEffect(() => {
    setResumeId("");
    setAutomaticSetupConfirmed(false);
    try {
      const saved = savedRequest.current;
      const matches =
        saved &&
        saved.accountId === input.accountId &&
        saved.region === input.regions[0] &&
        saved.roleArn === input.roleArn &&
        saved.connectionId === connectionId;
      // Account-level tracking belongs to the legacy wizard. A guided draft
      // can suggest its own ID, but only Check status starts a lookup.
      if (guided) {
        if (matches) setResumeId(saved.requestId);
        return;
      }
      const id =
        (matches ? saved.requestId : undefined) ??
        sessionStorage.getItem(storageKey);
      if (id && /^BRQ-[a-f0-9]{32}$/i.test(id))
        setTrackedRequest({ scope: requestScope, id });
    } catch {
      /* manual recovery remains available */
    }
  }, [guided, requestScope, storageKey]);
  const trackedId =
    trackedRequest?.scope === requestScope ? trackedRequest.id : "";
  const requestQuery = useQuery({
    queryKey: [
      "bootstrap-remediation-status",
      actorId,
      requestScope,
      trackedId,
    ],
    queryFn: () => environments.getBootstrapRemediation(trackedId),
    ...(guided ? { staleTime: 0 } : {}),
    enabled: Boolean(
      trackedId && currentEvidence && (stage === 1 || stage === 2),
    ),
    refetchInterval: (query) =>
      (stage === 1 || stage === 2) &&
      currentEvidence &&
      !query.state.error &&
      !["REJECTED", "FAILED", "COMPLETED"].includes(
        query.state.data?.status ?? "",
      )
        ? 15000
        : false,
    retry: false,
  });
  const matchesScope = (request: BootstrapRemediation) =>
    request.customerId === customerId &&
    request.accountId === input.accountId &&
    request.region === input.regions[0] &&
    request.discoveryRoleArn === input.roleArn &&
    ((!dedicated && !request.dedicatedEnvironment) ||
      (dedicated &&
        request.dedicatedEnvironment === environmentName &&
        request.dedicatedConnectionId === connectionId));
  const tracked =
    requestQuery.data &&
    !requestQuery.error &&
    requestQuery.data.requestId === trackedId &&
    matchesScope(requestQuery.data)
      ? requestQuery.data
      : undefined;
  useLayoutEffect(() => {
    if (!tracked || !currentEvidence || !selectedConnection) return;
    onTrackRequest?.({
      requestId: tracked.requestId,
      customerId: tracked.customerId,
      accountId: tracked.accountId,
      region: tracked.region,
      roleArn: tracked.discoveryRoleArn,
      connectionId: selectedConnection.connectionId,
    });
  }, [tracked, currentEvidence, selectedConnection, onTrackRequest]);
  const requestOpen =
    tracked && !["REJECTED", "FAILED", "COMPLETED"].includes(tracked.status);
  const awaitingVerification =
    guided &&
    !!trackedId &&
    (tracked?.status !== "COMPLETED" || requestQuery.isFetching);
  const showChecklist =
    guided && currentEvidence && gaps.length > 0 && !awaitingVerification;
  const remediationMutation = useMutation({
    mutationFn: async (_scope: string) => {
      if (
        guided &&
        (!automaticSetupConfirmed ||
          !currentEvidence ||
          !showChecklist ||
          (dedicated ? !dedicatedPlan : !assisted))
      )
        throw new Error("Check the current AWS inventory first.");
      const created = await environments.requestBootstrapRemediation(
        {
          customerId,
          accountId: input.accountId,
          region: input.regions[0],
          discoveryRoleArn: input.roleArn,
          ...(dedicated
            ? {
                dedicatedEnvironment: environmentName,
                dedicatedApply: true,
                dedicatedConnectionId: connectionId,
              }
            : {}),
          missingResources: planResources,
          requestedActions,
          desiredResources: Object.fromEntries(
            Object.entries(bootstrapResourceNames)
              .map(([key, value]) => [key, value?.trim()])
              .filter(
                (entry): entry is [string, string] =>
                  Boolean(entry[1]) &&
                  planResources.some((k) => k === entry[0]),
              ),
          ),
          confirmed: true,
        },
        { key: crypto.randomUUID() },
      );
      if (
        guided &&
        (!matchesScope(created) ||
          (dedicated &&
            (created.dedicatedEnvironment !== environmentName ||
              !created.dedicatedApply ||
              created.missingResources.length !== planResources.length ||
              Object.keys(created.desiredResources).length !==
                planResources.length ||
              planResources.some(
                (kind, i) =>
                  created.missingResources[i] !== kind ||
                  created.requestedActions[i] !== requestedActions[i] ||
                  created.desiredResources[kind] !==
                    bootstrapResourceNames[kind as ManagedResourceType],
              ))) ||
          created.status !== "REQUESTED" ||
          created.version !== 1 ||
          !/^BRQ-[a-f0-9]{32}$/i.test(created.requestId))
      ) {
        throw new Error(
          "Could not verify a new setup request for this account. Check with the platform team before trying again.",
        );
      }
      return created;
    },
    onSuccess: (value, scope) => {
      setAutomaticSetupConfirmed(false);
      rememberRequest(scope, value.requestId);
      if (guided && scope === requestScope && selectedConnection)
        onCreated?.({
          requestId: value.requestId,
          customerId: value.customerId,
          accountId: value.accountId,
          region: value.region,
          roleArn: value.discoveryRoleArn,
          connectionId: selectedConnection.connectionId,
        });
    },
    onError: (error, scope) => {
      if (guided) {
        setAutomaticSetupConfirmed(false);
        return;
      }
      if (
        error instanceof ApiError &&
        error.code === "REMEDIATION_ALREADY_OPEN" &&
        typeof error.details?.requestId === "string"
      ) {
        rememberRequest(scope, error.details.requestId);
      }
    },
  });
  const setupConflict =
    remediationMutation.error instanceof ApiError &&
    remediationMutation.error.code === "REMEDIATION_ALREADY_OPEN";
  const readiness = useMemo(() => {
    if (!result || !selection) return undefined;
    const baseline = validateAwsBaselineSelection(
      result,
      selection,
      costCenter,
    );
    const fulfilment: ReadinessCheck = {
      id: "resource-fulfilment",
      label: "Dedicated resource fulfilment",
      passed: outstandingNamedResourceTypes.length === 0,
      details:
        namedResourceTypes.length === 0
          ? "No outstanding named-resource requests"
          : outstandingNamedResourceTypes.length === 0
            ? "Every requested dedicated resource was verified by rediscovery"
            : `${outstandingNamedResourceTypes.length} requested resource${outstandingNamedResourceTypes.length === 1 ? "" : "s"} must be created and verified by rediscovery`,
    };
    const checks = [...baseline.checks, fulfilment];
    return {
      checks,
      ready: checks.every(
        (item) => item.id === "installer-capacity" || item.passed,
      ),
    };
  }, [
    result,
    selection,
    costCenter,
    namedResourceTypes.length,
    outstandingNamedResourceTypes.length,
  ]);
  const count = result
    ? Object.values(result.counts).reduce((sum, value) => sum + value, 0)
    : 0;
  const set = (key: keyof AwsDiscoveryInput, value: string | string[]) => {
    if (key === "regions" || key === "accountId" || key === "roleArn") {
      savedRequest.current = undefined;
      onTrackRequest?.(undefined);
      pendingSelection.current = undefined;
      setSelection(undefined);
      setInvalidSelections([]);
      setSetupOpen(false);
    }
    setInput((current) => ({ ...current, [key]: value }));
    revisionRef.current += 1;
    setConnectionRevision(revisionRef.current);

    onInvalidate?.(true);
  };
  const select = (change: Partial<AwsBaselineSelection>) => {
    selectionRevision.current += 1;
    if (selection) {
      const next = { ...selection, ...change };
      pendingSelection.current = next;
      setSelection(next);
      setInvalidSelections([]);
    }

    onInvalidate?.();
  };
  const apply = () => {
    if (
      !currentEvidence ||
      !result ||
      !selection ||
      !readiness?.ready ||
      requiresSetup ||
      awaitingVerification ||
      !identityComplete ||
      !canReview
    )
      return;
    onApply(
      baselineFrom(result, selection, environmentType, owner, costCenter),
    );

    onStage?.(3);
  };
  const chooseResourceStrategy = (strategy: ResourceStrategy) => {
    if (guided && result) {
      remediationMutation.reset();
      const names = strategy === "DEDICATED" ? (dedicatedNames ?? {}) : {};
      const { selection: next } = guidedSelection(result, {
        customerId,
        accountId: input.accountId,
        roleArn: input.roleArn,
        region: input.regions[0],
        connectionId,
        strategy,
        desiredResources: names,
      });
      pendingSelection.current = next;
      setSelection(next);
      setInvalidSelections([]);
      setDesiredResources(names);
      setResourceStrategy(strategy);
      setAutomaticSetupConfirmed(false);
      onInvalidate?.();
      return;
    }
    setResourceStrategy(strategy);
    pendingSelection.current = undefined;
    setSelection(undefined);
    setInvalidSelections([]);
    setDesiredResources(
      strategy === "DEDICATED"
        ? dedicatedResourceDefaults(customerId, input.accountId)
        : {},
    );
    setAutomaticSetupConfirmed(false);
    revisionRef.current += 1;
    setConnectionRevision(revisionRef.current);

    onInvalidate?.(true);
  };
  const trust = result?.connectorTrust;
  const currentTrust =
    currentEvidence &&
    trust &&
    trust.customerId === customerId &&
    trust.accountId === input.accountId &&
    result?.roleArn === input.roleArn
      ? trust
      : undefined;
  const downloadRequestedVariables = (approved = false) => {
    const documentBody = {
      region: input.regions[0],
      customer_id: customerId,
      customer_account_id: input.accountId,
      ...(approved ? {} : { navigan_connector_roles: currentTrust?.roles }),
      ...requestedResourceVariables(
        approved ? (tracked?.desiredResources ?? {}) : bootstrapResourceNames,
      ),
    };
    const blob = new Blob([JSON.stringify(documentBody, null, 2) + "\n"], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `navigan-${customerId || "customer"}-resource-request.auto.tfvars.json`;
    anchor.click();
    URL.revokeObjectURL(url);
  };
  const availableEgress =
    region && selection
      ? eligibleEgress(region, selection.vpcId)
      : { nat: false, endpoints: false };
  const reuseMutation = useMutation({
    mutationFn: async ({
      id,
    }: {
      id: string;
      revision: number;
      selectionRevision: number;
    }) => {
      const current = await environments.get(id);
      if (
        current.customerId !== customerId ||
        current.status !== "ACTIVE" ||
        current.approvedStatus !== "ACTIVE" ||
        !current.approvedVersion
      ) {
        throw new Error(
          "Select an active approved environment for this customer.",
        );
      }
      const approvedSnapshot = await environments.version(
        id,
        current.approvedVersion,
      );
      const rechecked = await environments.get(id);
      if (
        rechecked.customerId !== customerId ||
        rechecked.status !== "ACTIVE" ||
        rechecked.approvedStatus !== "ACTIVE" ||
        rechecked.approvedVersion !== current.approvedVersion ||
        rechecked.version !== current.version ||
        approvedSnapshot.environmentId !== id ||
        approvedSnapshot.customerId !== customerId ||
        approvedSnapshot.version !== current.approvedVersion ||
        approvedSnapshot.status !== "APPROVED" ||
        approvedSnapshot.cloudProvider !== "AWS" ||
        approvedSnapshot.kubernetesDistribution !== "EKS"
      ) {
        throw new Error(
          "The approved baseline changed during selection. Refresh and try again.",
        );
      }
      return {
        ...rechecked,
        version: current.approvedVersion,
        configuration: approvedSnapshot.configuration,
      };
    },
    onSuccess: (value, request) => {
      if (request.revision !== revisionRef.current) return;
      if (request.selectionRevision !== selectionRevision.current) return;
      const reused =
        currentEvidence &&
        result &&
        reusableAwsBaseline(value, result, customerId);
      if (!reused || resourceStrategy !== "EXISTING") {
        setReuseError(
          "The approved baseline no longer matches the current account, region or discovered resources. Select resources explicitly.",
        );
        return;
      }
      select(reused);
      setReuseError("");
    },
  });
  const canDiscover =
    !disabled &&
    !mutation.isPending &&
    !remediationMutation.isPending &&
    (guided || identityComplete) &&
    Boolean(customerId) &&
    /^[0-9]{12}$/.test(input.accountId) &&
    Boolean(input.roleArn) &&
    (manualConnection
      ? Boolean(input.externalId)
      : Boolean(selectedConnection)) &&
    (guided ||
      resourceStrategy !== "DEDICATED" ||
      namedResourceTypes.length === managedResourceDefinitions.length);
  const executionStatus =
    progress?.id === trackedId ? progress.status : "LOADING";
  const guide = discoveryGuide({
    checking: mutation.isPending,
    current: !!currentEvidence,
    pending: !!awaitingVerification,
    request: tracked?.status,
    execution: executionStatus,
    busy: requestQuery.isFetching,
    missing: gaps.length,
    plan: !!(
      (dedicated ? dedicatedPlan : assisted) &&
      !trackedId &&
      !setupConflict
    ),
    preview: !!tracked?.dedicatedEnvironment && !tracked.dedicatedApply,
    autoVerify: !!tracked?.dedicatedApply,
    verified: tracked?.status === "COMPLETED" && !!tracked.dedicatedApply,
    sharedOnly:
      dedicated &&
      !dedicatedGaps.length &&
      !inventoryIssues.length &&
      !missingResources.includes("KUBERNETES_VERSIONS"),
    conflict: setupConflict,
    saved: !!resumeId && !trackedId,
    submitting: remediationMutation.isPending,
  });
  return (
    <div className={`environment-discovery-layout onboarding-stage-${stage}`}>
      {guided &&
        guideTarget &&
        stage === 1 &&
        createPortal(
          <div className="env-v2-guide">
            <div>
              <span>
                <CheckCircle2 size={14} aria-hidden="true" /> {guide[0]}
              </span>
              <span aria-hidden="true">›</span>
              <strong>2 of 4 · {guide[1]}</strong>
            </div>
            <p>
              <b>Next</b> · {guide[2]}
            </p>
          </div>,
          guideTarget,
        )}
      {actionTarget &&
        stage === 0 &&
        createPortal(
          <Button
            type="button"
            disabled={!canDiscover}
            onClick={() =>
              currentEvidence ? onStage?.(1) : refreshDiscovery()
            }
          >
            {mutation.isPending ? "Checking account…" : "Check readiness"}
          </Button>,
          actionTarget,
        )}
      {guided &&
        actionTarget &&
        stage === 1 &&
        createPortal(
          currentEvidence &&
            (awaitingVerification || (resumeId && !trackedId)) ? (
            <Button
              type="button"
              onClick={() => {
                const target =
                  requestPanel.current?.querySelector<HTMLElement>(
                    'section[aria-label="Governed bootstrap execution"]',
                  ) ?? requestPanel.current;
                showAction(target);
              }}
            >
              {awaitingVerification ? "View next action" : "Review request ID"}{" "}
              <ArrowRight size={16} />
            </Button>
          ) : showChecklist ? (
            <Button
              type="button"
              onClick={() => showAction(setupPanel.current)}
            >
              Review setup <ArrowRight size={16} />
            </Button>
          ) : !currentEvidence ? (
            <Button
              type="button"
              variant="secondary"
              disabled={!canDiscover}
              onClick={refreshDiscovery}
            >
              <RefreshCw size={16} aria-hidden="true" /> Check again
            </Button>
          ) : (
            <Button
              type="button"
              disabled={
                disabled ||
                !currentEvidence ||
                requiresSetup ||
                !!inventoryIssues.length ||
                awaitingVerification ||
                remediationMutation.isPending
              }
              onClick={() => onStage?.(2)}
            >
              Select resources <ArrowRight size={16} aria-hidden="true" />
            </Button>
          ),
          actionTarget,
        )}
      {!guided &&
        actionTarget &&
        stage === 1 &&
        createPortal(
          <Button
            type="button"
            disabled={
              !currentEvidence ||
              disabled ||
              remediationMutation.isPending ||
              (setupOpen &&
                !trackedId &&
                setupChoice === "PLATFORM" &&
                requiresSetup &&
                !automaticSetupConfirmed)
            }
            onClick={() => {
              if (requiresSetup && !trackedId && !setupOpen) setSetupOpen(true);
              else if (
                requiresSetup &&
                !trackedId &&
                setupChoice === "PLATFORM"
              )
                remediationMutation.mutate(requestScope);
              else onStage?.(2);
            }}
          >
            {remediationMutation.isPending
              ? "Submitting request…"
              : requiresSetup && !trackedId && !setupOpen
                ? "Resolve prerequisites"
                : requiresSetup && !trackedId && setupChoice === "PLATFORM"
                  ? "Request bootstrap approval"
                  : requiresSetup
                    ? "Preview infrastructure"
                    : "Select infrastructure"}
          </Button>,
          actionTarget,
        )}
      {actionTarget &&
        stage === 2 &&
        createPortal(
          <Button
            type="button"
            disabled={
              disabled ||
              !currentEvidence ||
              !readiness?.ready ||
              requiresSetup ||
              awaitingVerification ||
              remediationMutation.isPending ||
              !identityComplete ||
              !canReview
            }
            onClick={apply}
          >
            Review environment
          </Button>,
          actionTarget,
        )}
      <section className="panel aws-discovery-panel" hidden={stage !== 0}>
        <div className="environment-section-heading">
          <div className="environment-cloud-logos" aria-hidden="true">
            <img
              src="/logos/amazonwebservices.svg"
              width={38}
              height={30}
              alt=""
            />
            <img src="/logos/amazoneks.svg" width={28} height={28} alt="" />
          </div>
          <div>
            <h2>Account &amp; region</h2>
          </div>
          <span className="security-chip">
            <LockKeyhole size={15} /> STS temporary access
          </span>
        </div>
        <div className="registered-connection-card">
          {!manualConnection && (
            <>
              {registered.error && (
                <ErrorNotice
                  error={registered.error}
                  onRetry={() => void registered.refetch()}
                />
              )}
              <label className="field">
                Connected AWS account *
                <select
                  value={connectionId}
                  disabled={!customerId || registered.isPending}
                  onChange={(event) => selectConnection(event.target.value)}
                >
                  <option value="">
                    {registered.isFetching
                      ? "Loading accounts…"
                      : "Select a connected AWS account"}
                  </option>
                  {registeredAccounts.map((account) => (
                    <option
                      key={account.connectionId}
                      value={account.connectionId}
                    >
                      {account.accountId} · Connected
                    </option>
                  ))}
                </select>
              </label>
              {selectedConnection && (
                <div>
                  <div className="registered-connection-status">
                    <CheckCircle2 size={16} /> AWS discovery role verified
                  </div>
                  <AccountPlanNotice plan={selectedConnection.accountPlan} />
                </div>
              )}
              {customerId &&
                !registered.isFetching &&
                !registered.error &&
                !registeredAccounts.length && (
                  <p className="account-selection-notice" role="status">
                    No verified AWS accounts for this customer. Use Cloud
                    Accounts in the main navigation to verify an existing
                    connection or connect a new account.
                  </p>
                )}
              {allowLegacy && (
                <button
                  type="button"
                  className="onboarding-advanced-link"
                  onClick={() => {
                    selectConnection("");
                    setManualConnection(true);
                  }}
                >
                  Advanced: legacy manual discovery
                </button>
              )}
            </>
          )}
          {manualConnection && (
            <>
              <p className="notice">
                Legacy discovery is retained for existing integrations. For
                repeat use, register the account at the customer level.
              </p>
              <button
                type="button"
                className="onboarding-advanced-link"
                onClick={() => {
                  selectConnection("");
                  setManualConnection(false);
                }}
              >
                Use connected customer account
              </button>
            </>
          )}
        </div>
        <div className="environment-identity-grid discovery-connection-grid">
          {manualConnection && (
            <label className="field">
              AWS account ID *
              <input
                required
                title="12-digit customer AWS account identifier"
                inputMode="numeric"
                pattern="[0-9]{12}"
                maxLength={12}
                value={input.accountId}
                onChange={(event) => set("accountId", event.target.value)}
                placeholder="123456789012"
              />
              <small>12-digit customer AWS account identifier</small>
            </label>
          )}
          <label className="field">
            Primary region *
            <select
              title="One AWS region per environment profile"
              value={input.regions[0]}
              onChange={(event) => set("regions", [event.target.value])}
            >
              {Array.from(new Set([...awsRegions, input.regions[0]])).map(
                (value) => (
                  <option key={value}>{value}</option>
                ),
              )}
            </select>
            <small>One AWS region per environment profile</small>
          </label>
          {manualConnection && (
            <>
              <label className="field discovery-wide-field">
                Discovery role ARN *
                <input
                  required
                  maxLength={2048}
                  title="Read-only role trusted by the Navigan discovery Lambda"
                  value={input.roleArn}
                  onChange={(event) => set("roleArn", event.target.value)}
                  placeholder="arn:aws:iam::123456789012:role/NaviganDiscoveryRole"
                />
                <small>
                  Read-only role trusted by the Navigan discovery Lambda
                </small>
              </label>
              <label className="field discovery-wide-field">
                External ID *
                <input
                  required
                  type="password"
                  maxLength={1224}
                  value={input.externalId}
                  onChange={(event) => set("externalId", event.target.value)}
                  autoComplete="new-password"
                  placeholder="Enter external ID"
                />
                <small>Used only for this authorized discovery session.</small>
              </label>
            </>
          )}
        </div>
        <details
          className="account-setup-panel resource-strategy-panel"
          open={resourceStrategy === "DEDICATED" ? true : undefined}
        >
          <summary>
            Resource strategy ·{" "}
            {resourceStrategy === "EXISTING"
              ? "Use existing resources"
              : "Dedicated resources"}
          </summary>
          <div className="account-setup-heading">
            <div>
              <h3>Resource strategy</h3>
            </div>
            <span className="security-chip">
              <ShieldCheck size={15} />
              Governed workflow
            </span>
          </div>
          <div className="account-setup-options">
            <label
              className={
                resourceStrategy === "EXISTING"
                  ? "account-setup-option selected"
                  : "account-setup-option"
              }
            >
              <input
                type="radio"
                name="resource-strategy"
                checked={resourceStrategy === "EXISTING"}
                onChange={() => chooseResourceStrategy("EXISTING")}
              />
              <span>
                <strong>Fetch existing eligible resources</strong>
                <p>
                  Discover eligible resources; bootstrap missing prerequisites.
                </p>
              </span>
            </label>
            <label
              className={
                resourceStrategy === "DEDICATED"
                  ? "account-setup-option selected"
                  : "account-setup-option"
              }
            >
              <input
                type="radio"
                name="resource-strategy"
                checked={resourceStrategy === "DEDICATED"}
                onChange={() => chooseResourceStrategy("DEDICATED")}
              />
              <span>
                <strong>Dedicated resource request</strong>
                <p>
                  Request customer-specific resources; discover networks
                  read-only.
                </p>
              </span>
            </label>
          </div>
          {resourceStrategy === "DEDICATED" && (
            <div className="account-setup-next-step">
              <div>
                <strong>Dedicated resource names</strong>
                <p>
                  Review the generated names or replace them with names
                  compliant with the customer&apos;s AWS naming standard. Every
                  field is required and becomes immutable approval evidence.
                </p>
              </div>
              <div className="baseline-field-grid">
                {managedResourceDefinitions.map((resource) => (
                  <label className="field" key={resource.type}>
                    {resource.label} *
                    <input
                      required
                      maxLength={128}
                      pattern="[A-Za-z0-9/_+=.@-]+"
                      value={desiredResources[resource.type] || ""}
                      readOnly={resource.type === "PROVISIONING_ROLE"}
                      placeholder={resource.placeholder}
                      onChange={(event) => {
                        setDesiredResources((current) => ({
                          ...current,
                          [resource.type]: event.target.value,
                        }));
                        revisionRef.current += 1;
                        setConnectionRevision(revisionRef.current);

                        onInvalidate?.(true);
                      }}
                    />
                    {resource.type === "PROVISIONING_ROLE" && (
                      <small>
                        Standardized because cluster automation expects this
                        trusted role name.
                      </small>
                    )}
                  </label>
                ))}
              </div>
              <div className="notice">
                <ShieldCheck size={20} aria-hidden="true" />
                <div>
                  <strong>Safe generation boundary</strong>
                  <p>
                    Navigan generates reviewed Terraform variables and bootstrap
                    code. Users cannot supply scripts, policies, credentials or
                    executable content.
                  </p>
                </div>
              </div>
            </div>
          )}
        </details>
        <p className="muted">
          Discovery is read-only. No infrastructure changes.
        </p>
        {allowLegacy && customerId && (
          <details
            className="account-setup-next-step"
            aria-label="Guided AWS account setup"
          >
            <summary>Advanced setup resources</summary>
            <a
              className="button button-secondary account-setup-download"
              href="/downloads/navigan-aws-account-setup-v1.0.2.zip"
              download
            >
              <Download size={16} aria-hidden="true" />
              Download guided AWS account setup
            </a>
            <p>
              Review the base and regional Fargate plans together. Existing
              accounts must reuse their original states. The preview does not
              apply changes.
            </p>
          </details>
        )}
        {currentTrust && !mutation.isPending && (
          <details
            className="account-setup-next-step"
            aria-label="Installer trust review"
          >
            <summary>Platform installation access · technical details</summary>
            <p>
              Account {currentTrust.accountId} · Exact IAM principals only.
              Recheck role assumption in cluster Operations.
            </p>
            {(["automatic", "manual"] as const).map((path) => (
              <p key={path}>
                <strong>
                  {path === "automatic"
                    ? "Automatic installation"
                    : "Restart and status"}
                </strong>
                {" · "}
                {currentTrust[path] === "LISTED"
                  ? "Listed in trust"
                  : currentTrust[path] === "NOT_LISTED"
                    ? "Not listed"
                    : "Unverified"}
                {currentTrust.roles && (
                  <>
                    <br />
                    <code style={{ overflowWrap: "anywhere" }}>
                      {currentTrust.roles[path]}
                    </code>
                  </>
                )}
              </p>
            ))}
            <p>
              Have the AWS administrator compare both roles with the deployed
              stack. For an existing account, review the trust and session
              restrictions in the original Terraform state. Preserve the
              provisioning External ID.
            </p>
            <a
              href="/downloads/navigan-aws-customer-bootstrap-v1.1.9.zip"
              download
            >
              Download AWS administrator package v1.1.9
            </a>
          </details>
        )}
        {(mutation.isPending || remediationMutation.isPending) && (
          <section className="environment-operation" aria-live="polite">
            <header>
              <span className="operation-spinner" aria-hidden="true" />
              <div>
                <strong>
                  {mutation.isPending
                    ? "Reading the customer AWS account"
                    : "Preparing the governed remediation request"}
                </strong>
                <p>
                  This screen updates automatically. You can continue watching
                  the checks below.
                </p>
              </div>
            </header>
            <div className="environment-operation-steps">
              {(mutation.isPending
                ? [
                    "Assume tenant discovery role",
                    "Read network and IAM inventory",
                    "Check encryption and regional capacity",
                    "Prepare eligible resource list",
                  ]
                : [
                    "Validate requested resources",
                    "Validate request scope",
                    "Record approval request",
                  ]
              ).map((label, index) => (
                <div className={index === 0 ? "active" : ""} key={label}>
                  <span aria-hidden="true" />
                  <p>
                    <strong>{label}</strong>
                    <small>{index === 0 ? "In progress" : "Queued"}</small>
                  </p>
                </div>
              ))}
            </div>
            <div className="environment-operation-log" role="log">
              <p>
                <time>{new Date().toLocaleTimeString()}</time>
                <span>
                  {mutation.isPending
                    ? "Secure discovery request accepted. Waiting for AWS inventory."
                    : "Remediation request accepted. Preparing review evidence."}
                </span>
              </p>
            </div>
          </section>
        )}
        {stage === 0 && mutation.error && (
          <ErrorNotice error={mutation.error} />
        )}
      </section>
      <section
        className="panel environment-studio-infrastructure onboarding-readiness-stage"
        hidden={stage !== 1}
      >
        <div className="environment-section-heading">
          <h2 className={guided ? "env-v2-question" : undefined}>
            {guided
              ? "Which resources do you want to use?"
              : "Account readiness"}
          </h2>
          {!showChecklist && (
            <Button
              type="button"
              variant="secondary"
              disabled={!canDiscover}
              onClick={refreshDiscovery}
            >
              <RefreshCw size={16} />{" "}
              {mutation.isPending ? "Checking…" : "Refresh AWS inventory"}
            </Button>
          )}
        </div>
        {stage === 1 && mutation.error && (
          <ErrorNotice error={mutation.error} />
        )}
        {currentEvidence && result && region && selection ? (
          <>
            {guided ? (
              <div className="env-v2-account">
                <CheckCircle2 size={17} aria-hidden="true" />
                <strong>AWS account {result.account.accountId}</strong>
                <span>
                  · {region.region} · Checked {formatDate(result.fetchedAt)}
                </span>
              </div>
            ) : (
              <div className="notice notice-success discovery-success">
                <CheckCircle2 size={22} />
                <div>
                  <strong>
                    AWS account {result.account.accountId} connected
                  </strong>
                  <p>
                    {count} references discovered · {region.region}
                  </p>
                </div>
                <span className="metadata">
                  Fetched {formatDate(result.fetchedAt)}
                </span>
              </div>
            )}
            {guided && (
              <section
                className="env-v2-strategy"
                aria-label="Resource options"
              >
                <div className="env-v2-choice">
                  <label>
                    <input
                      type="radio"
                      name="resource-choice"
                      checked={resourceStrategy === "EXISTING"}
                      disabled={remediationMutation.isPending || disabled}
                      onChange={() => chooseResourceStrategy("EXISTING")}
                      aria-labelledby="env-v2-existing"
                      aria-describedby="env-v2-existing-help"
                    />
                    <span>
                      <strong id="env-v2-existing">
                        Use existing resources
                      </strong>
                      <span id="env-v2-existing-help">
                        Choose a network, roles and an encryption key already in
                        this account.
                      </span>
                    </span>
                    <Layers3 size={22} aria-hidden="true" />
                  </label>
                  <label>
                    <input
                      type="radio"
                      name="resource-choice"
                      checked={resourceStrategy === "DEDICATED"}
                      disabled={remediationMutation.isPending || disabled}
                      onChange={() => chooseResourceStrategy("DEDICATED")}
                      aria-labelledby="env-v2-dedicated"
                      aria-describedby="env-v2-dedicated-help"
                    />
                    <span>
                      <strong id="env-v2-dedicated">
                        Use dedicated resources
                      </strong>
                      <span id="env-v2-dedicated-help">
                        Use EKS roles and a key named for this environment. The
                        network and provisioning access stay shared.
                      </span>
                    </span>
                    <ShieldCheck size={22} aria-hidden="true" />
                  </label>
                </div>
                {awaitingVerification ? null : showChecklist ? (
                  <div
                    className="env-v2-message env-v2-attention"
                    ref={setupPanel}
                  >
                    <AlertTriangle size={23} aria-hidden="true" />
                    <div>
                      <strong role="status">
                        {gaps.length}{" "}
                        {gaps.length === 1 ? "item needs" : "items need"}{" "}
                        attention
                      </strong>
                      <p>
                        {dedicated
                          ? "Review what this environment needs. Shared access is handled separately."
                          : "Send the checklist to the customer’s cloud administrator."}{" "}
                        If setup was completed outside Navigan, select{" "}
                        <b>Check again</b>.
                      </p>
                      {dedicated && dedicatedGaps.length > 0 && (
                        <section className="env-v2-gap-group">
                          <strong>For {environmentName}</strong>
                          <p>
                            {dedicatedGaps
                              .map((kind) =>
                                kind === "KMS_KEY"
                                  ? "KMS key and alias"
                                  : kind === "EKS_NODE_ROLE"
                                    ? "EKS node role"
                                    : "EKS cluster role",
                              )
                              .join(" · ")}
                          </p>
                        </section>
                      )}
                      {dedicated && gaps.length > dedicatedGaps.length && (
                        <section className="env-v2-gap-group">
                          <strong>Shared account setup</strong>
                          <ul>
                            {gaps
                              .filter(
                                (_, i) =>
                                  !planTypes.some(
                                    (kind) =>
                                      kind ===
                                      missingResources[
                                        i - inventoryIssues.length
                                      ],
                                  ),
                              )
                              .map((item) => (
                                <li key={item}>{item.split(" · ")[0]}</li>
                              ))}
                          </ul>
                        </section>
                      )}
                      <details className="env-v2-matches">
                        <summary>View checklist and AWS resource names</summary>
                        <ul>
                          {gaps.map((item) => (
                            <li key={item}>{item}</li>
                          ))}
                        </ul>
                      </details>
                      {missingResources.includes("EXTERNAL_ID_SECRET") && (
                        <p>
                          Ask the Navigan team to register the provisioning
                          secret. Never send credentials or External IDs.
                        </p>
                      )}
                      <div className="env-v2-setup-tools">
                        <Button
                          type="button"
                          variant="secondary"
                          onClick={() => {
                            const text = [
                              "Environment · " + environmentName,
                              "Customer · " + customerId,
                              "Account · " + input.accountId,
                              "Region · " + region.region,
                              "Please verify existing resources and create only missing prerequisites under your change controls.",
                              ...gaps.map((item) => "- " + item),
                              ...(missingResources.includes(
                                "EXTERNAL_ID_SECRET",
                              )
                                ? [
                                    "The Navigan team handles provisioning secret registration.",
                                  ]
                                : []),
                              "Do not send credentials or External IDs. Confirm when the inventory can be refreshed.",
                            ].join("\n");
                            const url = URL.createObjectURL(
                              new Blob([text], { type: "text/plain" }),
                            );
                            const link = document.createElement("a");
                            link.href = url;
                            link.download = "navigan-resource-request.txt";
                            link.click();
                            URL.revokeObjectURL(url);
                          }}
                        >
                          <Download size={16} aria-hidden="true" /> Download
                          checklist
                        </Button>
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={!canDiscover}
                          onClick={refreshDiscovery}
                        >
                          <RefreshCw size={16} aria-hidden="true" /> Check again
                        </Button>
                      </div>
                      {setupConflict && !trackedId && (
                        <div className="env-v2-assist" role="alert">
                          <strong>
                            {dedicated
                              ? "A plan request is already open for this environment"
                              : "Another setup request is open for this account"}
                          </strong>
                          <p>
                            No new plan was created. Ask the platform team to
                            review the open request before requesting a new
                            plan. You can still check AWS inventory.
                          </p>
                        </div>
                      )}
                      {dedicated && oldNames && (
                        <p role="alert">
                          This draft uses earlier names. Confirm existing
                          resources with your administrator. To request new
                          names, switch to existing resources and back to
                          dedicated resources.
                        </p>
                      )}
                      {dedicated && nameConflict && (
                        <p role="alert">
                          A matching name is already in use. Ask your
                          administrator to check it before requesting a plan.
                        </p>
                      )}
                      {(dedicated ? dedicatedPlan : assisted) &&
                        !trackedId &&
                        !setupConflict && (
                          <div className="env-v2-assist">
                            {dedicated ? (
                              <>
                                <strong>
                                  Request a plan for {environmentName}
                                </strong>
                                <p>
                                  A Platform Architect reviews the request for
                                  dedicated resources. After the customer
                                  authorizes planning, generate the plan.
                                  Applying it requires a second review, separate
                                  AWS access and your confirmation.
                                </p>
                              </>
                            ) : (
                              <p>
                                Navigan can prepare a new Terraform plan for the
                                three missing roles and secret registration.
                                This requires an approved KMS key and separate
                                customer authorization.
                              </p>
                            )}
                            <label>
                              <input
                                type="checkbox"
                                checked={automaticSetupConfirmed}
                                disabled={
                                  disabled || remediationMutation.isPending
                                }
                                onChange={(event) =>
                                  setAutomaticSetupConfirmed(
                                    event.target.checked,
                                  )
                                }
                              />{" "}
                              {dedicated
                                ? "Request a new plan for review. This step creates no resources."
                                : "Request a plan for independent review. This does not authorize execution."}
                            </label>
                            <Button
                              type="button"
                              disabled={
                                !automaticSetupConfirmed ||
                                disabled ||
                                remediationMutation.isPending
                              }
                              onClick={() =>
                                remediationMutation.mutate(requestScope)
                              }
                            >
                              {dedicated
                                ? "Request dedicated plan"
                                : "Request setup approval"}
                            </Button>
                            {remediationMutation.error && (
                              <ErrorNotice error={remediationMutation.error} />
                            )}
                          </div>
                        )}
                    </div>
                  </div>
                ) : (
                  <div className="env-v2-message env-v2-next" role="status">
                    <CheckCircle2 size={23} aria-hidden="true" />
                    <div>
                      <strong>
                        Next, choose your network and security settings
                      </strong>
                      <p>
                        {resourceStrategy === "DEDICATED" ? (
                          "Confirm the matching names with your administrator first. Then select your network and security groups."
                        ) : (
                          <>
                            Click <b>Select resources</b> to pick a VPC,
                            subnets, security groups, IAM roles and an
                            encryption key.
                          </>
                        )}{" "}
                        This step makes no changes in AWS.
                      </p>
                    </div>
                  </div>
                )}
                {matchingResources.length > 0 && (
                  <details className="env-v2-matches">
                    <summary>
                      Matching resource names ({matchingResources.length})
                    </summary>
                    <p>
                      Confirm with the administrator that these resources can be
                      used for this environment.
                    </p>
                    <ul>
                      {matchingResources.map(({ type, label }) => (
                        <li key={type}>
                          {label} · {desiredResources[type]}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                {resourceStrategy === "EXISTING" && (
                  <details className="env-v2-matches" open={!trackedId}>
                    <summary>AWS inventory</summary>
                    <dl className="env-v2-counts">
                      {Object.entries({
                        VPCs: region.vpcs.length,
                        "Private subnets": region.subnets.filter(
                          (item) =>
                            item.type === "PRIVATE" &&
                            !item.mapPublicIpOnLaunch &&
                            item.availableIpAddressCount > 0,
                        ).length,
                        "Security groups": region.securityGroups.length,
                        "Cluster roles": readyClusterRoles.length,
                        "Node roles": readyNodeRoles.length,
                        "KMS keys": readyKmsKeys.length,
                        "Provisioning roles": provisioningRoles.length,
                        "Secret references": secretReferences.length,
                      }).map(([label, value]) => (
                        <div key={label}>
                          <dt>{label}</dt>
                          <dd>{value}</dd>
                        </div>
                      ))}
                    </dl>
                  </details>
                )}
              </section>
            )}
            <section
              ref={requestPanel}
              tabIndex={-1}
              className={
                guided && !trackedId
                  ? "env-v2-resume"
                  : "discovery-selection wizard-bootstrap-status"
              }
              aria-label={
                guided ? "Setup request status" : "Bootstrap request status"
              }
            >
              {trackedId ? (
                <>
                  <h3>
                    {guided ? "Setup request status" : "Bootstrap request"}
                  </h3>
                  <details>
                    <summary>Request reference</summary>
                    <p className="metadata">{trackedId}</p>
                  </details>
                  {requestQuery.isPending ? (
                    <p>Checking request status…</p>
                  ) : tracked ? (
                    <p role="status">
                      <strong>
                        {tracked.dedicatedApply &&
                        tracked.status === "COMPLETED"
                          ? "Dedicated resources verified in AWS"
                          : tracked.dedicatedApply &&
                              tracked.status === "APPROVED"
                            ? "Dedicated resource setup"
                            : tracked.dedicatedEnvironment &&
                                tracked.status === "COMPLETED"
                              ? "Dedicated plan ready for review"
                              : {
                                  REQUESTED:
                                    "Awaiting Platform Architect approval",
                                  APPROVED: "Approved for planning only",
                                  REJECTED: "Rejected",
                                  PLAN_RUNNING: "Planning",
                                  PLAN_READY:
                                    "Plan ready; apply not authorized here",
                                  APPLY_RUNNING: "Execution in progress",
                                  COMPLETED:
                                    "Completed; refresh inventory to verify selections",
                                  FAILED: "Verification failed",
                                }[tracked.status]}
                      </strong>
                      {tracked.status === "APPROVED" &&
                        !tracked.dedicatedApply &&
                        " · No automatic Terraform apply has been initiated."}
                    </p>
                  ) : (
                    <p role="alert">
                      Request status unavailable or does not match this account,
                      region, role or environment.
                    </p>
                  )}
                  {tracked?.status === "REQUESTED" && (
                    <p className="muted">
                      Await independent review. Save and exit to return later.
                    </p>
                  )}
                  {(tracked?.status === "APPROVED" ||
                    (tracked?.dedicatedEnvironment &&
                      tracked.status === "COMPLETED")) && (
                    <GovernedBootstrap
                      key={tracked.requestId}
                      dedicatedEnvironment={tracked.dedicatedEnvironment}
                      requestId={tracked.requestId}
                      mode="engineer"
                      accountId={tracked.accountId}
                      region={tracked.region}
                      kmsKeys={readyKmsKeys}
                      onProgress={setProgress}
                      onVerified={() => {
                        void requestQuery.refetch();
                        if (guided) refreshDiscovery();
                      }}
                      fallback={
                        <>
                          <div className="notice">
                            <div>
                              <strong>
                                Next: prepare the approved bootstrap plan
                              </strong>
                              <p>
                                Automated planning and execution are not
                                available in this workflow yet. Planning
                                approval does not create AWS resources.
                              </p>
                            </div>
                          </div>
                          <details className="onboarding-finding-group wizard-admin-setup">
                            <summary>
                              <span>Administrator setup instructions</span>
                              <ChevronDown size={18} aria-hidden="true" />
                            </summary>
                            <div className="wizard-admin-setup-body">
                              <p>
                                Customer-managed alternative: prepare a reviewed
                                Terraform plan using the approved names.
                                Preserve existing state and obtain separate
                                execution authorization. After execution,
                                refresh AWS inventory.
                              </p>
                              <div className="wizard-downloads">
                                <a
                                  className="button button-secondary"
                                  href="/downloads/navigan-aws-customer-bootstrap-v1.1.9.zip"
                                  download
                                >
                                  <Download size={16} aria-hidden="true" />
                                  Download bootstrap v1.1.9
                                </a>
                                <Button
                                  type="button"
                                  variant="secondary"
                                  onClick={() =>
                                    downloadRequestedVariables(true)
                                  }
                                >
                                  <Download size={16} aria-hidden="true" />
                                  Download approved names
                                </Button>
                              </div>
                            </div>
                          </details>
                        </>
                      }
                    />
                  )}
                  {requestQuery.error && (
                    <ErrorNotice error={requestQuery.error} />
                  )}
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={requestQuery.isFetching}
                    onClick={() => {
                      void requestQuery.refetch();
                      void queryCache.invalidateQueries({
                        queryKey: ["governed-bootstrap", trackedId],
                      });
                    }}
                  >
                    Refresh request status
                  </Button>
                  {executionStatus !== "PLAN_ACCESS_CLOSING" &&
                    (!requestOpen ||
                      (tracked?.dedicatedEnvironment &&
                        ![
                          "APPLY_STARTING",
                          "APPLY_RUNNING",
                          "VERIFY_REQUIRED",
                          "VERIFY_RETRY",
                          "RECONCILIATION_REQUIRED",
                        ].includes(executionStatus))) &&
                    !requestQuery.isFetching && (
                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => {
                          setTrackedRequest(undefined);
                          savedRequest.current = undefined;
                          onTrackRequest?.(undefined);
                          setAutomaticSetupConfirmed(false);
                          if (guided) {
                            setResumeId("");
                            if (tracked?.dedicatedEnvironment && requestOpen)
                              refreshDiscovery();
                            return;
                          }
                          try {
                            sessionStorage.removeItem(storageKey);
                          } catch {
                            /* optional */
                          }
                        }}
                      >
                        {executionStatus === "PLAN_ACCESS_ENDED"
                          ? "Check AWS for a new plan"
                          : tracked?.dedicatedEnvironment && requestOpen
                            ? "Stop tracking and check AWS again"
                            : "Clear tracked request"}
                      </Button>
                    )}
                </>
              ) : (
                <details open={(guided && !!resumeId) || undefined}>
                  <summary>
                    {guided
                      ? "Already have a setup request ID?"
                      : "Resume an existing bootstrap request"}
                  </summary>
                  {guided && (
                    <p>
                      Only use this if you previously asked Navigan to set up
                      AWS resources. Enter your BRQ ID to check progress or
                      continue that request.
                    </p>
                  )}
                  <label className="field">
                    {guided ? "Setup request ID" : "Request ID"}
                    <input
                      value={resumeId}
                      onChange={(event) => setResumeId(event.target.value)}
                      placeholder="BRQ-…"
                    />
                  </label>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={
                      (guided && remediationMutation.isPending) ||
                      !/^BRQ-[a-f0-9]{32}$/i.test(resumeId.trim())
                    }
                    onClick={() =>
                      rememberRequest(requestScope, resumeId.trim())
                    }
                  >
                    {guided ? "Check status" : "Check request"}
                  </Button>
                </details>
              )}
            </section>
            {result.onboardingReadiness &&
            result.onboardingReadiness.customerId === customerId &&
            result.onboardingReadiness.accountId === input.accountId &&
            result.onboardingReadiness.roleArn === input.roleArn &&
            result.onboardingReadiness.fetchedAt === result.fetchedAt ? (
              <AccountReadinessReport
                report={result.onboardingReadiness}
                selectedVpc={selection.vpcId}
                guided={guided}
              />
            ) : (
              <p className="notice">
                {guided
                  ? "Account checks are unavailable. Ask the cloud administrator to verify access."
                  : "Consolidated readiness evidence is unavailable. Review current dependencies with the account administrator."}
              </p>
            )}
            {!guided && missingResources.length > 0 && (
              <section
                className="wizard-required-actions"
                aria-label="Required actions"
              >
                <h3>Required actions</h3>
                <ul>
                  {missingResources.map((resource) => (
                    <li key={resource}>
                      <AlertTriangle size={16} />
                      <span>
                        {managedResourceDefinitions.find(
                          (item) => item.type === resource,
                        )?.label ??
                          (resource === "KUBERNETES_VERSIONS"
                            ? "Kubernetes version discovery"
                            : resource)}
                      </span>
                      <small>Needs verification</small>
                    </li>
                  ))}
                </ul>
                <p className="muted">
                  Resolve missing prerequisites before selecting a complete
                  baseline. You may save a draft.
                </p>
              </section>
            )}
            {!guided && setupOpen && !trackedId && requiresSetup && (
              <div className="account-setup-panel" id="resource-remediation">
                <div className="account-setup-heading">
                  <div>
                    <h3>Resolve missing prerequisites</h3>
                    <p>
                      {resourceStrategy === "DEDICATED"
                        ? "Generate the approved customer-specific prerequisites, then rediscover their exact names before saving the baseline."
                        : "Create only the prerequisites missing from the eligible inventory, then refresh AWS inventory."}
                    </p>
                  </div>
                  <span className="security-chip">
                    <ShieldCheck size={15} />
                    Confirmation required
                  </span>
                </div>
                <div className="account-setup-options">
                  <label
                    className={
                      setupChoice === "MANUAL"
                        ? "account-setup-option selected"
                        : "account-setup-option"
                    }
                  >
                    <input
                      type="radio"
                      name="account-setup-choice"
                      checked={setupChoice === "MANUAL"}
                      onChange={() => {
                        setSetupChoice("MANUAL");
                        setAutomaticSetupConfirmed(false);
                      }}
                    />
                    <span>
                      <strong>Customer-managed setup</strong>

                      <p>
                        A customer administrator reviews and applies the Navigan
                        Terraform bootstrap in their AWS account.
                      </p>
                    </span>
                  </label>
                  <label
                    className={
                      setupChoice === "PLATFORM"
                        ? "account-setup-option selected"
                        : "account-setup-option"
                    }
                  >
                    <input
                      type="radio"
                      name="account-setup-choice"
                      checked={setupChoice === "PLATFORM"}
                      onChange={() => setSetupChoice("PLATFORM")}
                    />
                    <span>
                      <strong>Platform-assisted setup</strong>

                      <p>
                        Requires customer bootstrap authorization, an immutable
                        Terraform plan and independent Platform Architect
                        approval.
                      </p>
                    </span>
                  </label>
                </div>
                {setupChoice === "MANUAL" ? (
                  <div className="account-setup-next-step">
                    <strong>
                      AWS administrator procedure · Bootstrap v1.1.9
                    </strong>
                    <p>
                      Intended tenant: customer <code>{customerId}</code>
                      {input.accountId ? (
                        <>
                          {" "}
                          · AWS account <code>{input.accountId}</code>
                        </>
                      ) : null}
                      . The administrator must stop if AWS STS reports a
                      different account.
                    </p>
                    <details className="onboarding-finding-group">
                      <summary>Administrator instructions</summary>
                      <ol className="account-setup-checklist">
                        <li>
                          <span>1</span>
                          <div>
                            <strong>Download and verify the tenant</strong>
                            <p>
                              Use bootstrap v1.1.9. Authenticate with the
                              customer administrator profile and run{" "}
                              <code>aws sts get-caller-identity</code> before
                              Terraform.
                            </p>
                          </div>
                        </li>
                        <li>
                          <span>2</span>
                          <div>
                            <strong>Verify the provisioning External ID</strong>
                            <p>
                              Keep the existing provisioning ID for upgrades.
                              For new accounts, do not reuse the discovery
                              External ID or a value belonging to another
                              customer. Keep it out of chat, logs and tickets.
                            </p>
                          </div>
                        </li>
                        <li>
                          <span>3</span>
                          <div>
                            <strong>Validate and review a saved plan</strong>
                            <p>
                              Verify the exact Terraform execution, Environment
                              validation, automatic installation and manual
                              restart roles. Preserve existing controls and
                              check the External ID and session restrictions.
                              Run Terraform init, format check, validation and
                              plan; reject unexpected deletion or replacement.
                            </p>
                          </div>
                        </li>
                        <li>
                          <span>4</span>
                          <div>
                            <strong>
                              Apply and complete the secure handoff
                            </strong>
                            <p>
                              The AWS administrator applies the exact saved
                              plan. The Navigan operator then registers the raw
                              External ID under{" "}
                              <code>
                                navigan/provisioning/{customerId}/
                                {input.accountId}/external-id
                              </code>{" "}
                              through an approved secret exchange—not email,
                              chat or tickets.
                            </p>
                          </div>
                        </li>
                        <li>
                          <span>5</span>
                          <div>
                            <strong>Refresh and save the revision</strong>
                            <p>
                              Refresh AWS inventory, select the approved
                              eligible resources and continue to review.
                            </p>
                          </div>
                        </li>
                      </ol>
                    </details>
                    <a
                      className="button button-secondary account-setup-download"
                      href="/downloads/navigan-aws-customer-bootstrap-v1.1.9.zip"
                      download
                    >
                      <Download size={16} aria-hidden="true" />
                      Download bootstrap v1.1.9
                    </a>
                    <a
                      className="button button-secondary account-setup-download"
                      href="/downloads/navigan-aws-fargate-installer-v1.0.0.zip"
                      download
                    >
                      <Download size={16} aria-hidden="true" />
                      Download AWS Fargate installer
                    </a>
                    <small>
                      Install once per customer account and Region; reuse
                      approved VPC networking.
                    </small>
                    {missingResources.length > 0 && (
                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => downloadRequestedVariables()}
                      >
                        <Download size={16} aria-hidden="true" />
                        Download requested names
                      </Button>
                    )}
                    <small>
                      Includes Terraform and a Windows CMD administrator
                      runbook. The optional request file contains no password,
                      External ID or credentials. Downloading does not change
                      AWS.
                    </small>
                  </div>
                ) : trackedId ? (
                  <p className="notice">
                    An existing request is being tracked above. Review its
                    status before requesting additional changes.
                  </p>
                ) : (
                  <div className="account-setup-confirmation">
                    <label>
                      <input
                        type="checkbox"
                        checked={automaticSetupConfirmed}
                        onChange={(event) =>
                          setAutomaticSetupConfirmed(event.target.checked)
                        }
                      />
                      <span>
                        I confirm that I am requesting a reviewed Terraform
                        plan—not immediate AWS changes—for this customer account
                        and region.
                      </span>
                    </label>
                    <p>
                      {automaticSetupConfirmed
                        ? "Approval permits planning only. Execution requires a certified plan and separate authorization."
                        : "Confirm to request independent review; AWS will not be changed."}
                    </p>
                    {remediationMutation.error && !trackedId && (
                      <ErrorNotice error={remediationMutation.error} />
                    )}
                  </div>
                )}
              </div>
            )}
            {currentTrust &&
              (guided ? (
                <details className="onboarding-finding-group env-v2-access">
                  <summary>
                    <span>
                      Later · Cluster installation and restart permissions
                    </span>
                    <ChevronDown size={16} />
                  </summary>
                  <p>
                    These checks are for managing a cluster later. You can
                    finish discovery without confirming them.
                  </p>
                  <dl>
                    {[
                      ["Automatic installation", currentTrust.automatic],
                      ["Restart and status checks", currentTrust.manual],
                    ].map(([label, status]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>
                          {status === "LISTED"
                            ? "Role listed · access still needs testing"
                            : status === "NOT_LISTED"
                              ? "Role missing from the trust policy"
                              : "Access not checked"}
                        </dd>
                      </div>
                    ))}
                  </dl>
                  <p>
                    Before using either feature, ask the AWS administrator to
                    test the role’s permissions. A trust policy alone cannot
                    confirm access.
                  </p>
                </details>
              ) : (
                <details className="onboarding-finding-group">
                  <summary>Platform installation access</summary>
                  <p>
                    Automatic installation: {currentTrust.automatic} · Restart
                    and status: {currentTrust.manual}. Listed trust is not
                    effective access proof.
                  </p>
                </details>
              ))}
          </>
        ) : (
          <p>
            {mutation.isPending
              ? "Checking the selected AWS account…"
              : "Refresh the account inventory before continuing."}
          </p>
        )}
      </section>
      <section
        className="panel environment-studio-infrastructure wizard-infrastructure-stage"
        hidden={stage !== 2}
      >
        <div className="environment-section-heading">
          <h2>{guided ? "Select resources" : "Select infrastructure"}</h2>
        </div>
        {invalidSelections.length > 0 && (
          <div className="notice notice-error" role="alert">
            <div>
              <strong>Saved selections need attention</strong>
              <p>
                These selections are no longer eligible. Choose replacements
                explicitly.
              </p>
              <ul>
                {invalidSelections.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          </div>
        )}
        {missingResources.length > 0 && (
          <p className="notice">
            Infrastructure selections can be saved as a draft. Return to Account
            readiness to resolve missing prerequisites before review.
          </p>
        )}
        <div className="environment-studio-section-body">
          {currentEvidence && result && region && selection && readiness ? (
            <div className="discovery-results">
              {resourceStrategy === "EXISTING" && (
                <section className="discovery-selection onboarding-reuse">
                  <h3>Choose infrastructure baseline</h3>
                  <div className="onboarding-reuse-options">
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={() => setReuseOpen((open) => !open)}
                      aria-expanded={reuseOpen}
                    >
                      {reuseOpen
                        ? "Close approved baseline selection"
                        : "Reuse approved baseline"}
                    </Button>
                  </div>
                  {reuseOpen && (
                    <div>
                      <p className="muted">
                        Only the exact active approved revision in this account
                        and region can be reused. A fresh inventory check is
                        required.
                      </p>
                      {approved.error && <ErrorNotice error={approved.error} />}
                      <label className="field">
                        Approved environment
                        <select
                          value={reuseId}
                          onChange={(event) => {
                            setReuseId(event.target.value);
                            setReuseError("");
                          }}
                        >
                          <option value="">Select existing environment</option>
                          {approved.data?.items
                            .filter(
                              (item) =>
                                item.customerId === customerId &&
                                item.status === "ACTIVE" &&
                                item.approvedStatus === "ACTIVE" &&
                                Boolean(item.approvedVersion),
                            )
                            .map((item) => (
                              <option
                                key={item.environmentId}
                                value={item.environmentId}
                              >
                                {item.environmentName} · v{item.approvedVersion}
                              </option>
                            ))}
                        </select>
                      </label>
                      <Button
                        type="button"
                        disabled={!reuseId || reuseMutation.isPending}
                        onClick={() =>
                          reuseMutation.mutate({
                            id: reuseId,
                            revision: revisionRef.current,
                            selectionRevision: selectionRevision.current,
                          })
                        }
                      >
                        Check and select approved resources
                      </Button>
                      {reuseMutation.error && (
                        <ErrorNotice error={reuseMutation.error} />
                      )}
                      {reuseError && <p role="alert">{reuseError}</p>}
                    </div>
                  )}
                </section>
              )}
              <section
                className="discovery-selection"
                aria-labelledby="aws-baseline-selection"
              >
                <div className="environment-section-heading">
                  <div>
                    <p className="eyebrow">EKS PROVISIONING BASELINE</p>
                    <h3 id="aws-baseline-selection">
                      Select the exact resources EKS may use
                    </h3>
                    <p className="muted">
                      Only this approved baseline is saved in the environment
                      profile. Cluster version, capacity and add-ons remain part
                      of the later cluster request.
                    </p>
                  </div>
                  <span
                    className={
                      readiness.ready
                        ? "security-chip"
                        : "security-chip needs-review"
                    }
                  >
                    {readiness.ready ? (
                      <CheckCircle2 size={15} />
                    ) : (
                      <AlertTriangle size={15} />
                    )}
                    {readiness.ready ? "Selection complete" : "Review required"}
                  </span>
                </div>
                <div className="baseline-group">
                  <div className="baseline-group-heading">
                    <Network size={19} />
                    <div>
                      <h4>1. Network</h4>
                      <p>
                        Select one VPC and private subnets in at least two
                        availability zones.
                      </p>
                    </div>
                  </div>
                  <label className="field baseline-primary-field">
                    VPC *
                    <select
                      value={selection.vpcId}
                      onChange={(event) => {
                        const vpcId = event.target.value;
                        select({
                          vpcId,
                          subnetIds: [],
                          clusterSecurityGroupIds: [],
                          nodeSecurityGroupIds: [],
                          egressMode: "",
                        });
                      }}
                    >
                      <option value="">Select approved VPC</option>
                      {region.vpcs.map((item) => (
                        <option key={item.vpcId} value={item.vpcId}>
                          {item.name || item.vpcId} · {item.vpcId} ·{" "}
                          {item.cidrBlock}
                        </option>
                      ))}
                    </select>
                    {!region.vpcs.length && (
                      <div className="resource-remediation">
                        <strong>No VPC is available</strong>
                        <span>
                          Create a VPC in the selected region, including DNS
                          support and DNS hostnames, then run Fetch details
                          again.
                        </span>
                      </div>
                    )}
                  </label>
                  {guided &&
                    selection.vpcId &&
                    networkGaps(result, selection.vpcId).length > 0 && (
                      <p role="alert">
                        Choose another VPC or ask the customer cloud
                        administrator to verify{" "}
                        {networkGaps(result, selection.vpcId).join(", ")}.
                      </p>
                    )}
                  {recommendedPrivateSubnets(result, selection.vpcId).length >=
                    2 && (
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={() =>
                        select({
                          subnetIds: recommendedPrivateSubnets(
                            result,
                            selection.vpcId,
                          ).map((subnet) => subnet.subnetId),
                          egressMode: "NAT",
                        })
                      }
                    >
                      Select suggested NAT-routed subnets
                    </Button>
                  )}
                  <ChoiceList
                    legend="Approved private subnets *"
                    help="Select at least two subnets in different availability zones. Public subnets are excluded."
                    items={privateSubnetsForVpc(result, selection.vpcId).map(
                      (item) => ({
                        id: item.subnetId,
                        name: item.name || item.subnetId,
                        metadata: `${item.subnetId} · ${item.availabilityZone} · ${item.cidrBlock || "CIDR unavailable"} · ${item.availableIpAddressCount} IPs · ${item.egressRouteActive === true ? "Active default route observed" : "Route not verified"}`,
                      }),
                    )}
                    selected={selection.subnetIds}
                    onChange={(subnetIds) => select({ subnetIds })}
                  />
                  {privateSubnetsForVpc(result, selection.vpcId).length < 2 && (
                    <div className="resource-remediation">
                      <strong>At least two private subnets are required</strong>
                      <span>
                        Create private subnets in two different availability
                        zones in the selected VPC. Ensure their route tables do
                        not route directly to an internet gateway, then run
                        Fetch details again.
                      </span>
                    </div>
                  )}
                </div>
                <div className="baseline-group">
                  <div className="baseline-group-heading">
                    <KeyRound size={19} />
                    <div>
                      <h4>2. IAM and encryption</h4>
                      <p>
                        Pin the roles and KMS key that the future cluster
                        request may reference.
                      </p>
                    </div>
                  </div>
                  <div className="baseline-field-grid">
                    <label className="field">
                      EKS cluster role *
                      <select
                        disabled={guided && resourceStrategy === "DEDICATED"}
                        value={selection.clusterRoleArn}
                        onChange={(event) =>
                          select({ clusterRoleArn: event.target.value })
                        }
                      >
                        <option value="">
                          {readyClusterRoles.length
                            ? "Select a verified cluster role"
                            : "No eligible cluster role discovered"}
                        </option>
                        {readyClusterRoles.map((item) => (
                          <option key={item.roleArn} value={item.roleArn}>
                            ● Ready · {item.roleName}
                          </option>
                        ))}
                      </select>
                      {!readyClusterRoles.length && (
                        <p className="muted">
                          Resolve this prerequisite in Account readiness.
                        </p>
                      )}
                    </label>
                    <label className="field">
                      EKS node role *
                      <select
                        disabled={guided && resourceStrategy === "DEDICATED"}
                        value={selection.nodeRoleArn}
                        onChange={(event) =>
                          select({ nodeRoleArn: event.target.value })
                        }
                      >
                        <option value="">
                          {readyNodeRoles.length
                            ? "Select a verified node role"
                            : "No eligible node role discovered"}
                        </option>
                        {readyNodeRoles.map((item) => (
                          <option key={item.roleArn} value={item.roleArn}>
                            ● Ready · {item.roleName}
                          </option>
                        ))}
                      </select>
                      {!readyNodeRoles.length && (
                        <p className="muted">
                          Resolve this prerequisite in Account readiness.
                        </p>
                      )}
                    </label>
                    <label className="field">
                      Node-volume KMS key *
                      <select
                        disabled={guided && resourceStrategy === "DEDICATED"}
                        value={selection.kmsKeyArn}
                        onChange={(event) =>
                          select({ kmsKeyArn: event.target.value })
                        }
                      >
                        <option value="">
                          {readyKmsKeys.length
                            ? "Select a verified customer-managed key"
                            : "No eligible encryption key discovered"}
                        </option>
                        {readyKmsKeys.map((item) => (
                          <option key={item.keyArn} value={item.keyArn}>
                            ● Ready · {item.aliasName || item.keyArn}
                          </option>
                        ))}
                      </select>
                      {!readyKmsKeys.length && (
                        <p className="muted">
                          Resolve this prerequisite in Account readiness.
                        </p>
                      )}
                    </label>
                  </div>
                </div>
                <div className="baseline-group">
                  <div className="baseline-group-heading">
                    <ShieldCheck size={19} />
                    <div>
                      <h4>3. Security groups</h4>
                      <p>
                        Keep control-plane and worker-node access independently
                        selectable.
                      </p>
                    </div>
                  </div>
                  <div className="baseline-field-grid baseline-field-grid-two">
                    <CompactMultiSelect
                      legend="Cluster security groups *"
                      help="Applied to EKS control-plane network interfaces."
                      items={region.securityGroups
                        .filter((item) => item.vpcId === selection.vpcId)
                        .map((item) => ({
                          id: item.securityGroupId,
                          name: item.name || item.securityGroupId,
                          metadata: `${item.securityGroupId} · ${item.description}`,
                        }))}
                      selected={selection.clusterSecurityGroupIds}
                      onChange={(clusterSecurityGroupIds) =>
                        select({ clusterSecurityGroupIds })
                      }
                    />
                    <CompactMultiSelect
                      legend="Node security groups *"
                      help="Applied to managed node groups created later."
                      items={region.securityGroups
                        .filter((item) => item.vpcId === selection.vpcId)
                        .map((item) => ({
                          id: item.securityGroupId,
                          name: item.name || item.securityGroupId,
                          metadata: `${item.securityGroupId} · ${item.description}`,
                        }))}
                      selected={selection.nodeSecurityGroupIds}
                      onChange={(nodeSecurityGroupIds) =>
                        select({ nodeSecurityGroupIds })
                      }
                    />
                  </div>
                  {!region.securityGroups.some(
                    (item) => item.vpcId === selection.vpcId,
                  ) && (
                    <div className="resource-remediation">
                      <strong>
                        No security groups are available in this VPC
                      </strong>
                      <span>
                        Create dedicated EKS control-plane and worker-node
                        security groups, then refresh AWS inventory.
                      </span>
                    </div>
                  )}
                </div>
                <div className="baseline-group">
                  <div className="baseline-group-heading">
                    <CloudCog size={19} />
                    <div>
                      <h4>4. Private connectivity</h4>
                      <p>
                        Select an egress path already discovered for the
                        selected VPC.
                      </p>
                    </div>
                  </div>
                  <label className="field baseline-primary-field">
                    Approved egress *
                    <select
                      value={selection.egressMode}
                      onChange={(event) =>
                        select({
                          egressMode: event.target
                            .value as AwsBaselineSelection["egressMode"],
                        })
                      }
                    >
                      <option value="">No eligible path discovered</option>
                      {availableEgress.nat && (
                        <option value="NAT">NAT gateway</option>
                      )}
                      {availableEgress.endpoints && (
                        <option value="PRIVATE_ENDPOINTS">VPC endpoints</option>
                      )}
                    </select>
                    {!availableEgress.nat && !availableEgress.endpoints && (
                      <div className="resource-remediation">
                        <strong>No private egress path is ready</strong>
                        <span>
                          Add a working NAT gateway or the required private VPC
                          endpoints for EKS, ECR, S3, STS and supporting
                          services, then refresh AWS inventory.
                        </span>
                      </div>
                    )}
                  </label>
                </div>
                <aside
                  className="baseline-review"
                  aria-label="Infrastructure validation"
                >
                  <div className="environment-validation-score">
                    <EnvironmentRing
                      values={[
                        readiness.checks.filter((item) => item.passed).length,
                      ]}
                      total={readiness.checks.length}
                      center={`${readiness.checks.filter((item) => item.passed).length} / ${readiness.checks.length}`}
                      caption="Checks passed"
                      label="Infrastructure validation checks"
                    />
                  </div>
                  <div>
                    <h4>Provisioning readiness</h4>
                    <p className="muted">
                      Complete the required selections before applying this
                      baseline to the draft. Live capacity and authorization
                      remain separate checks.
                    </p>
                  </div>
                  <div className="baseline-checks">
                    {readiness.checks.map((item) => (
                      <div
                        key={item.id}
                        className={
                          item.passed
                            ? "baseline-check passed"
                            : "baseline-check failed"
                        }
                      >
                        {item.passed ? (
                          <CheckCircle2 size={17} />
                        ) : (
                          <AlertTriangle size={17} />
                        )}
                        <span>
                          <strong>{item.label}</strong>
                          <small>{item.details}</small>
                        </span>
                      </div>
                    ))}
                  </div>
                  <p className="baseline-next-instruction">
                    {requiresSetup
                      ? "Account prerequisites are incomplete. Return to Account readiness before review."
                      : readiness.ready
                        ? "Continue to review. Your selected baseline will be attached to the draft."
                        : "Complete the highlighted selections or resolve missing prerequisites before continuing."}
                  </p>
                </aside>
              </section>
              <details className="discovery-inventory-details">
                <summary>
                  <ChevronDown size={17} /> Review complete discovery inventory
                </summary>
                <div
                  className="discovery-resource-table"
                  role="region"
                  aria-label="Discovered AWS resource inventory"
                >
                  <div className="discovery-resource-row discovery-resource-head">
                    <span>Resource type</span>
                    <span>Discovered</span>
                    <span>Profile relevance</span>
                  </div>
                  {[
                    ["VPCs", region.vpcs.length, "Select exactly one"],
                    [
                      "Private subnets",
                      region.subnets.filter((item) => item.type === "PRIVATE")
                        .length,
                      "Select two or more availability zones",
                    ],
                    [
                      "IAM roles",
                      result.iamRoles.length,
                      "Select cluster and node roles",
                    ],
                    [
                      "Security groups",
                      region.securityGroups.length,
                      "Select cluster and node groups",
                    ],
                    [
                      "KMS keys",
                      region.kmsKeys.length,
                      "Select one node-volume key",
                    ],
                    [
                      "VPC endpoints",
                      region.vpcEndpoints.length,
                      "Optional private egress path",
                    ],
                    [
                      "NAT gateways",
                      region.natGateways.filter(
                        (item) => item.state === "available",
                      ).length,
                      "Optional managed egress path",
                    ],
                    [
                      "ECR repositories",
                      region.ecrRepositories.length,
                      "Inventory only; not stored in baseline",
                    ],
                    [
                      "Service quotas",
                      region.serviceQuotas.length,
                      "Revalidated before provisioning",
                    ],
                  ].map(([label, discovered, relevance]) => (
                    <div className="discovery-resource-row" key={String(label)}>
                      <strong>{label}</strong>
                      <span>{discovered}</span>
                      <span>{relevance}</span>
                    </div>
                  ))}
                </div>
              </details>
            </div>
          ) : (
            <p>
              Connect the account and refresh the inventory to select resources.
            </p>
          )}
        </div>
      </section>
    </div>
  );
}

// Every discovery state names the last completed step, the current state and the next owner.
function discoveryGuide(s: {
  checking: boolean;
  current: boolean;
  pending: boolean;
  request?: string;
  execution: string;
  busy: boolean;
  missing: number;
  plan: boolean;
  preview: boolean;
  verified: boolean;
  autoVerify: boolean;
  sharedOnly: boolean;
  conflict: boolean;
  saved: boolean;
  submitting: boolean;
}): [string, string, string] {
  if (s.checking)
    return [
      "Details entered",
      "Checking AWS",
      "Wait for the latest inventory.",
    ];
  if (!s.current)
    return [
      "Details entered",
      "Inventory unavailable",
      "Check the connection and refresh AWS inventory.",
    ];
  if (s.submitting)
    return ["AWS checked", "Sending request", "Wait for your request ID."];
  if (s.pending) {
    if (s.busy || !s.request)
      return [
        "AWS checked",
        s.busy ? "Checking request" : "Request unavailable",
        s.busy
          ? "Wait for the request status."
          : "Check the request ID and retry the status check.",
      ];
    if (s.request === "REQUESTED")
      return [
        "Request sent",
        "Awaiting review",
        "A Platform Architect reviews planning. Save and exit or refresh the request.",
      ];
    if (s.request === "FAILED" || s.request === "REJECTED")
      return [
        "Request reviewed",
        "Setup stopped",
        "Review the outcome, clear tracking and check AWS again.",
      ];
    const steps: Record<string, [string, string, string]> = {
      NOT_STARTED: [
        "Planning approved",
        "Check missing resources",
        "Prepare planning access for the AWS administrator.",
      ],
      AWAITING_PLAN_AUTHORIZATION: [
        "Scope checked",
        "Planning access needed",
        "Ask the AWS administrator to authorize read-only planning.",
      ],
      PLAN_ACCESS_CLOSING: [
        "Draft available",
        "Planning window closing",
        "Keep the draft and check AWS again when the current authorization ends.",
      ],
      PLAN_ACCESS_ENDED: [
        "Draft available",
        "Planning access expired",
        "Check AWS again before requesting a fresh plan.",
      ],
      READY_TO_PLAN: [
        "Planning access confirmed",
        "Ready to plan",
        "Generate the Terraform plan. This creates no resources.",
      ],
      PLAN_STARTING: [
        "Plan requested",
        "Starting Terraform",
        "Wait for the worker. Do not start another plan.",
      ],
      PLAN_RUNNING: [
        "Planning started",
        "Building the plan",
        "Wait for certification or refresh execution status.",
      ],
      PLAN_READY: [
        "Plan certified",
        "Awaiting execution review",
        "A Platform Architect must review the certified changes.",
      ],
      AWAITING_APPLY_AUTHORIZATION: [
        "Execution approved",
        "Apply access needed",
        "Ask the AWS administrator to authorize this specific plan.",
      ],
      READY_TO_APPLY: [
        "Apply access confirmed",
        "Ready to apply",
        "Review the account and changes, then confirm Apply.",
      ],
      APPLY_STARTING: [
        "Apply requested",
        "Starting Terraform",
        "Wait for the worker. Do not submit again.",
      ],
      APPLY_RUNNING: [
        "Apply started",
        "Creating resources",
        s.autoVerify
          ? "Wait for Terraform to finish. Navigan will check AWS automatically."
          : "Refresh execution status when Terraform finishes.",
      ],
      VERIFY_REQUIRED: [
        "Apply finished",
        s.autoVerify ? "Checking AWS" : "Verification required",
        s.autoVerify
          ? "Wait for rediscovery before selecting resources."
          : "Verify the applied resources in AWS before continuing.",
      ],
      VERIFY_RETRY: [
        "Apply finished",
        "Verification incomplete",
        "Retry AWS verification. Do not run Apply again.",
      ],
      COMPLETED: [
        "AWS verified",
        "Updating inventory",
        "Review the refreshed resource list.",
      ],
      RECONCILIATION_REQUIRED: [
        "Request recorded",
        "Outcome uncertain",
        "Ask the platform team to reconcile the run. Do not retry Apply.",
      ],
      FAILED: [
        "Request recorded",
        "Planning failed",
        "Review the failure with the platform team.",
      ],
      REJECTED: [
        "Plan reviewed",
        "Execution declined",
        "Review the reason and recheck the missing resources.",
      ],
      EXPIRED: [
        "Plan certified",
        "Plan expired",
        "Refresh AWS inventory and request a new plan.",
      ],
      AVAILABLE: [
        "Planning approved",
        "Shared plan expired",
        "The original engineer can request a fresh plan.",
      ],
      FRESH_PLAN_REQUESTED: [
        "New plan requested",
        "Awaiting review",
        "A Platform Architect reviews the renewal.",
      ],
      FRESH_PLAN_DECLINED: [
        "Renewal reviewed",
        "Renewal declined",
        "Ask the Platform Architect about the decision.",
      ],
      BLOCKED: [
        "Request found",
        "Setup blocked",
        "Review the required access or ownership checks.",
      ],
      UNAVAILABLE: [
        "AWS checked",
        "Status unavailable",
        "Retry the request status check.",
      ],
    };
    return (
      steps[s.execution] ?? [
        "AWS checked",
        "Checking setup",
        "Review the latest request status.",
      ]
    );
  }
  if (s.saved)
    return [
      "AWS checked",
      "Request ID available",
      "Check the request status before starting another request.",
    ];
  if (s.missing) {
    if (s.conflict)
      return [
        "AWS checked",
        "Request already open",
        "Check the existing request ID before continuing.",
      ];
    if (s.preview)
      return [
        "Plan prepared",
        "Review only",
        "Ask the administrator to complete the checklist, then check AWS again.",
      ];
    if (s.sharedOnly)
      return [
        s.verified ? "Dedicated resources verified" : "AWS checked",
        "Shared access needed",
        "Ask the administrator to complete shared setup, then check AWS again.",
      ];
    return [
      "AWS checked",
      s.missing === 1
        ? "1 item needs attention"
        : s.missing + " items to resolve",
      s.plan
        ? "Review the missing items, then request a plan or share the checklist."
        : "Share the checklist with the administrator. Check AWS again after setup.",
    ];
  }
  return [
    s.verified ? "Resources verified" : "AWS checked",
    "Ready to select",
    "Choose the network, roles and encryption key, then review.",
  ];
}
