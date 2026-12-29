# AWS administrator instructions

Bootstrap package version: **1.1.9**

Run this package only from an authorized administrator workstation in the
intended customer AWS account. Selecting **Customer-managed setup** in Navigan
does not create or change AWS resources.

## Existing accounts

Use the original encrypted Terraform state, workspace, approved values and
customer pipeline. Preserve the current provisioning External ID. Never import
or recreate existing infrastructure using a fresh state. Compare the live
principals, conditions and permissions boundary against the saved plan.
For a 1.1.4 upgrade accept only reviewed in-place provisioning role trust
and inline restriction changes. Reject all unrelated changes, removals of
existing principals or restrictions, and replacements. If discovery shares an ID,
arrange an independently approved rotation first. Never set a managed role to
null to avoid a change. Custom modules and 1.2.0 customers should merge the
two connector statements and session restrictions into their existing source.
Do not replace a newer package or apply a parallel IAM stack.

### Upgrade from 1.1.5 or 1.1.6

Preserve the existing account, region, role names, four principals and External IDs.
Plan from the original state. Expect one in-place update to the provisioning
inline policy (NaviganEksProvisioning), or no changes if already current.
The connector session now permits eks:TagResource only on access entries
for NaviganClusterInstallerRole in this account and region. Keep both the
NotAction exception and the matching NotResource denial together.
The provisioning policy keeps direct KMS calls denied for installation sessions.
It permits GenerateDataKey through regional Secrets Manager only for
`navigan/connectors/CLU-*/KCC-*` in the configured account. Preserve both
independent denials. The installer reads the secret using its own role.
The connector uses the AWS managed Secrets Manager key. Leave any EKS
volume key policies unchanged. Check that neither a permissions boundary
nor an organization policy blocks this request.

Polling remains limited to CodeBuild status. Keep the installer policy and
any additional policies. Check the total inline size including custom grants.
If another region shares the role, review its precise installer entry ARN
separately before rollout. Never replace a working regional binding.

After approval and application, check installer access on each affected
cluster. Confirm no installer is running before a single authorized retry.
Verify the installer build ID, connector registration and platform health.
The role check covers only role assumption.

## Information supplied by the Navigan operator

- Exact StatusFunctionRoleArn (automatic) and ClusterFunctionRoleArn (manual)
  from the same deployed stack as TerraformExecutionRoleArn. Compare both
  values with the live Lambda execution roles before approving the plan.
- A separate discovery_external_id when this state manages discovery.
- Navigan customer ID
- Customer AWS account ID and region
- Navigan Terraform execution-role ARN
- Navigan Environment Lambda validation-role ARN
- Approved EKS cluster role, node role and KMS key ARNs, when they already exist
- The current provisioning External ID for upgrades or a new unique ID for initial setup

Never reuse another customer's External ID or bootstrap configuration.

## Windows CMD procedure for new accounts

1. Extract the ZIP into a new directory and open Command Prompt in that
   directory.
2. Select the intended AWS CLI profile and confirm the active identity:

   ```cmd
   set "AWS_PROFILE=<customer-admin-profile>"
   set "AWS_SHARED_CREDENTIALS_FILE=%USERPROFILE%\.aws\credentials"
   set "AWS_CONFIG_FILE=%USERPROFILE%\.aws\config"
   aws sts get-caller-identity
   ```

   Stop if the returned account ID is not the customer account being
   onboarded.

3. Copy `terraform.tfvars.example` to `terraform.tfvars` and replace every
   placeholder. Use a unique provisioning External ID. Set
   `navigan_discovery_principal_arn = null` only if discovery is managed outside this state.
4. Initialize, validate and save a plan:

   ```cmd
   terraform init
   terraform fmt -check
   terraform validate
   terraform plan -out=navigan-bootstrap.tfplan
   ```

5. Review the plan. Confirm the account, role names, approved role ARNs, KMS
   key ARNs and resource counts. Reject any unexpected deletion or replacement.
