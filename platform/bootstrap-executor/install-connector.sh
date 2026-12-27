#!/usr/bin/env bash
set -euo pipefail
umask 077
export AWS_PAGER=""
PAYLOAD="${NAVIGAN_CONNECTOR_INSTALLATION:?Required installation payload}"
test "$(printf '%s' "$PAYLOAD" | jq -er '.operation // "install-connector"')" = "install-connector"
CLUSTER_NAME="$(printf '%s' "$PAYLOAD" | jq -r '.clusterName')"
CLUSTER_ID="$(printf '%s' "$PAYLOAD" | jq -r '.clusterId')"
CONNECTOR_ID="$(printf '%s' "$PAYLOAD" | jq -r '.connectorId')"
SECRET_ARN="$(printf '%s' "$PAYLOAD" | jq -r '.connectorSecretArn')"
API_BASE_URL="$(printf '%s' "$PAYLOAD" | jq -r '.apiBaseUrl')"
TOOLS_BASE_URL="$(printf '%s' "$PAYLOAD" | jq -r '.toolsBaseUrl // empty')"
SYSTEM_REPO_URL="$(printf '%s' "$PAYLOAD" | jq -r '.systemRepositoryUrl')"
SYSTEM_REPO_REVISION="$(printf '%s' "$PAYLOAD" | jq -r '.systemRepositoryRevision')"
test "$(printf '%s' "$PAYLOAD" | jq -r '.schemaVersion')" = "1.0"
printf '%s' "$CLUSTER_NAME" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'
printf '%s' "$CLUSTER_ID" | grep -Eq '^CLU-[a-f0-9]{32}$'
printf '%s' "$CONNECTOR_ID" | grep -Eq '^KCC-[a-f0-9]{32}$'
printf '%s' "$API_BASE_URL" | grep -Eq '^https://[A-Za-z0-9.-]+(/[A-Za-z0-9/_-]+)?$'
test -z "$TOOLS_BASE_URL" || printf '%s' "$TOOLS_BASE_URL" | grep -Eq '^https://[A-Za-z0-9.-]+(/[A-Za-z0-9/_-]+)?$'
printf '%s' "$SYSTEM_REPO_URL" | grep -Eq '^https://github.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+$'
printf '%s' "$SYSTEM_REPO_REVISION" | grep -Eq '^[A-Za-z0-9._/-]{1,200}$'
# Bind cleanup to the exact attempt; never operate on an arbitrary secret.
printf '%s' "$SECRET_ARN" | grep -Eq "^arn:[a-z0-9-]+:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:navigan/connectors/${CLUSTER_ID}/${CONNECTOR_ID}-[A-Za-z0-9]{6}$"
BOOTSTRAP_STAGE=41
BOOTSTRAP_SECRET_REMOVED=0
finish_bootstrap() {
  rc=$?
  trap - EXIT
  if [ "$BOOTSTRAP_SECRET_REMOVED" -ne 1 ]; then
    if AWS_MAX_ATTEMPTS=1 aws --cli-connect-timeout 3 --cli-read-timeout 5 secretsmanager delete-secret --secret-id "$SECRET_ARN" --force-delete-without-recovery >/dev/null 2>&1; then
      echo "BOOTSTRAP_TEMPORARY_SECRET_CLEANED"
    else
      echo "BOOTSTRAP_TEMPORARY_SECRET_CLEANUP_UNVERIFIED"
      if [ "$rc" -eq 0 ]; then
        rc=1
        BOOTSTRAP_STAGE=48
      fi
    fi
  fi
  rm -f /tmp/bootstrap-credentials /tmp/connector-token /tmp/github-token /tmp/navigan-kubeconfig
  if [ "$rc" -ne 0 ]; then
    echo "BOOTSTRAP_FAILED_STAGE $BOOTSTRAP_STAGE"
    exit "$BOOTSTRAP_STAGE"
  fi
}
trap finish_bootstrap EXIT
HELM_VERSION=3.22.0
HELM_ARCHIVE="helm-v${HELM_VERSION}-linux-amd64.tar.gz"
curl --fail --silent --show-error --location --http1.1 --retry 5 --retry-all-errors --retry-delay 2 --output "/tmp/${HELM_ARCHIVE}" "https://get.helm.sh/${HELM_ARCHIVE}"
curl --fail --silent --show-error --location --http1.1 --retry 5 --retry-all-errors --retry-delay 2 --output "/tmp/${HELM_ARCHIVE}.sha256sum" "https://get.helm.sh/${HELM_ARCHIVE}.sha256sum"
cd /tmp && sha256sum --check "${HELM_ARCHIVE}.sha256sum" && cd -
tar -xzf "/tmp/${HELM_ARCHIVE}" -C /tmp
install -m 0755 /tmp/linux-amd64/helm /tmp/helm
/tmp/helm version --short
BOOTSTRAP_STAGE=42
KUBERNETES_VERSION="$(aws eks describe-cluster --name "$CLUSTER_NAME" --query 'cluster.version' --output text)"
BOOTSTRAP_STAGE=41
curl --fail --silent --show-error --location --http1.1 --retry 5 --retry-all-errors --retry-delay 2 --output /tmp/kubectl "https://dl.k8s.io/release/v${KUBERNETES_VERSION}.0/bin/linux/amd64/kubectl"
curl --fail --silent --show-error --location --http1.1 --retry 5 --retry-all-errors --retry-delay 2 --output /tmp/kubectl.sha256 "https://dl.k8s.io/release/v${KUBERNETES_VERSION}.0/bin/linux/amd64/kubectl.sha256"
echo "$(cat /tmp/kubectl.sha256)  /tmp/kubectl" | sha256sum --check
chmod 0700 /tmp/kubectl
BOOTSTRAP_STAGE=42
aws eks update-kubeconfig --name "$CLUSTER_NAME" --kubeconfig /tmp/navigan-kubeconfig
BOOTSTRAP_STAGE=43
READY_SYSTEM_NODES=$(
  /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig get nodes \
    -l navigan.io/platform-services=true -o json |
  jq '[.items[] | select(any(.status.conditions[]; .type == "Ready" and .status == "True"))] | length'
)
if [ "$READY_SYSTEM_NODES" -lt 2 ]; then
  echo "At least two Ready protected system nodes are required; found $READY_SYSTEM_NODES."
  /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig get nodes -o wide
  exit 1
