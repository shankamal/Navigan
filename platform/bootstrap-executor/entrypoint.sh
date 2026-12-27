#!/usr/bin/env bash
set -euo pipefail
umask 077
export AWS_PAGER=""
# The ephemeral token is never exposed through task overrides or log messages.
# Bound runtime, including a failed installation. ECS stops the task on exit.
cleanup() {
  local status=$?
  trap - EXIT
  if (( status != 0 )); then
    local arn
    arn=$(printf '%s' "${NAVIGAN_CONNECTOR_INSTALLATION:-}" | jq -r '.connectorSecretArn // empty' 2>/dev/null || true)
    if [[ -n "$arn" ]]; then
      aws secretsmanager delete-secret --secret-id "$arn" --force-delete-without-recovery >/dev/null 2>&1 || true
    fi
  fi
  rm -rf /tmp/bootstrap-credentials /tmp/connector-token /tmp/github-token /tmp/navigan-kubeconfig /tmp/kubectl* /tmp/argocd-values.yaml /tmp/helm* /tmp/linux-amd64
  exit "$status"
}
trap cleanup EXIT
timeout --signal=TERM --kill-after=30s 55m /opt/navigan/install-connector.sh
