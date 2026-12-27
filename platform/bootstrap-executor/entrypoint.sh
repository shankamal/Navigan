#!/usr/bin/env bash
set -euo pipefail
umask 077
export AWS_PAGER=""
# The ephemeral token is never exposed through task overrides or log messages.
# Bound runtime, including a failed installation. ECS stops the task on exit.
cleanup() {
  local status=$?
  trap - EXIT
  # The shared installer handles normal exits. A timeout may bypass its
  # EXIT trap; retry only for the same validated attempt on timed termination.
  if (( status == 124 || status == 137 )); then
    local arn cluster connector
    arn=$(printf '%s' "${NAVIGAN_CONNECTOR_INSTALLATION:-}" | jq -r '.connectorSecretArn // empty' 2>/dev/null || true)
    cluster=$(printf '%s' "${NAVIGAN_CONNECTOR_INSTALLATION:-}" | jq -r '.clusterId // empty' 2>/dev/null || true)
    connector=$(printf '%s' "${NAVIGAN_CONNECTOR_INSTALLATION:-}" | jq -r '.connectorId // empty' 2>/dev/null || true)
    if [[ "$cluster" =~ ^CLU-[a-f0-9]{32}$ && "$connector" =~ ^KCC-[a-f0-9]{32}$ &&
      "$arn" =~ ^arn:[a-z0-9-]+:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:navigan/connectors/$cluster/$connector-[A-Za-z0-9]{6}$ ]]; then
      if ! AWS_MAX_ATTEMPTS=1 aws --cli-connect-timeout 3 --cli-read-timeout 5 secretsmanager delete-secret --secret-id "$arn" --force-delete-without-recovery >/dev/null 2>&1; then
        echo "BOOTSTRAP_TEMPORARY_SECRET_CLEANUP_UNVERIFIED"
      fi
    fi
  fi
  rm -rf /tmp/bootstrap-credentials /tmp/connector-token /tmp/github-token /tmp/navigan-kubeconfig /tmp/kubectl* /tmp/argocd-values.yaml /tmp/helm* /tmp/linux-amd64
  exit "$status"
}
trap cleanup EXIT
timeout --signal=TERM --kill-after=30s 55m /opt/navigan/install-connector.sh
