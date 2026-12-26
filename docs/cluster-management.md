# Cluster Management: API-first Terraform provisioning

This module consumes an immutable, approved Environment Management baseline. It does not let callers
replace network, security, IAM, or encryption references in a cluster request. Every request pins both
`environmentId` and `environmentApprovedVersion`. Ordinary lifecycle operations read the pinned snapshot.
Recovery additionally requires an active customer and environment. A newer revision does not retarget an
existing cluster.

## Trust boundary and workflow

All interactive and integration clients use the same path:

`UI / ServiceNow / client -> Cognito/OIDC token -> API Gateway JWT -> Cluster Lambda -> CodeBuild Terraform runner -> customer role`

No browser invokes Terraform, CodeBuild, STS, or a customer cloud API. CloudFormation/SAM deploys only the
Navigan control plane. Terraform is the only customer-resource provisioner.

| State | Actor | API action | Result |
|---|---|---|---|
| DRAFT | Cloud Engineer | create/update | Pins the ACTIVE environment's approved version |
| DRAFT/REJECTED | Cloud Engineer | submit | SUBMITTED |
| SUBMITTED | Platform Architect | review | UNDER_REVIEW |
| UNDER_REVIEW | Platform Architect | approve/reject | APPROVED/REJECTED |
| APPROVED/FAILED | Platform Architect | plan | Asynchronous PLAN_RUNNING, then PLAN_READY/FAILED |
| PLAN_READY | Platform Architect | apply | Applies the exact encrypted plan hash, then ACTIVE/FAILED |

The author cannot review their own request. A failed execution must be planned again; a possibly stale plan
is never reused. S3 versioning, customer-managed KMS encryption, state locking, immutable request versions,
status history, and audit records are enabled.

## Recover a failed first EKS system node group

This feature requires a coordinated release of the API, callback, pinned certification runner and UI.
The recovery path is limited to the protected module 1.1.0, private EKS, the environment-default
blueprint, one managed On-Demand system group and no prior successful provisioning. A failed
install with application groups, storage enrollment, adoption or migration is outside this scope.

1. In Operations, a Platform Architect independent of the original request author and submitter selects
   a different instance type from the pinned catalog and records a reason. The existing POST plan
   action accepts `version`, `comments` and `recoveryInstanceType`. Access checks precede idempotent replay.
   The API records the proposal in workflow metadata. The original configuration remains in effect.
   If an ordinary retry fails or produces an uncertified plan, cluster details can return
   `workflow.hasFailedInitialApply` to restore the recovery choice. This read-only hint grants no
   permission. Both recovery actions look up the latest apply and its matching failure under the
   cluster lock. A later apply or lifecycle operation invalidates the earlier evidence.
2. The runner compares the failed apply input and pinned backend with the request. It requires a single
   tainted Terraform node group, the eight known base addresses, no drift or deferred actions, and a
   delete-then-create of that same group only. The control plane, launch template, node security group
   and five rules must each be unchanged. Retain private networking, node role, subnets, launch template
   version, system tags, labels, Kubernetes NoSchedule taint and scaling. Ordinary plans retain their
   destructive-change checks.
3. Require an active control plane, the original CREATE_FAILED group with a Free Tier launch failure
   and one empty associated Auto Scaling group. The proposed type must be a catalog-approved eligible
   x86 C or M On-Demand type with at least two vCPUs and 4096 MiB, offered in all approved node zones.
   Require at least one free address per approved subnet and enough across distinct subnets for
   the desired worker count. Compare all approved node group tags, including ownership and
   environment tags, with the live group at certification and again before applying the plan.
   Check regional Standard On-Demand vCPU quota. The estimate counts all
   running and pending non-Spot instances and unused active reservations conservatively. It can block
   a request when other quota classes are in use. Checks cannot reserve capacity or guarantee launch.
4. Review the exact replacement, eight unchanged resources, runner identity and saved hash. A separate
   POST apply action must include `version` and `recoveryPlanSha256`. The runner repeats checks immediately
   before using the saved artifact and compares the original state fingerprint, group ARN, Auto Scaling
   group ARN and intent with the certified proof. Missing or changed evidence blocks execution.
   The AWS observations and Terraform state lock do not form one atomic transaction.
