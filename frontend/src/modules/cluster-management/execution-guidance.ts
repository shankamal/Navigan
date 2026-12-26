// Provider text is diagnostic evidence only. Never interpolate it into the
// summary, or use these hints to authorize recovery, retry or apply.
type Log = {
  executionId?: string;
  operation?: string | null;
  status: string;
  complete: boolean;
  errorCode?: string | null;
  events: { message: string }[];
};

type Notice = { title: string; action: string };

const causes: [RegExp, string, string][] = [
  [
    /cannot verify the aws account plan|(?:denied|not authorized).{0,150}freetier:GetAccountPlanState/i,
    "Navigan couldn’t check the AWS account plan.",
    "Ask your AWS administrator to check the provisioning role’s permission to read the account plan.",
  ],
  [
    /not eligible for (?:the )?(?:aws )?free tier|not (?:aws )?free tier eligible|aws free tier does not allow these (?:ec2 )?instance types/i,
    "The AWS Free Tier plan doesn’t support this instance type.",
    "Choose an eligible instance type from the approved environment and generate a new plan.",
  ],
  [
    /cannot confirm an active aws account plan/i,
    "Navigan couldn’t confirm an active AWS account plan.",
    "Ask your AWS administrator to check the account status before trying again.",
  ],
  [
    /cannot verify ec2 instance type eligibility|ec2 returned incomplete instance type eligibility/i,
    "Navigan couldn’t verify which instance types are available.",
    "Ask your AWS administrator to check access to the EC2 instance catalog in this region.",
  ],
  [
    /resolve drift or incomplete planning|unverified resource_drift|plan checks failed for .{0,180}resource_drift|all eight base resources must be unchanged|unexpected plan resource or identity/i,
    "Navigan couldn’t verify that recovery would change only the failed node group.",
    "Keep the existing resources in place. Ask the platform team to compare the saved plan with the current cluster before retrying.",
  ],
  [
    /AWSServiceRoleForAmazonEKSNodegroup.{0,100}(?:not found|does not exist|missing)|(?:cannot|unable to|could not|failed to) (?:create|assume|find|get) (?:the )?(?:eks )?(?:node ?group )?service.linked role|iam:CreateServiceLinkedRole.{0,80}denied/i,
    "AWS couldn’t use the required service role.",
    "Ask your AWS administrator to verify the EKS service-linked role and permission to create it.",
  ],
  [
    /InsufficientFreeAddresses|InsufficientFreeAddressesInSubnet|(?:not enough|insufficient) (?:free |available )?ip addresses|verify the approved subnets and enough free ip/i,
    "Navigan couldn’t confirm enough available subnet addresses.",
    "Check the free IP addresses in each selected subnet with your network administrator.",
  ],
  [
    /VcpuLimitExceeded|InstanceLimitExceeded|Insufficient verified regional On-Demand vCPU|exceed.{0,60}vCPU limit/i,
    "The requested nodes exceed the verified regional quota.",
    "Review the node count and instance size, or ask your AWS administrator to check the EC2 quota.",
  ],
  [
    /InsufficientInstanceCapacity|check instance type availability in every node zone|unsupportedavailabilityzone/i,
    "The requested instance type may be unavailable in a selected zone.",
    "Check availability in each selected zone and choose an approved alternative if needed.",
  ],
  [
    /NodeCreationFailure|instances failed to join the kubernetes cluster/i,
    "Worker nodes couldn’t join the cluster.",
    "Ask the platform team to check the node role, network access and DNS before retrying.",
  ],
  [
    /approved kms key is not enabled|InvalidKMSKey|KMSInvalidState/i,
    "AWS couldn’t use the encryption key.",
    "Ask your AWS administrator to check that the key is enabled and the required roles can use it.",
  ],
  [
    /AccessDenied(?:Exception)?\b|UnauthorizedOperation|not authorized to perform/i,
    "AWS denied a required operation.",
    "Ask your AWS administrator to review the denied action and the role used for this request.",
  ],
  [
    /approved terraform plan hash mismatch|saved plan is stale/i,
    "The saved plan can no longer be used.",
    "Ask the platform team to check what changed before generating a new plan.",
  ],
  [
    /EKS cluster already exists|ResourceInUseException.{0,160}already exists/i,
    "AWS already has a resource with this name.",
    "Check who owns the existing resource before retrying. Leave it in place.",
  ],
  [
    /Terraform configuration validation failed|TerraformValidationFailed/i,
    "The cluster configuration didn’t pass validation.",
    "Review the requested settings with your platform team and correct them before generating a new plan.",
  ],
  [
    /system node group recovery blocked.{0,100}plan is incomplete/i,
    "Navigan couldn’t check the entire recovery plan.",
    "Ask the platform team to review the incomplete plan. Leave the existing cluster in place.",
  ],
  [
    /the original Auto Scaling group must still be empty and unchanged/i,
    "Navigan couldn’t confirm that the failed node group is still empty.",
    "Ask the platform team to check for running workers before replacing this node group.",
  ],
  [
    /system node group recovery blocked/i,
    "The failed node group didn’t pass the recovery checks.",
    "Ask the platform team to verify the original failure and check whether any worker nodes have started.",
  ],
  [
    /AsgInstanceLaunchFailures|AsgInstanceLaunchFailure\b/i,
    "AWS couldn’t start the worker instances.",
    "Ask your AWS administrator to check the Auto Scaling activity for this node group.",
  ],
];

export function executionGuidance(
  log: Log | undefined,
  expectedId: string | null | undefined,
  operation: string,
  nodeGroup: boolean,
): Notice {
  const planning = operation === "plan";
  const fallback = {
    title: planning
      ? nodeGroup
        ? "Node group planning failed."
        : "Cluster planning failed."
      : nodeGroup
        ? "The node group request failed."
        : "The cluster request failed.",
    action: planning
      ? "No plan is ready to apply. Share the request details with your platform team to check the failed step."
      : "Some resources may already exist. Ask the platform team to check the current state before retrying.",
  };
  if (!log?.complete || !expectedId || log.executionId !== expectedId)
    return fallback;
  if (log.status === "TIMED_OUT" || log.status === "STOPPED")
    return {
      ...fallback,
      title:
        log.status === "TIMED_OUT"
          ? "The operation timed out."
          : "The operation was stopped.",
    };
  const lines = log.events
    .slice(-200)
    .map(({ message }) => message)
    .join("\n")
    .replace(/\s+/g, " ");
  const diagnostic = [log.errorCode, lines].join(" ");
  for (const [match, title, action] of causes) {
    if (match.test(diagnostic)) return { title, action };
  }
  return fallback;
}

export function planWarning(
  log: Log | undefined,
  expectedId: string | null | undefined,
  validationWarnings: unknown,
): string | null {
  const messages =
    expectedId &&
    log?.executionId === expectedId &&
    log.complete &&
    (log.operation === "plan" || log.operation === "storage-plan")
      ? log.events.map(({ message }) => message)
      : [];
  if (
    messages.some((message) =>
      /values? for undeclared variables?\b/i.test(message),
    )
  )
    return "Terraform ignored one or more settings. Ask the platform team to check the module inputs before applying.";
  if (
    Number(validationWarnings) > 0 ||
    messages.some((message) => /^\s*(?:│\s*)?Warning:\s*\S/im.test(message))
  )
    return "The plan has warnings. Review the planning events with your platform team before applying.";
  return null;
}
