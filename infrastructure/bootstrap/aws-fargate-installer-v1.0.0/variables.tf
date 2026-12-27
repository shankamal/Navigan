variable "region" {
  type = string
}
variable "customer_account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.customer_account_id))
    error_message = "Provide the customer AWS account ID."
  }
}
variable "customer_id" {
  type = string
}
variable "navigan_runtime_role_arns" {
  description = "Navigan cluster API and status Lambda execution roles from the approved account binding."
  type        = set(string)
  validation {
    condition     = length(var.navigan_runtime_role_arns) == 2 && alltrue([for arn in var.navigan_runtime_role_arns : can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:role/.+$", arn))])
    error_message = "Provide the two distinct Navigan runtime role ARNs."
  }
}
variable "external_id" {
  type      = string
  sensitive = true
  validation {
    condition     = length(var.external_id) >= 2 && length(var.external_id) <= 1224
    error_message = "Use the existing provisioning External ID for this customer."
  }
}
variable "installer_image" {
  description = "Approved ECR bootstrap image pinned to its immutable SHA-256 digest."
  type        = string
  validation {
    condition     = can(regex("^[0-9]{12}\\.dkr\\.ecr\\.[a-z0-9-]+\\.amazonaws\\.com(\\.cn)?/[a-z0-9/_-]+@sha256:[a-f0-9]{64}$", var.installer_image))
    error_message = "Use a private ECR image URI with an immutable SHA-256 digest."
  }
}
variable "vpc_ids" {
  description = "VPCs that need a new installer security group. Do not include VPCs already using an approved Navigan installer group."
  type        = set(string)
  default     = []
}
variable "permissions_boundary_arn" {
  type    = string
  default = null
}
