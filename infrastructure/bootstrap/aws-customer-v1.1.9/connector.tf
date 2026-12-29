# The deployment supplies both exact IAM role ARNs. Never trust an account root.
variable "customer_account_id" {
  type     = string
  nullable = false
}
variable "navigan_connector_roles" {
  type     = object({ automatic = string, manual = string })
  nullable = false
}
variable "discovery_external_id" {
  type      = string
  sensitive = true
  default   = null
}

locals {
  provisioning_callers = [
    var.navigan_execution_role_arn, var.navigan_validation_role_arn,
    var.navigan_connector_roles.automatic, var.navigan_connector_roles.manual
  ]
  connector_sessions = {
    Automatic = { arn = var.navigan_connector_roles.automatic, sessions = ["NaviganConnector-*"] }
    Manual    = { arn = var.navigan_connector_roles.manual, sessions = ["NaviganConnector-*", "NaviganStatus-*"] }
  }
}
