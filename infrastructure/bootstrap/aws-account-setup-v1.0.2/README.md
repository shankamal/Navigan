# Navigan guided AWS account setup — preview 1.0.2

Prepare one combined review of the existing, separate customer bootstrap v1.1.9 and regional Fargate installer v1.0.0 modules. This version preserves the account-plan read and narrowly expands status-session read exceptions for safe initial-plan correction; the existing executor is unchanged. The helper does **not** apply, import, change a trust/policy, request quota, start an ECS task, or mark the account ready. A Terraform plan may take a normal state lock and initialize local provider files; it is not infrastructure application.

## 1. Configure once

Use an authorized customer administrator CLI profile (non-root), Python 3, AWS CLI v2 supporting `configure export-credentials`, and the existing approved Terraform installation. For a new account, extract this ZIP to a private WSL/Linux directory; configure `base/terraform.tfvars` and `executor/terraform.tfvars` using their existing examples. Supply exact approved platform role ARNs, pinned executor image, customer account, customer ID and region. The provisioning External ID and two runtime role ARNs must match across both modules. Discovery uses its own External ID. Existing resources are referenced using the original module's approved values. Include a VPC in `vpc_ids` only when it has no approved installer security group.

For an existing customer, do not initialize a replacement state or overwrite files in the original setup. Point to the two **original** configured state directories and selected workspaces, including their existing customer-specific values. If the executor has not been installed, use the extracted executor directory, configured separately. If resources exist without the authoritative state, stop for administrator ownership reconciliation. Never auto-import, copy state, or add a second installer group. Customers using newer/custom modules or nonstandard backends remain on their existing reviewed workflow until explicitly supported.

Use distinct states, preferably customer-managed encrypted S3 backend with locking. Local or S3 state separation is checked; other backend types require separate review. The helper uses the profile's temporary credentials only in child memory. No root credential, new IAM user, broad permission grant, or credential output is required. Use an already authorized setup administrator. If reads or plans are denied, the report identifies the affected scope; no grants are created by this tool.

## 2. Run one consolidated plan review

From the extracted package:

```bash
python3 prepare-account.py --account YOUR_12_DIGIT_ACCOUNT --region ap-south-1 \
  --customer YOUR_NAVIGAN_CUSTOMER_ID --profile YOUR_CUSTOMER_ADMIN_PROFILE
```

For existing states, add `--base-dir /path/to/original/base --executor-dir /path/to/original/executor`. Do not set global TF workspace, variable, data-directory or command-line overrides. Select the original workspace in each original directory using its established workflow. The helper never migrates state or selects a different workspace.

A private review folder under your home contains `base.tfplan`, `executor.tfplan`, private Terraform review logs and a redacted `review.json` when the corresponding plans succeed. Both plans must be complete, bound to the same account/customer/region, with matching runtime identity and provisioning External ID. Existing no-op resources are reused; permitted creates or updates are listed. Deletes, replacements, imports, out-of-scope addresses, detached state and colliding planned names are rejected. Separate permission and dependency findings are aggregated where evidence is available, rather than reporting only one denial. A successful result is **REVIEW_REQUIRED**, not account readiness or approval. Never share the saved plans, logs, state or tfvars publicly; send only approved/redacted summary fields.

## 3. Customer approval and verification

Review both full saved Terraform plans locally, including trust, exact policy changes, KMS and role scopes and permitted customer requirements. Verify the plan SHA-256 values in `review.json`. After explicit customer approval, apply the exact saved plans via the existing customer Terraform workflow from their original directories (base first, executor second). Do not apply a blocked/incomplete review or re-plan automatically. If a plan or application fails, preserve the original state, inspect the actual result and prepare a fresh review before another application. Remove any separately approved temporary setup grants after successful setup. No automatic apply is implemented in this preview.

Return to Navigan Environments and refresh inventory. Effective IAM/SCP permissions, service-linked roles, current regional available capacity, private endpoint SG/policy, KMS/secret path, ECR repository policy and actual runtime connectivity still need verified evidence. The helper cannot prove these from a plan. ONB-03/04/05 cover the network/registry/bootstrap gates; do not label account ready from this preview alone. No new CodeBuild dependency.

### Registry dependency review (ONB-04)

In the **same** plan-review command, an authorized operator may include
`--registry-profile YOUR_REGISTRY_OWNER_READ_PROFILE --connector-image APPROVED_PINNED_CONNECTOR_ECR_URI`.
The executor image is read from the reviewed executor plan. The connector role
is taken from the approved base plan (including an existing role reference);
if multiple node roles are approved, include `--node-role EXACT_APPROVED_NODE_ROLE_ARN`.
The registry profile is independently checked against the image's registry
account before reading the precise repository and digest. The output reports
missing/unavailable evidence and an additive, exact-role pull statement for
owner review where an explicit grant was not found. It never changes the
repository policy, applies the statement, grants access to all account users,
or confirms a pull based on a policy document. Preserve unrelated policies.
An absent registry profile, conditional/broad policy, missing image, or
unselected node role remains unresolved, not ready. The real executor image
pull and connector rollout must be verified through the approved bootstrap.

Account plan state requires freetier:GetAccountPlanState in us-east-1. Review the exact changes using the original Terraform state. Do not recreate roles or use root credentials for automation. Return to Cloud Accounts and select Recheck access to record the current plan.

### Status-session read access (1.1.9)

The provisioning role's status-session deny excludes only the existing build-status read and five additional reads for safe initial-plan correction: EKS cluster existence, EC2 subnet/type/offering eligibility, and the account plan (us-east-1). All other actions remain explicitly denied for NaviganStatus sessions. Existing allow grants and trust are unchanged. Existing customers must review the exact policy delta against their original Terraform state; do not replace roles, copy state, or apply this archive blindly. IAM simulation is not proof of live access.
