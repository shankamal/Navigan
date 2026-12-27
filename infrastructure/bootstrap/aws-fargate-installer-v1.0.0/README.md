# Navigan AWS Fargate bootstrap installer 1.0.0

Use this module **once per customer AWS account and region**. It supplements the
existing AWS customer bootstrap; it does not replace provisioning, upgrade,
migration or discovery infrastructure. The customer VPC is reused. No ECS
service, load balancer, EC2 instance, NAT gateway, or Fargate task is started by
Terraform. A standalone task exists only for a requested installation.

## Customer setup

1. Complete the standard Navigan AWS account binding and base bootstrap.
2. Obtain the approved installer image URI including its ECR digest and the
   two Navigan runtime role ARNs from the deployment administrator. Use the
   existing customer provisioning External ID privately.
3. Copy `terraform.tfvars.example` to a private `terraform.tfvars`, fill in
   the values, and use your authorized customer AWS administrator profile.
   For an existing installation that already has an approved installer
   security group, leave `vpc_ids` empty. For new VPCs provide only the VPC IDs
   with no existing installer group. Adding a second tagged group in the same
   VPC would make the existing installer selection ambiguous.
4. Run `terraform init`, `terraform plan -out=bootstrap.tfplan` and review the
   additions. Apply the saved plan only after customer authorization. Use a
   separate Terraform state for this module; preserve the old state.
5. Once the Navigan platform release is deployed, use the existing
   **Restart platform bootstrap** operation (or automatic installation after
   cluster creation). Existing approved environment snapshots automatically
   adopt the deployed executor. Prefer the FARGATE executor in new environment
   configurations; AUTO is backward compatible. Existing CodeBuild jobs remain
   readable. Neither the existing EKS provisioning runner nor migration-specific
   CodeBuild jobs are changed by this release.

The three regional roles have distinct purposes: the cross-account controller
starts/checks the installer and prepares access; the task role installs on EKS;
the task execution role pulls the image and writes logs. The original
NaviganProvisioningRole, its inline policies, the cluster and the nodes are
untouched. Both control-plane caller roles must be granted assume-role access
by the shared platform release. The module's separate state is owned by the
customer administrator.

## Image and connectivity

A private ECR image pinned by digest is required. If hosted centrally in
Navigan's account, its repository policy must allow the specific customer task
execution role (or the customer account principal with an exact
`aws:PrincipalArn` condition) to pull the three ECR image-read actions.
Alternatively an authorized administrator may mirror the same tested image to
customer ECR. The module does not change any repository policy.

Use existing private node subnets with egress to the EKS API, AWS APIs, ECR
(including S3 layers), GitHub, Helm and Kubernetes artifact hosts. A VPC with
AWS endpoints alone may still need existing controlled internet egress for
public artifacts. The installer runs as a Linux/x86_64 Fargate task with
2 vCPU/4 GiB and a 55-minute execution bound. Check regional Fargate On-Demand
vCPU quota (at least 2 available for a task), subnet IPs, and two Ready system
nodes before the first real run. No quota increase is requested automatically.

## Validate success

ECS task `STOPPED` with installer exit code 0 means installer execution
completed. Navigan still requires connector registration and platform health
before marking the cluster active. See `/navigan/bootstrap/fargate` in customer
CloudWatch Logs. On a failed start the API cleans up its temporary secret when
the rejection is definitive. Ambiguous launch outcomes require inspecting ECS
before another attempt. Successful and failed running tasks clean up temporary
credential files and attempt secret deletion.

The Fargate task can have its own account-specific capacity limits and network
or registry issues. Quota discovery and offline tests do not prove actual EKS
installation. Validate Keystone first, then test a real first-time onboarding
when the next authorized customer account is available.
