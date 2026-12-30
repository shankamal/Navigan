# Connect your AWS account to Navigan

**You need:** access to the AWS account as an administrator authorized to create IAM roles and CloudFormation stacks. Use your organization's approved sign-in method, not the root user.

## 1. Open the authorization link
In Navigan, open Cloud Accounts, select your customer, and choose Resume setup or Prepare customer setup. Confirm the AWS account ID and region displayed. Choose **Authorize in AWS Console**. Sign in to that exact AWS account and select the displayed region.

## 2. Review and create the stack
AWS CloudFormation opens a prepared stack. Review the template: it creates only the read-only `NaviganDiscoveryRole` with customer-specific trust. Confirm the account and region again. Acknowledge that CloudFormation may create an IAM resource with a custom name, and choose **Create stack**. Wait for **CREATE_COMPLETE**.

If the role already exists, do not delete or overwrite it. Ask your administrator to review its ownership and use the existing approved connection/adoption workflow where eligible.

## 3. Return to Navigan
Navigan checks the connection automatically. If checking has paused, choose **Verify connection**. Review any AWS Free Plan restrictions and acknowledge them if applicable. **Connected** means discovery access is verified; proceed to Environments for independently approved provisioning and resource setup.

## If the link expires or does not open
Choose **Refresh authorization link**. Alternatively, choose **Download discovery template**. In the correct AWS account and region, open CloudFormation → Create stack → With new resources → Upload a template file. Upload the downloaded JSON and enter the stack name displayed in Navigan. Review, acknowledge IAM and create the stack.

Keep the link and template private. No access keys, CLI, WSL or Python are required for these steps. Do not run the Terraform alternative as well; it would attempt to manage the same IAM role. If your organization requires Terraform or a permissions boundary, use the existing enterprise customer-managed setup instead.