fi

BOOTSTRAP_STAGE=44
echo "CHECK_BOOTSTRAP_SECRET_AND_CHART_ACCESS"
install -m 0600 /dev/null /tmp/bootstrap-credentials
aws secretsmanager get-secret-value --secret-id "$SECRET_ARN" --query SecretString --output text > /tmp/bootstrap-credentials
install -m 0600 /dev/null /tmp/connector-token
jq -erj '.connectorToken | select(type=="string" and length>0)' /tmp/bootstrap-credentials > /tmp/connector-token
install -m 0600 /dev/null /tmp/github-token
jq -erj '.githubToken | select(type=="string" and length>0)' /tmp/bootstrap-credentials > /tmp/github-token
test -s /tmp/github-token
BOOTSTRAP_STAGE=45
/tmp/helm repo add argo https://argoproj.github.io/argo-helm
/tmp/helm repo update argo
echo "BOOTSTRAP_SECRET_AND_CHART_ACCESS_OK"
BOOTSTRAP_STAGE=46
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n kube-system \
  patch deployment coredns --type strategic --patch '{
    "spec": {
      "template": {
        "spec": {
          "nodeSelector": {
            "navigan.io/platform-services": "true"
          },
          "tolerations": [
            {
              "key": "navigan.io/system-only",
              "operator": "Equal",
              "value": "true",
              "effect": "NoSchedule"
            }
          ]
        }
      }
    }
  }'
if ! /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n kube-system \
  rollout status deployment/coredns --timeout=5m; then
  /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n kube-system \
    get pods -l k8s-app=kube-dns -o wide || true
  exit 1
fi

/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig create namespace navigan-system --dry-run=client -o yaml | /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig apply -f -
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig create namespace argocd --dry-run=client -o yaml | /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig apply -f -
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n navigan-system create secret generic navigan-cluster-connector --from-file=token=/tmp/connector-token --dry-run=client -o yaml | /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig apply -f -
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n argocd create secret generic navigan-system-repository \
  --from-literal=type=git \
  --from-literal=url="$SYSTEM_REPO_URL" \
  --from-literal=username=x-access-token \
  --from-file=password=/tmp/github-token \
  --dry-run=client -o yaml |
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig label --local -f - \
  argocd.argoproj.io/secret-type=repository -o yaml |
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig apply -f -

cat >/tmp/argocd-values.yaml <<YAML
global:
  nodeSelector:
    navigan.io/platform-services: "true"
  tolerations:
    - key: navigan.io/system-only
      operator: Equal
      value: "true"
      effect: NoSchedule
configs:
  params:
    server.insecure: "true"
    server.basehref: "/tools/clusters/${CLUSTER_ID}/argocd"
  cm:
    admin.enabled: "false"
    users.anonymous.enabled: "true"
  rbac:
    policy.default: role:readonly
server:
  service:
    type: ClusterIP
  ingress:
    enabled: false
dex:
  enabled: false
notifications:
  enabled: false
YAML

/tmp/helm --kubeconfig /tmp/navigan-kubeconfig upgrade --install argocd argo/argo-cd --version 10.9.0 --namespace argocd --values /tmp/argocd-values.yaml --wait --timeout 15m
/tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig apply -f - <<YAML
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: navigan-system
  namespace: argocd
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: default
  source:
    repoURL: "$SYSTEM_REPO_URL"
    targetRevision: "$SYSTEM_REPO_REVISION"
    path: applications
    directory:
      recurse: true
  destination:
    server: https://kubernetes.default.svc
    namespace: argocd
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
      allowEmpty: false
    syncOptions:
      - CreateNamespace=true
      - PruneLast=true
      - ServerSideApply=true
YAML

BOOTSTRAP_STAGE=47
for attempt in $(seq 1 120); do
  if /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n navigan-system \
    get deployment navigan-cluster-connector >/dev/null 2>&1; then
    break
  fi
  if [ "$attempt" -eq 120 ]; then
    echo "Argo CD did not create the connector deployment within 10 minutes."
    /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n argocd get applications -o wide || true
    /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n argocd describe application navigan-system || true
    exit 1
  fi
  if [ $((attempt % 12)) -eq 0 ]; then
    /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n argocd get applications -o wide || true
  fi
  sleep 5
done
if ! /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n navigan-system rollout status deployment/navigan-cluster-connector --timeout=20m; then
  /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n argocd get applications -o wide || true
  /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n argocd describe application navigan-system || true
  /tmp/kubectl --kubeconfig /tmp/navigan-kubeconfig -n navigan-system get pods -o wide || true
  exit 1
fi

BOOTSTRAP_STAGE=48
aws secretsmanager delete-secret --secret-id "$SECRET_ARN" --force-delete-without-recovery >/dev/null
BOOTSTRAP_SECRET_REMOVED=1