6. Apply only the saved, reviewed plan:

   ```cmd
   terraform apply "navigan-bootstrap.tfplan"
   ```

7. Return the role ARN and completion evidence to the Navigan operator. Transfer
   the provisioning External ID only through the organization's approved secret
   exchange mechanism. Do not place it in email, chat, tickets, or logs.
8. Return to Navigan and run **Fetch AWS inventory**. After AWS STS verifies
   the supplied External ID, Navigan reads the exact value enforced by
   `NaviganProvisioningRole` and registers it in the platform account as:

   `navigan/provisioning/<customer-id>/<aws-account-id>/external-id`

   Navigan stores the raw value securely but displays only its ARN. If a
   previously registered value differs from the IAM trust policy, discovery
   stops instead of overwriting either side.

9. Return to the environment draft, select **Fetch AWS inventory**, choose the
   eligible resources, apply the verified baseline and save the revision.

## Required review results

- Terraform validation succeeds.
- The provisioning trust permits only `sts:AssumeRole`.
- The trusted principals are limited to the exact Navigan Terraform execution
  role, Environment validation role and both connector roles.
- The trust requires the unique provisioning External ID.
- `iam:PassRole` is limited to the approved EKS roles.
- EC2 instance launches are restricted to the configured AWS region.
- Access to the EKS managed-node-group service-linked role is limited to its
  exact role ARN.
- KMS permissions are limited to approved keys.
- Navigan-created KMS keys allow only the account root and the exact Auto
  Scaling service-linked role required for encrypted EKS worker volumes.
- Discovery can list regional instance-type offerings so the environment
  blueprint can select multiple compatible worker types.
- The reviewed plan contains no unexpected deletion or replacement.

## Sensitive files

`terraform.tfvars` and Terraform state contain sensitive material. Store state
in an approved encrypted backend with locking for production use. For a local
test, restrict access to the working directory and remove local sensitive
artifacts after the bootstrap has been transferred to managed state.

Never send AWS credentials, the External ID, `terraform.tfvars`, Terraform
state, or the saved plan through email, chat, tickets, or application logs.


## Installer prerequisites and acceptance

For platform connector bootstrap, the standard new executor is the separate
AWS Fargate installer module. Install it once per customer account and region,
using the existing approved VPC and private node subnets. Confirm at least
2 available On-Demand Fargate vCPUs. Existing CodeBuild-based installations
remain supported and use their own concurrency quota. No quota increases are
requested automatically. Actual capacity and Kubernetes readiness are verified
during a real installation.


This package manages trust. Preserve the separately approved private installer,
its project-specific CodeBuild controls, EKS access and connector secret policy.
Review EKS administrator access and the control-plane ingress grant before
enabling installation. Do not grant broad service access to pass a check.
The session restrictions limit actions, not the set of clusters. Review resource
conditions, organizational policies and boundaries separately.

After authorized application, refresh discovery and recheck each cluster in
Operations. This checks role assumption only. Verify an authorized installation
and subsequent status separately. Roll back via a reviewed plan restoring the
previous trust and policy in the original state. Never destroy the stack.

### AWS account plan visibility (1.1.8)

The discovery and provisioning roles receive only the account-plan state read, scoped to us-east-1. This enables the Free Plan warning and EC2 eligibility checks. Existing deployments must use their original Terraform state and reviewed inputs; review the exact plan before applying. No account upgrade, billing write, network change or cluster creation is authorized by this permission.

### Status-session read access (1.1.9)

The provisioning role's status-session deny excludes only the existing build-status read and five additional reads for safe initial-plan correction: EKS cluster existence, EC2 subnet/type/offering eligibility, and the account plan (us-east-1). All other actions remain explicitly denied for NaviganStatus sessions. Existing allow grants and trust are unchanged. Existing customers must review the exact policy delta against their original Terraform state; do not replace roles, copy state, or apply this archive blindly. IAM simulation is not proof of live access.
