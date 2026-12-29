# Navigan AWS customer bootstrap

Run this module once in each customer AWS account before creating an EKS
environment profile.

The module creates:

- `NaviganDiscoveryRole` with read-only inventory and eligibility permissions;
- `NaviganProvisioningRole` with bounded EKS provisioning permissions;
- optionally, recommended least-privilege EKS cluster and node roles;
- optionally, a rotating symmetric KMS key for EKS node-volume encryption.

It does not create networking resources and it does not grant write access to
the discovery role.

Version 1.1.8 permits data key generation through regional Secrets Manager
for connector credentials in the customer account. It also lets the connector tag EKS access entries for the customer
installer role in the configured account and region. Existing installations
need an in-place policy update. See CUSTOMER-INSTRUCTIONS.md.

Version 1.1.5 requires two deployment-specific connector roles and restricts their installation sessions. Read CUSTOMER-INSTRUCTIONS.md before any upgrade.

Version 1.1.4 adds governed, request-specific names for dedicated EKS cluster
roles, node roles and KMS aliases. Version 1.1.3 included the permissions required for EKS managed node groups to
launch instances in the configured region, verifies the dedicated
`AWSServiceRoleForAmazonEKSNodegroup` service-linked role, discovers regional
instance-type offerings, and creates an EKS volume key policy that permits the
exact Auto Scaling service-linked role to launch encrypted worker volumes.
These permissions remain isolated to the tenant-bound roles.

## Installer capacity prerequisite

For new AWS installation workflows, use the separate Navigan Fargate
installer module (`aws-fargate-installer-v1.0.0`). Applied regional Fargate
On-Demand vCPU quota should allow a 2-vCPU task. Existing CodeBuild installations
remain compatible and require their existing concurrency quota. Neither module
requests quota increases automatically. See CUSTOMER-INSTRUCTIONS.md.

## Existing resources or Navigan recommendations

Customers may supply approved role and KMS ARNs:

```hcl
eks_cluster_role_arns = ["arn:aws:iam::123456789012:role/ExistingEksClusterRole"]
eks_node_role_arns    = ["arn:aws:iam::123456789012:role/ExistingEksNodeRole"]
kms_key_arns          = ["arn:aws:kms:ap-south-1:123456789012:key/example"]

create_recommended_eks_resources = false
```

If the account has no eligible resources, automatic creation is available only
after explicit confirmation:

```hcl
create_recommended_eks_resources     = true
confirm_create_recommended_resources = true
```

Both values must be supplied after reviewing the Terraform plan. Automatic
creation is disabled by default.

Individual resources can instead be requested with approved names:

```hcl
create_eks_cluster_role = true
eks_cluster_role_name   = "NaviganEksClusterRole-dev"
create_eks_node_role    = true
eks_node_role_name      = "NaviganEksNodeRole-dev"
create_eks_kms_key      = true
recommended_kms_alias   = "alias/navigan-dev-eks"

confirm_create_recommended_resources = true
```

## Required inputs

```hcl
region                           = "ap-south-1"
customer_id                      = "CUS-..."
customer_account_id              = "<target AWS account>"
navigan_connector_roles = {
  automatic = "<StatusFunctionRoleArn output>"
  manual    = "<ClusterFunctionRoleArn output>"
}
discovery_external_id = "<separate discovery External ID>"
navigan_execution_role_arn      = "<TerraformExecutionRoleArn output>"
navigan_validation_role_arn     = "<Environment discovery Lambda role ARN>"
navigan_discovery_principal_arn = "<Environment discovery Lambda role ARN>"
external_id                     = "<unique customer/account external ID>"
```

Store the same external ID in the Navigan platform account as a Secrets Manager
secret named:

```text
navigan/provisioning/<customer-id>/<aws-account-id>/external-id
```

The secret value is the raw External ID, not JSON. The Terraform state contains
the sensitive trust policy, so production bootstrap state must use an approved
encrypted backend with locking and tightly controlled access. The External ID
must never be stored in browser storage, logs, cluster records, tickets, or
chat.

## Automatic setup governance

Navigan must not create resources automatically from a read-only discovery
session. Platform-assisted setup requires a separately authorized bootstrap
role and the following workflow:

1. Show the exact proposed resources, region, permissions, and cost impact.
2. Require explicit Cloud Engineer confirmation.
3. Require Platform Architect approval.
4. Generate and validate an immutable Terraform plan.
5. Apply only the approved plan and retain the audit evidence.

Until that bootstrap authorization exists, the UI must direct the customer
administrator to run this module manually.

### AWS account plan visibility (1.1.8)

The discovery and provisioning roles receive only the account-plan state read, scoped to us-east-1. This enables the Free Plan warning and EC2 eligibility checks. Existing deployments must use their original Terraform state and reviewed inputs; review the exact plan before applying. No account upgrade, billing write, network change or cluster creation is authorized by this permission.

### Status-session read access (1.1.9)

The provisioning role's status-session deny excludes only the existing build-status read and five additional reads for safe initial-plan correction: EKS cluster existence, EC2 subnet/type/offering eligibility, and the account plan (us-east-1). All other actions remain explicitly denied for NaviganStatus sessions. Existing allow grants and trust are unchanged. Existing customers must review the exact policy delta against their original Terraform state; do not replace roles, copy state, or apply this archive blindly. IAM simulation is not proof of live access.
