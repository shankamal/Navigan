export const planChecks: Record<string, string> = {
  completePlan: "Complete Terraform plan",
  securityPolicy: "Security policy",
  systemGroup: "Expected managed system group",
  platformServices: "navigan.io/platform-services=true",
  systemPurpose: "navigan.io/node-purpose=system",
  systemOnly: "navigan.io/system-only=true (NoSchedule)",
  onDemand: "On-demand system capacity",
  minimum: "Minimum of two system nodes",
  desired: "Desired capacity of at least two system nodes",
  existingAdoptedPool: "Existing adopted pool outside managed scope",
  storageOnly: "Only approved storage add-ons",
  failedSystemGroupOnly:
    "Only the empty failed group is replaced. Eight resources are unchanged.",
  applicationOnly: "Only requested application capacity",
};

export function planCertified(
  value: unknown,
  digest: unknown,
  clusterId: string,
  buildId: unknown,
  storage = false,
  applicationGroup?: string,
  recovery?: Record<string, unknown>,
) {
  if (!value || typeof value !== "object") return false;
  const cert = value as Record<string, unknown>;
  const checks = cert.checks as Record<string, unknown> | undefined;
  if (
    cert.status !== "PASSED" ||
    cert.policyVersion !== "navigan.eks.v2" ||
    cert.artifactVerified !== true ||
    cert.terraformValidated !== true ||
    cert.securityChecksPassed !== true ||
    cert.clusterId !== clusterId ||
    typeof buildId !== "string" ||
    !buildId ||
    cert.buildId !== buildId ||
    typeof cert.executionId !== "string" ||
    !cert.executionId ||
    typeof digest !== "string" ||
    !/^[a-f0-9]{64}$/.test(digest) ||
    cert.planSha256 !== digest ||
    typeof cert.runnerDigest !== "string" ||
    !/^sha256:[a-f0-9]{64}$/.test(cert.runnerDigest) ||
    !checks ||
    storage !== (cert.scope === "storage")
  )
    return false;
  const required = ["completePlan", "securityPolicy"];
  if ((cert.applicationGroup ?? undefined) !== applicationGroup) return false;
  if (applicationGroup) required.push("applicationOnly");
  if (recovery) {
    const facts = cert.facts as Record<string, unknown> | undefined;
    if (
      storage ||
      applicationGroup ||
      cert.scope !== "managed" ||
      cert.systemGroup !== recovery.group ||
      !recovery.toType ||
      !recovery.fromType ||
      recovery.toType === recovery.fromType ||
      cert.recoveryType !== recovery.toType ||
      cert.failedType !== recovery.fromType ||
      !/^[a-f0-9]{64}$/.test(String(facts?.recoveryEvidence)) ||
      !/^[a-f0-9]{64}$/.test(String(facts?.recoveryIntent))
    )
      return false;
    required.push("failedSystemGroupOnly");
  } else if ("recoveryType" in cert) return false;
  if (storage) required.push("storageOnly");
  else if (cert.scope === "managed" && cert.systemGroup)
    required.push(
      "systemGroup",
      "platformServices",
      "systemPurpose",
      "systemOnly",
      "onDemand",
      "minimum",
      "desired",
    );
  else if (cert.scope === "adopted" && cert.systemGroup)
    required.push("existingAdoptedPool");
  else return false;
  return (
    Object.keys(checks).length === required.length &&
    required.every((key) => checks[key] === true)
  );
}

export function certificationRemedy(reason: unknown) {
  switch (reason) {
    case "RUNNER_UNVERIFIED":
      return "Ask the platform team to verify the runner image and build before regenerating.";
    case "ARTIFACT_MISMATCH":
      return "The saved plan differs from its recorded hash. Investigate the artifact before regenerating.";
    case "POLICY_FAILED":
      return "Review the failed checks and correct the configuration before regenerating.";
    case "VERIFICATION_UNAVAILABLE":
      return "Check access to build and artifact evidence before regenerating.";
    default:
      return "Current certification evidence is missing or stale. Generate and review a new plan.";
  }
}