5. After a successful apply, verify the eight IDs, recovered group and outputs in state. The authenticated
   callback must match the execution, approved hash and proof before updating the cluster instance type
   and proceeding to normal platform bootstrap. A failed attempt retains the original configuration.
   If a group disappeared, changed identity or gained instances, pause for reconciliation. Never force
   replacement, alter state by hand or replay an old plan.

For rollout, verify effective customer provisioning-role reads. The repository bootstrap policy lacks
`eks:ListNodegroups`, `autoscaling:DescribeAutoScalingGroups`, `ec2:DescribeCapacityReservations` and
`servicequotas:GetServiceQuota`. Review any necessary read grants separately. Existing EKS and EC2
describe calls, KMS-backed access to the recorded execution and authoritative state are also required.
The earlier launch eligibility check needs `freetier:GetAccountPlanState` when a new group includes
a non-eligible type. Recovery only accepts an eligible replacement.

## Understanding cluster and node group failures

In **Operations**, read the explanation and next step above the technical log.
The message uses the current execution ID and completed events. If events are
unavailable, check the request with the platform team before trying again.
Warnings are separate from failures. These explanations never certify a plan,
grant access or trigger a retry. If recovery cannot confirm the changes are
limited to the failed group, keep the existing resources and investigate.

### AWS account plan lookup

When the EC2 catalog flags a requested type as ineligible for the Free Tier,
the runner checks the account plan in us-east-1. If the role cannot make that
call, the check stops. An active Free Tier account still needs eligible types.

An authorized customer IAM administrator can review the optional
[account plan read policy](../infrastructure/bootstrap/eks-account-plan-read-policy.json).
The AWS response can include credit and expiration information. Grant this
single read only to the customer's NaviganProvisioningRole in the verified
account. Use a separate inline policy named NaviganAccountPlanRead. Compare
any existing policy first and stop on a mismatch. Keep the trust relationship
and existing policies unchanged. No bootstrap rerun is necessary.

Verify the exact document and simulate the action in us-east-1. A simulation
does not prove live access. An eligible replacement skips this lookup.
To roll back, remove only the newly added policy after verifying its name
and contents. This restores the previous behavior for restricted types.

## Customer prerequisite

The customer administrator installs `terraform/bootstrap/aws-provisioning-role` once. Supply the Navigan
`TerraformExecutionRoleArn` stack output, a unique external ID, only the approved EKS cluster/node role ARNs,
and only the approved encryption key ARNs. The module creates the fixed `NaviganProvisioningRole` with an
ExternalId trust condition and bounded EKS permissions.

Discovery registers the external ID enforced by the customer role in AWS Secrets Manager in the
Navigan platform account and region under `navigan/provisioning/<customer-id>/<target-account-id>/external-id`.
The target account owns the IAM role. The platform owns the secret even when provisioning across accounts.

When saving a cluster draft, the API derives the platform account, partition and region from the invoked
Lambda ARN. It checks the role against the approved target account and matches the full secret ARN,
including its generated suffix, against the approved environment's `extensions.provisioningContract.provisioningSecrets`.
Replacing a secret with a new ARN requires rediscovery and approval of the updated reference. Older
blueprints without that list must pin the exact role and secret together. A legacy single-component
secret name under `navigan/provisioning/` is accepted only for a same-account pinned pair.
The draft API stores the ARN and does not read the secret value.

## REST API

All writes require `Content-Type: application/json`, `Authorization: Bearer ...`, and a unique
`Idempotency-Key`. Updates/actions also require the latest integer `version` (or `If-Match`).

| Method | Route | Role |
|---|---|---|
| POST/GET | `/api/v1/clusters` | Cloud Engineer / authenticated scoped user |
| GET/PUT | `/api/v1/clusters/{clusterId}` | scoped user / Cloud Engineer |
| POST | `/api/v1/clusters/{clusterId}/submit` | Cloud Engineer |
| POST | `/api/v1/clusters/{clusterId}/review` | Platform Architect |
| POST | `/api/v1/clusters/{clusterId}/approve` | Platform Architect |
| POST | `/api/v1/clusters/{clusterId}/reject` | Platform Architect |
| POST | `/api/v1/clusters/{clusterId}/plan` | Platform Architect |
| POST | `/api/v1/clusters/{clusterId}/apply` | Platform Architect |

EKS `1.0.0` is the first packaged Terraform module. ECS, AKS, GKE, and OKE must be added as separately
versioned modules and runners without changing this lifecycle contract.
