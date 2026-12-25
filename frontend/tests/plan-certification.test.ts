import { expect, it } from "vitest";
import { planCertified } from "@/modules/cluster-management/plan-certification";

const hash = "a".repeat(64);
const checks = {
  completePlan: true,
  securityPolicy: true,
  systemGroup: true,
  platformServices: true,
  systemPurpose: true,
  systemOnly: true,
  onDemand: true,
  minimum: true,
  desired: true,
};
const proof = {
  status: "PASSED",
  policyVersion: "navigan.eks.v2",
  artifactVerified: true,
  terraformValidated: true,
  securityChecksPassed: true,
  scope: "managed",
  systemGroup: "system",
  clusterId: "cluster",
  buildId: "build",
  executionId: "run",
  planSha256: hash,
  runnerDigest: "sha256:" + hash,
  checks,
};
const accepts = (value: unknown) =>
  planCertified(value, hash, "cluster", "build");
it("binds certification to this plan and build", () => {
  expect(accepts(proof)).toBe(true);
  expect(accepts({ status: "PASSED", planSha256: hash })).toBe(false);
  for (const key of Object.keys(proof))
    expect(accepts({ ...proof, [key]: undefined })).toBe(false);
  for (const key of Object.keys(checks))
    expect(accepts({ ...proof, checks: { ...checks, [key]: false } })).toBe(
      false,
    );
  expect(accepts({ ...proof, planSha256: "b".repeat(64) })).toBe(false);
  expect(accepts({ ...proof, policyVersion: "old" })).toBe(false);
});
it("keeps storage-only evidence scoped to storage", () => {
  const storage = {
    ...proof,
    scope: "storage",
    systemGroup: null,
    checks: { completePlan: true, securityPolicy: true, storageOnly: true },
  };
  expect(accepts(storage)).toBe(false);
  expect(planCertified(storage, hash, "cluster", "build", true)).toBe(true);
});

it("requires a node-group request to match the approved application group", () => {
  const apps = {
    ...proof,
    applicationGroup: "apps",
    checks: { ...checks, applicationOnly: true },
  };
  expect(accepts(apps)).toBe(false);
  expect(planCertified(apps, hash, "cluster", "build", false, "apps")).toBe(
    true,
  );
  expect(planCertified(apps, hash, "cluster", "build", false, "other")).toBe(
    false,
  );
});

it("does not interchange recovery and ordinary certificates", () => {
  const recovery = {
    group: "system",
    fromType: "t3.medium",
    toType: "c7i-flex.large",
  };
  const special = {
    ...proof,
    recoveryType: recovery.toType,
    failedType: recovery.fromType,
    checks: { ...checks, failedSystemGroupOnly: true },
    facts: { recoveryIntent: hash, recoveryEvidence: hash },
  };
  const check = (cert: unknown) =>
    planCertified(cert, hash, "cluster", "build", false, undefined, recovery);
  expect(check(special)).toBe(true);
  expect(accepts(special)).toBe(false);
  expect(check(proof)).toBe(false);
  expect(check({ ...special, recoveryType: "m7i-flex.large" })).toBe(false);
  expect(check({ ...special, facts: {} })).toBe(false);
  expect(check({ ...special, checks })).toBe(false);
});
