"use client";
import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Building2,
  Github,
  Check,
  ChevronDown,
  Clock3,
  CloudCog,
  EllipsisVertical,
  ExternalLink,
  Filter,
  KeyRound,
  Layers3,
  Network,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  UserRound,
  UsersRound,
} from "lucide-react";
import { useAuth } from "@/shared/auth/auth-provider";
import { hasPermission } from "@/shared/auth/permissions";
import { ApiError } from "@/shared/api/client";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Loading,
  PageHeading,
  Pagination,
  formatDate,
} from "@/shared/components/ui";
import { environments } from "@/modules/environment-management/services/environments";
import { cloudConnections } from "@/modules/environment-management/services/cloud-connections";
import { AccountPlanNotice } from "@/modules/environment-management/components/account-plan-notice";
import { InitialRequestCorrection } from "./initial-request-correction";
import { customersService } from "@/modules/customer-management/services/customers";
import { useClusterCount, useClusters } from "./hooks/queries";
import {
  planCertified,
  planChecks,
  certificationRemedy,
} from "./plan-certification";
import { executionGuidance, planWarning } from "./execution-guidance";
import { clusters } from "./service";
import { beginGitHubReturn } from "./github-authorization";
import setupStyles from "./cluster-setup-studio.module.css";
import {
  clusterLifecycleActions,
  needsGitHubConnection,
  shouldShowClusterExecutionPanel,
  supportedEksVersions,
} from "./model";
import type {
  Cluster,
  ClusterAction,
  ClusterFilters,
  ClusterInput,
  ClusterNodeGroupInput,
} from "./model";
import "./cluster-directory.css";
import "./cluster-workspace.css";
import { ClusterMetrics } from "./cluster-metrics";
import { ProviderBadges } from "@/modules/customer-management/components/customer-badges";

function objectValue(value: unknown): Record<string, unknown> {
  return value != null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function arrayValue(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? (value as Record<string, unknown>[]) : [];
}

function textValue(value: unknown, fallback = "Not configured") {
  return typeof value === "string" && value ? value : fallback;
}

function approvedProvisioningSecrets(...values: unknown[]) {
  return values
    .flatMap((value) => (Array.isArray(value) ? value : []))
    .map((item) => {
      if (typeof item === "string") return { arn: item, name: item };
      const record = objectValue(item);
      const arn = record.arn || record.ARN || record.secretArn;
      return {
        arn: typeof arn === "string" ? arn : "",
        name:
          typeof record.name === "string"
            ? record.name
            : typeof record.secretName === "string"
              ? record.secretName
              : typeof arn === "string"
                ? arn
                : "",
      };
    })
    .filter(
      (item, index, items) =>
        Boolean(item.arn) &&
        items.findIndex((candidate) => candidate.arn === item.arn) === index,
    );
}

function recommendedNodeGroupName(clusterName: string, index = 0): string {
  const clusterPrefix = clusterName
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  const workload = index === 0 ? "system" : `workload-${index + 1}`;
  return clusterPrefix ? `${clusterPrefix}-${workload}-ng` : `${workload}-ng`;
}

const statusLabels: Record<string, string> = {
  DRAFT: "Draft",
  SUBMITTED: "Submitted",
  UNDER_REVIEW: "Under review",
  APPROVED: "Approved",
  PLAN_RUNNING: "Plan running",
  PLAN_READY: "Plan ready",
  APPLYING: "Applying",
  BOOTSTRAPPING: "Installing platform services",
  BOOTSTRAP_FAILED: "Platform bootstrap failed",
  ACTIVE: "Active",
  STOPPING: "Scaling workers to zero",
  STOPPED: "Worker capacity stopped",
  STARTING: "Restoring worker capacity",
  DELETING: "Deleting",
  DELETED: "Deleted",
  FAILED: "Failed",
  REJECTED: "Rejected",
};

function clusterStatusLabel(status: string): string {
  return statusLabels[status] || status.replaceAll("_", " ");
}

const clusterStatusDescriptions: Record<string, string> = {
  DRAFT: "Configuration in progress",
  SUBMITTED: "Awaiting architecture review",
  UNDER_REVIEW: "Architecture review in progress",
  APPROVED: "Approved for planning",
  PLAN_RUNNING: "Generating Terraform plan",
  PLAN_READY: "Plan ready for review",
  APPLYING: "Provisioning cloud resources",
  BOOTSTRAPPING: "Installing Navigan platform services",
  BOOTSTRAP_FAILED: "Platform service installation failed",
  ACTIVE: "Cluster is operational",
  STOPPING: "Scaling worker capacity down",
  STOPPED: "Worker capacity is stopped",
  STARTING: "Restoring worker capacity",
  DELETING: "Cluster deletion in progress",
  DELETED: "Cluster has been removed",
  FAILED: "Provisioning requires remediation",
  REJECTED: "Returned for changes",
};

function identityDisplayName(subject: {
  type: "USER" | "GROUP";
  displayName: string;
}): string {
  if (subject.type !== "GROUP" || !subject.displayName.startsWith("NAVIGAN_")) {
    return subject.displayName;
  }
  return subject.displayName
    .replace(/^NAVIGAN_/, "")
    .split("_")
    .filter(Boolean)
    .map((part) => part.slice(0, 1).toUpperCase() + part.slice(1).toLowerCase())
    .join(" ");
}

type ClusterAdminMode = "directory" | "reviews" | "operations";
type ClusterToolCode =
  "HEADLAMP" | "GRAFANA" | "PROMETHEUS" | "ARGOCD" | "WEBKUBECTL";

interface ClusterAdminPageProps {
  mode?: ClusterAdminMode;
}

const directOperations: Partial<
  Record<ClusterAction["code"], "stop" | "start" | "delete">
> = {
  STOP: "stop",
  START: "start",
  DELETE: "delete",
};
const actionLinks: Partial<
  Record<ClusterAction["code"], (cluster: Cluster) => string>
> = {
  MANAGE_ACCESS: (cluster) =>
    `/clusters/access?cluster=${encodeURIComponent(cluster.clusterId)}`,
};

const actionLabels: Partial<Record<ClusterAction["code"], string>> = {
  MANAGE: "Manage Cluster",
  MANAGE_ACCESS: "Authorization",
};
const hiddenDirectoryActions = new Set<ClusterAction["code"]>([
  "DASHBOARD",
  "WEBKUBECTL",
]);

function clusterActionLabel(action: ClusterAction) {
  return actionLabels[action.code] || action.label;
}

function ClusterActionMenu({
  cluster,
  busy,
  onAction,
}: {
  cluster: Cluster;
  busy: boolean;
  onAction: (cluster: Cluster, action: ClusterAction) => void;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<CSSProperties>();
  const repository = objectValue(
    objectValue(objectValue(cluster.configuration).platformBaseline).repository,
  );
  const pending = needsGitHubConnection(
    cluster.status,
    textValue(repository.organization, ""),
    textValue(repository.connectionStatus, ""),
    repository.ownerVerified === true,
  );
  const menuActions = cluster.allowedActions.filter(
    (action) =>
      !hiddenDirectoryActions.has(action.code) &&
      !(
        cluster.status === "SUBMITTED" &&
        ["APPROVE", "REJECT"].includes(action.code)
      ) &&
      !(pending && action.code === "APPROVE"),
  );
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      const target = event.target as Node;
      if (
        !trigger.current?.contains(target) &&
        !popup.current?.contains(target)
      ) {
        setOpen(false);
      }
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", closeOnEscape);
    window.addEventListener("resize", () => setOpen(false), { once: true });
    window.addEventListener("scroll", () => setOpen(false), {
      capture: true,
      once: true,
    });
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [open]);
  const toggle = () => {
    if (open) {
      setOpen(false);
      return;
    }
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect) return;
    const width = 260;
    const estimatedHeight = Math.min(
      360,
      Math.max(56, menuActions.length * 58),
    );
    const opensAbove =
      rect.bottom + estimatedHeight + 12 > window.innerHeight &&
      rect.top > estimatedHeight;
    setPosition({
      left: Math.max(
        12,
        Math.min(rect.right - width, window.innerWidth - width - 12),
      ),
      top: opensAbove
        ? Math.max(12, rect.top - estimatedHeight - 4)
        : rect.bottom + 4,
      width,
    });
    setOpen(true);
  };
  const items =
    menuActions.length > 0 ? (
      menuActions.map((action) => {
        const operation = directOperations[action.code];
        const actionHref = actionLinks[action.code]?.(cluster);
        if (!operation && action.enabled) {
          return (
            <Link
              key={action.code}
              href={actionHref || `/clusters/${cluster.clusterId}`}
              role="menuitem"
              className="cluster-action-item"
              onClick={() => setOpen(false)}
            >
              {clusterActionLabel(action)}
            </Link>
          );
        }
        return (
          <button
            key={action.code}
            type="button"
            role="menuitem"
            className={`cluster-action-item ${
              action.destructive ? "danger" : ""
            }`}
            disabled={!action.enabled || busy}
            title={action.disabledReason || undefined}
            onClick={() => {
              setOpen(false);
              onAction(cluster, action);
            }}
          >
            <span>{clusterActionLabel(action)}</span>
            {!action.enabled && action.disabledReason && (
              <small>{action.disabledReason}</small>
            )}
          </button>
        );
      })
    ) : (
      <div className="cluster-action-empty" role="status">
        Actions are unavailable until the Dev backend capability update is
        deployed.
      </div>
    );
  return (
    <div className="cluster-action-menu">
      <button
        ref={trigger}
        type="button"
        className="cluster-action-trigger"
        aria-label={`Actions for ${cluster.clusterName}`}
        aria-haspopup="menu"
        aria-expanded={open}
        title={`Actions for ${cluster.clusterName}`}
        onClick={toggle}
      >
        <EllipsisVertical size={20} aria-hidden="true" />
      </button>
      {open &&
        position &&
        createPortal(
          <div
            ref={popup}
            className="cluster-action-popover"
            role="menu"
            aria-label={`Actions for ${cluster.clusterName}`}
            style={position}
          >
            {items}
          </div>,
          document.body,
        )}
    </div>
  );
}

const initialStatusByMode: Record<ClusterAdminMode, string | undefined> = {
  directory: undefined,
  reviews: "SUBMITTED",
  operations: "PLAN_RUNNING",
};

export function ClusterAdminPage({
  mode = "directory",
}: ClusterAdminPageProps = {}) {
  const { identity } = useAuth();
  const queryClient = useQueryClient();
  const [actionError, setActionError] = useState<unknown>();
  const operation = useMutation({
    mutationFn: async ({
      cluster,
      action,
      reason,
    }: {
      cluster: Cluster;
      action: "stop" | "start" | "delete";
      reason: string;
    }) => clusters.action(cluster.clusterId, action, cluster.version, reason),
    onSuccess: async () => {
      setActionError(undefined);
      await queryClient.invalidateQueries({ queryKey: ["clusters"] });
      await queryClient.invalidateQueries({ queryKey: ["cluster-count"] });
    },
    onError: setActionError,
  });
  const [filters, setFilters] = useState<ClusterFilters>({
    page: 0,
    pageSize: 20,
    status: initialStatusByMode[mode],
  });
  useEffect(() => {
    const syncStatus = () => {
      const value = new URLSearchParams(window.location.search).get("status");
      const allowed =
        mode === "reviews"
          ? ["SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED"]
          : mode === "operations"
            ? ["PLAN_RUNNING", "PLAN_READY", "APPLYING", "FAILED", "ACTIVE"]
            : Object.keys(statusLabels);
      const status =
        value && allowed.includes(value) ? value : initialStatusByMode[mode];
      setFilters((old) => ({ ...old, page: 0, status }));
    };
    syncStatus();
    window.addEventListener("popstate", syncStatus);
    return () => window.removeEventListener("popstate", syncStatus);
  }, [mode]);
  const [view, setView] = useState<"list" | "board">("list");
  const [search, setSearch] = useState("");
  useEffect(() => {
    const timeout = setTimeout(
      () =>
        setFilters((previous) => ({
          ...previous,
          page: 0,
          search: search.trim() || undefined,
        })),
      300,
    );
    return () => clearTimeout(timeout);
  }, [search]);
  const query = useClusters(filters);
  const total = useClusterCount(undefined, mode === "directory");
  const active = useClusterCount("ACTIVE", mode !== "reviews");
  const draft = useClusterCount("DRAFT", mode === "directory");
  const submitted = useClusterCount("SUBMITTED", mode !== "operations");
  const underReview = useClusterCount("UNDER_REVIEW", mode !== "operations");
  const planReady = useClusterCount("PLAN_READY", mode !== "reviews");
  const applying = useClusterCount("APPLYING", mode !== "reviews");
  const failed = useClusterCount("FAILED", mode !== "reviews");
  const activeRate =
    mode === "directory" && total.data
      ? Math.round(((active.data ?? 0) / total.data) * 100)
      : 0;
  const metrics =
    mode === "reviews"
      ? [
          {
            label: "Submitted",
            value: submitted.data,
            icon: ShieldCheck,
            note: "Awaiting review",
            tone: "blue",
          },
          {
            label: "Under review",
            value: underReview.data,
            icon: Search,
            note: "Decision in progress",
            tone: "violet",
          },
        ]
      : mode === "operations"
        ? [
            {
              label: "Plan ready",
              value: planReady.data,
              icon: ShieldCheck,
              note: "Review certification",
              tone: "violet",
            },
            {
              label: "Applying",
              value: applying.data,
              icon: CloudCog,
              note: "Terraform in progress",
              tone: "blue",
            },
            {
              label: "Failed",
              value: failed.data,
              icon: Network,
              note: "Remediation required",
              tone: "orange",
            },
            {
              label: "Active",
              value: active.data,
              icon: Check,
              note: "Operational clusters",
              tone: "green",
            },
          ]
        : [
            {
              label: "Total clusters",
              value: total.data,
              icon: Network,
              note: "Across your access scope",
              tone: "green",
            },
            {
              label: "Active",
              value: active.data,
              icon: Check,
              note: `${activeRate}% of cluster estate`,
              tone: "green",
            },
            {
              label: "Awaiting review",
              value: submitted.data,
              icon: ShieldCheck,
              note: "Architecture decision required",
              tone: "blue",
            },
            {
              label: "Draft requests",
              value: draft.data,
              icon: CloudCog,
              note: "Configuration in progress",
              tone: "violet",
            },
          ];
  const availableStatuses =
    mode === "reviews"
      ? ["SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED"]
      : mode === "operations"
        ? ["PLAN_RUNNING", "PLAN_READY", "APPLYING", "FAILED", "ACTIVE"]
        : Object.keys(statusLabels);
  const reset = () => {
    setSearch("");
    setFilters({
      page: 0,
      pageSize: 20,
      status: initialStatusByMode[mode],
    });
  };
  const filter = (values: Partial<ClusterFilters>) =>
    setFilters((old) => ({ ...old, ...values, page: 0 }));
  const runAction = (cluster: Cluster, action: ClusterAction) => {
    const operationCode = directOperations[action.code];
    if (!operationCode || !action.enabled) return;
    const reason =
      operationCode === "delete"
        ? window
            .prompt("Provide the required reason for deleting this cluster:")
            ?.trim()
        : clusterActionLabel(action);
    if (!reason) return;
    if (action.confirmation && !window.confirm(action.confirmation)) return;
    setActionError(undefined);
    operation.mutate({
      cluster,
      action: operationCode,
      reason,
    });
  };
  return (
    <div
      className={`cluster-ui cluster-directory-page cluster-directory-${mode}`}
    >
      <PageHeading
        title={
          mode === "reviews"
            ? "Cluster Reviews"
            : mode === "operations"
              ? "Cluster Operations"
              : "Cluster Directory"
        }
        description={
          mode === "reviews"
            ? "Review submitted cluster requests and record independent architecture decisions."
            : mode === "operations"
              ? "Monitor Terraform planning, certified plans, apply activity, failures, and active clusters."
              : "Search and manage Kubernetes clusters across customers, approved environments, and governed lifecycle states."
        }
        action={
          <div className="cluster-heading-actions">
            <Button
              variant="secondary"
              disabled={query.isFetching}
              onClick={() => {
                void queryClient.invalidateQueries({ queryKey: ["clusters"] });
                void queryClient.invalidateQueries({
                  queryKey: ["cluster-count"],
                });
              }}
            >
              <RefreshCw size={17} />
              Refresh
            </Button>
            {mode === "directory" &&
              hasPermission(identity, "cluster.create") && (
                <Link className="button button-primary" href="/clusters/new">
                  <Plus size={18} />
                  New Cluster Setup
                </Link>
              )}
          </div>
        }
      />
      {actionError !== undefined && <ErrorNotice error={actionError} />}
      {mode === "directory" ? (
        <ClusterMetrics
          total={total.data}
          active={active.data}
          draft={draft.data}
          submitted={submitted.data}
          review={underReview.data}
          failed={failed.data}
          planReady={planReady.data}
          applying={applying.data}
          provisioningError={[planReady, applying, failed].some(
            (q) => q.isError,
          )}
          error={[total, active, draft, submitted, underReview, failed].some(
            (q) => q.isError,
          )}
          onFilter={(status) => filter({ status })}
        />
      ) : (
        <div className="cluster-directory-metrics">
          {metrics.map((metric) => (
            <div
              className={`cluster-directory-metric cluster-directory-metric-${metric.tone}`}
              key={metric.label}
            >
              <span className="cluster-directory-metric-icon">
                <metric.icon size={20} aria-hidden="true" />
              </span>
              <div>
                <span>{metric.label}</span>
                <strong>{metric.value ?? "—"}</strong>
                <meter
                  min={0}
                  max={Math.max(1, ...metrics.map((item) => item.value ?? 0))}
                  value={metric.value ?? 0}
                  aria-label={`${metric.label} request count`}
                />
                <small>{metric.note}</small>
              </div>
            </div>
          ))}
        </div>
      )}
      <section className="panel cluster-directory-panel">
        <div className="list-heading">
          <div>
            <h2>
              {mode === "reviews"
                ? "Cluster review queue"
                : mode === "operations"
                  ? "Cluster execution queue"
                  : "Cluster setup requests"}
            </h2>
            <p className="muted">
              {mode === "reviews"
                ? "Submitted requests are shown first. Use the status filter to inspect requests already under review."
                : mode === "operations"
                  ? "Planning requests are shown first. Use the status filter to inspect ready, applying, failed, or active requests."
                  : "Requests pinned to an approved environment baseline."}
            </p>
          </div>
          <div className="cluster-directory-panel-meta">
            <span className="cluster-directory-live">
              <i />
              Request inventory
            </span>
            {query.data && (
              <strong>
                {query.data.pagination.totalElements} matching{" "}
                {query.data.pagination.totalElements === 1
                  ? "cluster"
                  : "clusters"}
              </strong>
            )}
          </div>
        </div>
        <div className="filter-bar cluster-directory-filterbar">
          <span className="cluster-filter-icon" aria-hidden="true">
            <Filter size={18} />
          </span>
          <label className="search-field">
            <Search size={18} aria-hidden="true" />
            <span className="sr-only">Search by cluster name or ID</span>
            <input
              value={search}
              maxLength={255}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search by cluster name or ID"
              type="search"
            />
          </label>
          <label className="filter-field">
            <span className="sr-only">Filter by status</span>
            <select
              aria-label="Filter by status"
              value={filters.status ?? ""}
              onChange={(event) =>
                filter({ status: event.target.value || undefined })
              }
            >
              {mode === "directory" && <option value="">All statuses</option>}
              {availableStatuses.map((value) => (
                <option key={value} value={value}>
                  {statusLabels[value]}
                </option>
              ))}
            </select>
          </label>
          <div
            className="cluster-view-toggle"
            role="group"
            aria-label="Cluster display"
          >
            <button
              type="button"
              aria-pressed={view === "list"}
              className={view === "list" ? "selected" : ""}
              onClick={() => setView("list")}
            >
              List view
            </button>
            <button
              type="button"
              aria-pressed={view === "board"}
              className={view === "board" ? "selected" : ""}
              onClick={() => setView("board")}
            >
              Board view
            </button>
          </div>
          {(filters.status || search) && (
            <Button variant="ghost" onClick={reset}>
              <RefreshCw size={16} />
              Reset
            </Button>
          )}
        </div>
        {query.isPending ? (
          <Loading label="Loading cluster setup requests…" />
        ) : query.isError ? (
          <div className="panel-padding">
            <ErrorNotice error={query.error} onRetry={() => query.refetch()} />
          </div>
        ) : query.data.items.length === 0 ? (
          <EmptyState
            icon={<Network size={28} />}
            title={
              mode === "reviews"
                ? "No cluster requests in this review state"
                : mode === "operations"
                  ? "No cluster executions in this state"
                  : filters.status || search
                    ? "No matching cluster setup requests"
                    : "No cluster setup requests yet"
            }
            action={
              filters.status || search ? (
                <Button variant="secondary" onClick={reset}>
                  Clear filters
                </Button>
              ) : mode === "directory" &&
                hasPermission(identity, "cluster.create") ? (
                <Link className="button button-primary" href="/clusters/new">
                  New Cluster Setup
                </Link>
              ) : undefined
            }
          >
            {filters.status || search
              ? mode === "directory"
                ? "Try another name, ID, or status."
                : "Choose another status or return when new work enters this queue."
              : "Create a cluster setup request against an approved environment."}
          </EmptyState>
        ) : (
          <>
            {view === "board" ? (
              <div
                className="cluster-board"
                aria-label="Cluster lifecycle board"
              >
                <p className="cluster-board-note">
                  Board shows requests on this page. Use filters and pagination
                  to view more.
                </p>
                {availableStatuses
                  .filter((status) =>
                    query.data.items.some((row) => row.status === status),
                  )
                  .map((status) => (
                    <section className="cluster-board-column" key={status}>
                      <h3>
                        {clusterStatusLabel(status)}{" "}
                        <small>
                          {
                            query.data.items.filter(
                              (row) => row.status === status,
                            ).length
                          }{" "}
                          on this page
                        </small>
                      </h3>
                      {query.data.items
                        .filter((row) => row.status === status)
                        .map((row) => (
                          <article
                            className="cluster-board-card"
                            key={row.clusterId}
                          >
                            <div className="cluster-card-heading">
                              <Link href={`/clusters/${row.clusterId}`}>
                                <strong>{row.clusterName}</strong>
                              </Link>
                              <ClusterActionMenu
                                cluster={row}
                                busy={
                                  operation.isPending &&
                                  operation.variables?.cluster.clusterId ===
                                    row.clusterId
                                }
                                onAction={runAction}
                              />
                            </div>
                            <small>{row.clusterId}</small>
                            <Link href={`/environments/${row.environmentId}`}>
                              {row.environmentName || row.environmentId} ·
                              approved v{row.environmentApprovedVersion}
                            </Link>
                            <Link href={`/customers/${row.customerId}`}>
                              {row.customerName || row.customerId}
                            </Link>
                            <div className="cluster-cloud">
                              <ProviderBadges codes={["AWS"]} compact />
                              <span>EKS</span>
                            </div>
                            <small>Updated {formatDate(row.updatedAt)}</small>
                            <Link
                              className="cluster-open-link"
                              href={`/clusters/${row.clusterId}`}
                            >
                              Open cluster →
                            </Link>
                          </article>
                        ))}
                    </section>
                  ))}
              </div>
            ) : (
              <div className="table-scroll">
                <table className="customer-table cluster-directory-table">
                  <caption className="sr-only">
                    Cluster setup requests matching the current filters
                  </caption>
                  <thead>
                    <tr>
                      <th>Cluster</th>
                      <th>Environment</th>
                      <th>Customer</th>
                      <th>Platform</th>
                      <th>Status</th>
                      <th>Updated</th>
                      <th>
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {query.data.items.map((row) => (
                      <tr key={row.clusterId}>
                        <td>
                          <div className="cluster-directory-primary-cell">
                            <span className="cluster-directory-cluster-icon">
                              <Network size={18} aria-hidden="true" />
                            </span>
                            <span>
                              <Link href={"/clusters/" + row.clusterId}>
                                <strong>{row.clusterName}</strong>
                              </Link>
                              <small>{row.clusterId}</small>
                            </span>
                          </div>
                        </td>
                        <td>
                          <span className="cluster-directory-related-cell">
                            <Layers3 size={16} aria-hidden="true" />
                            <span>
                              <strong>
                                {row.environmentName || row.environmentId}
                              </strong>
                              <small>
                                Approved baseline v
                                {row.environmentApprovedVersion}
                              </small>
                            </span>
                          </span>
                        </td>
                        <td>
                          <span className="cluster-directory-related-cell">
                            <Building2 size={16} aria-hidden="true" />
                            <span>
                              <strong>
                                {row.customerName || row.customerId}
                              </strong>
                              <small>Customer estate</small>
                            </span>
                          </span>
                        </td>
                        <td>
                          <span className="cluster-platform-badge">
                            <ProviderBadges codes={["AWS"]} compact />
                            <span>
                              <strong>EKS</strong>
                              <small>Managed Kubernetes</small>
                            </span>
                          </span>
                        </td>
                        <td>
                          <span className="cluster-directory-status-cell">
                            <span
                              className={
                                "status-badge status-" +
                                row.status.toLowerCase()
                              }
                            >
                              {clusterStatusLabel(row.status)}
                            </span>
                            <small>
                              {clusterStatusDescriptions[row.status] ??
                                "Governed cluster lifecycle"}
                            </small>
                          </span>
                        </td>
                        <td>
                          <span className="cluster-directory-updated">
                            <Clock3 size={15} aria-hidden="true" />
                            {formatDate(row.updatedAt)}
                          </span>
                        </td>
                        <td className="cluster-actions-cell">
                          <ClusterActionMenu
                            cluster={row}
                            busy={
                              operation.isPending &&
                              operation.variables?.cluster.clusterId ===
                                row.clusterId
                            }
                            onAction={runAction}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="list-footer">
              <Pagination
                {...query.data.pagination}
                onChange={(page) => setFilters((old) => ({ ...old, page }))}
                disabled={query.isFetching}
              />
            </div>
          </>
        )}
      </section>
    </div>
  );
}

const defaultNodeGroup = (
  index = 0,
  clusterName = "",
): ClusterNodeGroupInput => ({
  name: recommendedNodeGroupName(clusterName, index),
  purpose: index === 0 ? "SYSTEM" : "APPLICATION",
  instanceTypes: [],
  capacityType: "ON_DEMAND",
  minSize: 1,
  desiredSize: 1,
  maxSize: 2,
  diskSizeGiB: 50,
});

const defaults: ClusterInput = {
  environmentId: "",
  environmentApprovedVersion: 0,
  blueprintName: "",
  clusterName: "",
  kubernetesVersion: "",
  endpointAccess: "PRIVATE",
  nodeGroups: [defaultNodeGroup()],
  provisioningRoleArn: "",
  externalIdSecretArn: "",
  tags: {},
  description: "",
  githubOrganization: "",
};

function ClusterSetupSection({
  id,
  title,
  description,
  icon,
  open,
  onToggle,
  children,
  protectedPool = false,
}: {
  id: string;
  title: string;
  description: string;
  icon: ReactNode;
  open: boolean;
  onToggle: (open: boolean) => void;
  children: ReactNode;
  protectedPool?: boolean;
}) {
  return (
    <details
      id={id}
      className={setupStyles.section}
      open={open}
      onToggle={(event) => onToggle(event.currentTarget.open)}
    >
      <summary>
        <span className={setupStyles.sectionIcon}>{icon}</span>
        <span className={setupStyles.sectionHeading}>
          <strong>{title}</strong>
          <small>{description}</small>
        </span>
        {protectedPool && (
          <span className={setupStyles.protected}>
            <ShieldCheck size={13} />
            SYSTEM · Protected
          </span>
        )}
        <ChevronDown size={16} className={setupStyles.chevron} />
      </summary>
      <div className={setupStyles.sectionBody}>{children}</div>
    </details>
  );
}

export function NewClusterPage() {
  const router = useRouter();
  const [value, setValue] = useState(defaults);
  const [customerId, setCustomerId] = useState("");
  const [customerSearch, setCustomerSearch] = useState("");
  const [error, setError] = useState<unknown>();
  const [saving, setSaving] = useState(false);
  const [currentSection, setCurrentSection] = useState(
    "cluster-approved-baseline",
  );
  const [expanded, setExpanded] = useState<Record<string, boolean>>({
    "cluster-configuration": true,
  });
  const sectionState = (id: string, open: boolean) => {
    setExpanded((previous) =>
      previous[id] === open ? previous : { ...previous, [id]: open },
    );
    if (open) setCurrentSection(id);
  };
  const revealInvalidFields = (form: HTMLFormElement | null) => {
    if (!form) return;
    const ids: Record<string, boolean> = {};
    form.querySelectorAll(":invalid").forEach((field) => {
      const section = field.closest("details");
      if (section) {
        section.open = true;
        ids[section.id] = true;
      }
    });
    setExpanded((previous) => ({ ...previous, ...ids }));
  };
  const customers = useQuery({
    queryKey: ["active-customers-for-cluster-setup", customerSearch],
    queryFn: () =>
      customersService.list({
        page: 0,
        pageSize: 100,
        sort: "name,asc",
        status: "ACTIVE",
        search: customerSearch || undefined,
      }),
    staleTime: 0,
    refetchOnMount: "always",
    retry: false,
  });
  const envs = useQuery({
    queryKey: ["active-eks-environments", customerId],
    queryFn: () =>
      environments.list({
        page: 0,
        pageSize: 100,
        sort: "environmentName,asc",
        approvedStatus: "ACTIVE",
        cloudProvider: "AWS",
        customerId,
      }),
    enabled: Boolean(customerId),
    staleTime: 0,
    refetchOnMount: "always",
    retry: false,
  });
  const selectedEnvironment = useQuery({
    queryKey: [
      "cluster-platform-environment-approved-version",
      value.environmentId,
      value.environmentApprovedVersion,
    ],
    queryFn: () =>
      environments.version(
        value.environmentId,
        value.environmentApprovedVersion,
      ),
    enabled: Boolean(value.environmentId && value.environmentApprovedVersion),
    staleTime: 60000,
    retry: false,
  });
  const liveProvisioningOptions = useQuery({
    queryKey: ["cluster-provisioning-options", value.environmentId],
    queryFn: () => environments.provisioningOptions(value.environmentId),
    enabled: Boolean(value.environmentId),
    staleTime: 60000,
    retry: false,
  });
  const baseline = objectValue(selectedEnvironment.data?.configuration);
  const account = objectValue(baseline.account);
  const location = objectValue(baseline.location);
  const network = objectValue(baseline.network);
  const vpc = objectValue(network.vpc);
  const extensions = objectValue(baseline.extensions);
  const discovery = objectValue(extensions.discovery);
  const contract = objectValue(extensions.provisioningContract);
  const approvedEbsCsi = objectValue(contract.ebsCsi);
  const canEnableEbsCsi = [
    approvedEbsCsi.addonVersion,
    approvedEbsCsi.podIdentityAgentVersion,
    approvedEbsCsi.controllerRoleArn,
  ].every((setting) => typeof setting === "string" && setting.trim());
  const clusterSubnets = Array.isArray(network.clusterSubnets)
    ? network.clusterSubnets
    : [];
  const nodeSubnets = Array.isArray(network.nodeSubnets)
    ? network.nodeSubnets
    : [];
  const approvedBlueprints = arrayValue(baseline.clusters);
  const approvedDefaultBlueprint =
    approvedBlueprints.find(
      (item) =>
        item.isDefault === true ||
        textValue(item.name, "").toLowerCase() === "default",
    ) || (approvedBlueprints.length === 1 ? approvedBlueprints[0] : undefined);
  const resolvedBlueprint = approvedDefaultBlueprint || {
    name: "environment-default",
    displayName: "Approved environment defaults",
    endpointAccess: "PRIVATE",
  };
  const legacyBlueprint =
    approvedBlueprints.find(
      (item) => textValue(item.name, "") === value.blueprintName,
    ) || approvedDefaultBlueprint;
  const legacyProvisioning = objectValue(legacyBlueprint?.provisioning);
  const blueprintKubernetesVersion =
    typeof legacyBlueprint?.kubernetesVersion === "string"
      ? legacyBlueprint.kubernetesVersion
      : "";
  const kubernetesVersions = Array.from(
    new Set([
      ...(Array.isArray(contract.kubernetesVersions)
        ? supportedEksVersions(contract.kubernetesVersions)
        : []),
      ...(blueprintKubernetesVersion ? [blueprintKubernetesVersion] : []),
    ]),
  ).sort((left, right) =>
    right.localeCompare(left, undefined, { numeric: true }),
  );
  const approvedEndpointAccess =
    textValue(legacyBlueprint?.endpointAccess, "PRIVATE") ===
    "PUBLIC_AND_PRIVATE"
      ? ["PRIVATE", "PUBLIC_AND_PRIVATE"]
      : ["PRIVATE"];
  const approvedInstanceTypes = Array.isArray(contract.instanceTypes)
    ? contract.instanceTypes
        .map((item) =>
          typeof item === "string" ? item : objectValue(item).instanceType,
        )
        .filter((item): item is string => typeof item === "string")
    : arrayValue(legacyBlueprint?.nodeGroups)
        .flatMap((group) =>
          Array.isArray(group.instanceTypes) ? group.instanceTypes : [],
        )
        .filter((item): item is string => typeof item === "string");
  const eligibility = liveProvisioningOptions.data?.capacityEligibility;
  const exactEligibility = Boolean(
    eligibility &&
    liveProvisioningOptions.data?.environmentApprovedVersion ===
      value.environmentApprovedVersion,
  );
  const instanceTypes = exactEligibility
    ? approvedInstanceTypes.filter((type) =>
        eligibility?.eligibleInstanceTypes.includes(type),
      )
    : eligibility
      ? []
      : approvedInstanceTypes;
  const invalidCapacity = Boolean(
    eligibility &&
    (!exactEligibility ||
      value.nodeGroups.some(
        (group) =>
          !group.instanceTypes.length ||
          group.instanceTypes.some((type) => !instanceTypes.includes(type)),
      )),
  );
  const provisioningRoles = Array.isArray(contract.provisioningRoles)
    ? arrayValue(contract.provisioningRoles)
    : legacyProvisioning.roleArn
      ? [
          {
            roleArn: legacyProvisioning.roleArn,
            roleName: "NaviganProvisioningRole",
          },
        ]
      : [];
  const provisioningSecrets = approvedProvisioningSecrets(
    liveProvisioningOptions.data?.provisioningSecrets,
    contract.provisioningSecrets,
    discovery.provisioningSecrets,
    baseline.provisioningSecrets,
    legacyProvisioning.externalIdSecretArn
      ? [
          {
            arn: legacyProvisioning.externalIdSecretArn,
            name: "Provisioning external ID",
          },
        ]
      : [],
  );
  useEffect(() => {
    if (
      !selectedEnvironment.data ||
      value.blueprintName ||
      (approvedBlueprints.length > 1 && !approvedDefaultBlueprint)
    )
      return;
    const blueprint = resolvedBlueprint;
    const systemGroup = arrayValue(blueprint.nodeGroups)[0];
    setValue((current) => ({
      ...current,
      blueprintName: textValue(blueprint.name),
      kubernetesVersion:
        textValue(blueprint.kubernetesVersion, "") ||
        kubernetesVersions[0] ||
        "",
      endpointAccess:
        textValue(blueprint.endpointAccess, "PRIVATE") === "PUBLIC_AND_PRIVATE"
          ? "PUBLIC_AND_PRIVATE"
          : "PRIVATE",
      nodeGroups: systemGroup
        ? [
            {
              name: textValue(systemGroup.name, "system-ng"),
              purpose: "SYSTEM",
              instanceTypes: Array.isArray(systemGroup.instanceTypes)
                ? systemGroup.instanceTypes.filter(
                    (item): item is string => typeof item === "string",
                  )
                : [],
              capacityType: "ON_DEMAND",
              minSize: Number(systemGroup.minSize ?? 2),
              desiredSize: Number(systemGroup.desiredSize ?? 2),
              maxSize: Number(systemGroup.maxSize ?? 4),
              diskSizeGiB: Number(systemGroup.diskSizeGiB ?? 50),
            },
          ]
        : [
            {
              ...defaultNodeGroup(0, current.clusterName),
              minSize: 2,
              desiredSize: 2,
              maxSize: 4,
            },
          ],
    }));
  }, [selectedEnvironment.data, value.blueprintName]);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (invalidCapacity) {
      setError(
        new ApiError(
          "Choose an eligible instance type from the current approved environment.",
          422,
          "INSTANCE_TYPE_NOT_ELIGIBLE",
        ),
      );
      return;
    }
    setSaving(true);
    setError(undefined);
    try {
      const created = await clusters.create({
        ...value,
        enableEbsCsi: canEnableEbsCsi && value.enableEbsCsi ? true : undefined,
        description: value.description?.trim() || undefined,
      });
      router.push("/clusters/" + created.clusterId);
    } catch (caught) {
      setError(caught);
    } finally {
      setSaving(false);
    }
  };
  return (
    <div
      className={`cluster-ui cluster-setup-workspace ${setupStyles.workspace}`}
    >
      <PageHeading
        title="New Cluster Setup"
        description="Select an approved environment baseline, then define the Kubernetes control plane, worker capacity, scaling, storage and provisioning access for this cluster request."
      />
      {customers.error && (
        <ErrorNotice
          error={customers.error}
          onRetry={() => customers.refetch()}
        />
      )}
      {envs.error && (
        <ErrorNotice error={envs.error} onRetry={() => envs.refetch()} />
      )}
      {Boolean(error) && <ErrorNotice error={error} />}
      {error instanceof ApiError && Array.isArray(error.details?.fields) && (
        <ul className="notice notice-error cluster-validation-fields">
          {(
            error.details.fields as {
              field?: string;
              message?: string;
            }[]
          ).map((item, index) => (
            <li key={`${item.field}-${index}`}>
              <strong>{item.field || "Request"}:</strong>{" "}
              {item.message || "Invalid value"}
            </li>
          ))}
        </ul>
      )}
      <nav
        className="cluster-setup-section-nav"
        aria-label="Cluster setup sections"
      >
        {[
          {
            id: "cluster-approved-baseline",
            label: "Approved baseline",
            ready:
              !!value.environmentApprovedVersion &&
              !selectedEnvironment.isPending,
          },
          {
            id: "cluster-configuration",
            label: "Cluster configuration",
            ready: !!value.clusterName && !!value.kubernetesVersion,
          },
          {
            id: "cluster-system-workers",
            label: "System workers",
            ready: !value.nodeGroups.some(
              (group) =>
                !group.name ||
                !group.instanceTypes.length ||
                group.minSize > group.desiredSize ||
                group.desiredSize > group.maxSize,
            ),
          },
          {
            id: "cluster-repository-access",
            label: "Repository & access",
            ready:
              !!value.githubOrganization &&
              !!value.provisioningRoleArn &&
              !!value.externalIdSecretArn,
          },
        ].map((step, index) => (
          <a
            key={step.id}
            href={`#${step.id}`}
            aria-current={currentSection === step.id ? "step" : undefined}
            onClick={() => {
              setCurrentSection(step.id);
              setExpanded({ [step.id]: true });
            }}
          >
            <span>{step.ready ? <Check size={14} /> : index + 1}</span>
            {step.label}
          </a>
        ))}
      </nav>
      <form
        className="cluster-setup-form"
        onSubmit={submit}
        onInvalidCapture={(event) => {
          const section = (event.target as HTMLElement).closest("details");
          if (section) {
            section.open = true;
            setExpanded((previous) =>
              previous[section.id]
                ? previous
                : { ...previous, [section.id]: true },
            );
          }
        }}
      >
        <div className="cluster-setup-layout">
          <section
            className="panel panel-padding cluster-creation-section"
            id="cluster-approved-baseline"
          >
            <h2 className={setupStyles.srOnly}>
              Approved environment baseline
            </h2>
            <div className="cluster-setup-grid">
              <label className="field cluster-field-span">
                Find customer
                <input
                  value={customerSearch}
                  onChange={(event) => setCustomerSearch(event.target.value)}
                  placeholder="Search active customers by name"
                />
              </label>
              <label className="field">
                Active customer *
                <select
                  required
                  value={customerId}
                  onChange={(event) => {
                    setCustomerId(event.target.value);
                    setValue((current) => ({
                      ...current,
                      environmentId: "",
                      environmentApprovedVersion: 0,
                      enableEbsCsi: false,
                      blueprintName: "",
                      kubernetesVersion: "",
                      nodeGroups: [defaultNodeGroup()],
                      provisioningRoleArn: "",
                      externalIdSecretArn: "",
                      githubOrganization: "",
                    }));
                  }}
                >
                  <option value="">Select ACTIVE customer</option>
                  {customers.data?.items.map((c) => (
                    <option value={c.customerId} key={c.customerId}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                Active environment *
                <select
                  required
                  disabled={!customerId || envs.isFetching}
                  value={value.environmentId}
                  onChange={(event) => {
                    const env = envs.data?.items.find(
                      (item) => item.environmentId === event.target.value,
                    );
                    setValue((current) => ({
                      ...current,
                      environmentId: event.target.value,
                      environmentApprovedVersion: env?.approvedVersion || 0,
                      enableEbsCsi: false,
                      blueprintName: "",
                      kubernetesVersion: "",
                      nodeGroups: [defaultNodeGroup()],
                      provisioningRoleArn: "",
                      externalIdSecretArn: "",
                    }));
                  }}
                >
                  <option value="">
                    {!customerId
                      ? "Select a customer first"
                      : envs.isFetching
                        ? "Loading active environments…"
                        : envs.isError
                          ? "Environment loading failed"
                          : "Select ACTIVE EKS environment"}
                  </option>
                  {envs.data?.items.map((env) => (
                    <option value={env.environmentId} key={env.environmentId}>
                      {env.environmentName} · approved v{env.approvedVersion}
                      {env.status !== "ACTIVE"
                        ? ` · revision ${env.status.toLowerCase()}`
                        : ""}
                    </option>
                  ))}
                </select>
                {customerId && (
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={envs.isFetching}
                    onClick={() => void envs.refetch()}
                  >
                    <RefreshCw size={14} />
                    <span className={setupStyles.srOnly}>
                      Reload active environments
                    </span>
                  </Button>
                )}
                {customerId &&
                  !envs.error &&
                  !envs.isPending &&
                  envs.data?.items.length === 0 && (
                    <small className="muted">
                      This customer has no active approved AWS/EKS baselines
                      yet.
                    </small>
                  )}
              </label>
              <div className={setupStyles.pinned}>
                <ShieldCheck size={18} />
                <div>
                  <strong>
                    {value.environmentApprovedVersion
                      ? `Approved baseline v${value.environmentApprovedVersion}`
                      : "Select approved baseline"}
                  </strong>
                  <small>Pinned from approved environment</small>
                </div>
              </div>
              {value.environmentId && (
                <div className="cluster-baseline-card cluster-field-span">
                  {selectedEnvironment.isPending ? (
                    <Loading label="Loading approved environment baseline…" />
                  ) : selectedEnvironment.error ? (
                    <ErrorNotice
                      error={selectedEnvironment.error}
                      onRetry={() => selectedEnvironment.refetch()}
                    />
                  ) : (
                    <>
                      <dl className="cluster-baseline-grid">
                        <div>
                          <dt>AWS account</dt>
                          <dd>{textValue(account.accountId)}</dd>
                        </div>
                        <div>
                          <dt>Region</dt>
                          <dd>{textValue(location.region)}</dd>
                        </div>
                        <div>
                          <dt>VPC</dt>
                          <dd>{textValue(vpc.vpcId)}</dd>
                        </div>
                        <div>
                          <dt>Approved subnets</dt>
                          <dd>
                            {clusterSubnets.length} cluster ·{" "}
                            {nodeSubnets.length} node
                          </dd>
                        </div>
                      </dl>
                    </>
                  )}
                </div>
              )}
            </div>
          </section>
          <div className={setupStyles.sections}>
            <ClusterSetupSection
              id="cluster-configuration"
              title="Cluster configuration"
              description={`${value.clusterName || "Name your cluster"} · Kubernetes ${value.kubernetesVersion || "not selected"} · ${value.endpointAccess === "PRIVATE" ? "Private API" : "Public and private API"}`}
              icon={<CloudCog size={20} />}
              open={!!expanded["cluster-configuration"]}
              onToggle={(open) => sectionState("cluster-configuration", open)}
            >
              <section className="panel panel-padding cluster-creation-section">
                <div className="cluster-creation-section-heading">
                  <CloudCog size={22} aria-hidden="true" />
                  <div>
                    <h2>Cluster configuration</h2>
                    <p>
                      Define this cluster using the approved environment policy.
                    </p>
                  </div>
                </div>
                <div className="cluster-setup-grid">
                  <div className="cluster-baseline-card cluster-field-span">
                    <strong>Approved cluster configuration</strong>
                    <p className="metadata">
                      Navigan automatically applies system capacity, networking
                      and security policy from approved environment revision{" "}
                      {value.environmentApprovedVersion}.
                    </p>
                    <span className="security-chip">
                      {textValue(
                        resolvedBlueprint.displayName,
                        textValue(resolvedBlueprint.name),
                      )}
                    </span>
                    {approvedBlueprints.length > 1 &&
                      !approvedDefaultBlueprint && (
                        <small className="field-error">
                          Multiple blueprints exist without an approved default.
                          Update the environment before requesting a cluster.
                        </small>
                      )}
                  </div>
                  <label className="field">
                    Cluster name *
                    <input
                      required
                      value={value.clusterName}
                      onChange={(event) => {
                        const clusterName = event.target.value;
                        setValue((current) => ({
                          ...current,
                          clusterName,
                          nodeGroups: current.nodeGroups.map((group, index) => {
                            const previousRecommendation =
                              recommendedNodeGroupName(
                                current.clusterName,
                                index,
                              );
                            return group.name === previousRecommendation
                              ? {
                                  ...group,
                                  name: recommendedNodeGroupName(
                                    clusterName,
                                    index,
                                  ),
                                }
                              : group;
                          }),
                        }));
                      }}
                    />
                  </label>
                  <label className="field">
                    Kubernetes version *
                    <select
                      required
                      disabled={
                        selectedEnvironment.isFetching ||
                        !value.blueprintName ||
                        kubernetesVersions.length === 0
                      }
                      value={value.kubernetesVersion}
                      onChange={(event) =>
                        setValue({
                          ...value,
                          kubernetesVersion: event.target.value,
                        })
                      }
                    >
                      <option value="">
                        {!value.environmentId
                          ? "Select an active environment first"
                          : selectedEnvironment.isFetching
                            ? "Loading approved Kubernetes versions…"
                            : selectedEnvironment.isError
                              ? "Approved baseline loading failed"
                              : "Select an available EKS version"}
                      </option>
                      {kubernetesVersions.map((version) => (
                        <option value={version} key={version}>
                          {version}
                        </option>
                      ))}
                    </select>
                    {value.environmentId &&
                      !selectedEnvironment.isPending &&
                      !selectedEnvironment.error &&
                      kubernetesVersions.length === 0 && (
                        <small className="field-error">
                          Approved environment v
                          {value.environmentApprovedVersion} has no supported
                          Kubernetes versions in its provisioning contract.
                          Update and approve the environment profile to make
                          versions available.
                        </small>
                      )}
                    {value.environmentId && (
                      <Button
                        type="button"
                        variant="ghost"
                        disabled={selectedEnvironment.isFetching}
                        onClick={() => void selectedEnvironment.refetch()}
                      >
                        <RefreshCw size={14} />
                        <span className={setupStyles.srOnly}>
                          Reload approved baseline
                        </span>
                      </Button>
                    )}
                  </label>
                  <div className="field">
                    <span>API endpoint policy</span>
                    <div className="cluster-baseline-card">
                      <strong>
                        {approvedEndpointAccess.includes("PUBLIC_AND_PRIVATE")
                          ? "Public and private"
                          : "Private only"}
                      </strong>
                      <small>
                        Enforced by the approved environment security policy.
                      </small>
                    </div>
                  </div>
                  <label className="field">
                    Description
                    <textarea
                      rows={3}
                      maxLength={4000}
                      value={value.description}
                      placeholder="Why is this cluster needed? Add any context for the reviewing architect."
                      onChange={(event) =>
                        setValue({ ...value, description: event.target.value })
                      }
                    />
                  </label>
                  {canEnableEbsCsi && (
                    <div className="cluster-baseline-card cluster-field-span">
                      <label>
                        <input
                          type="checkbox"
                          checked={Boolean(value.enableEbsCsi)}
                          onChange={(event) =>
                            setValue({
                              ...value,
                              enableEbsCsi: event.target.checked,
                            })
                          }
                        />{" "}
                        Enable EBS CSI storage
                      </label>
                      <p className="metadata">
                        Install the approved EBS CSI add-on and add an encrypted
                        gp3 StorageClass to the cluster’s system repository.
                      </p>
                    </div>
                  )}
                </div>
              </section>
            </ClusterSetupSection>
            <ClusterSetupSection
              id="cluster-system-workers"
              title="System workers"
              description={
                "One protected on-demand pool for the connector and platform services."
              }
              icon={<Network size={20} />}
              open={!!expanded["cluster-system-workers"]}
              onToggle={(open) => sectionState("cluster-system-workers", open)}
              protectedPool
            >
              <fieldset className="panel panel-padding cluster-creation-section blueprint-section">
                <legend>System node group</legend>
                <p className="muted">
                  Every cluster starts with one protected, on-demand worker pool
                  for the connector and mandatory platform services. Application
                  node groups are requested after cluster onboarding.
                </p>
                {value.nodeGroups.map((group, index) => (
                  <div className="cluster-blueprint-card" key={index}>
                    <div className="cluster-setup-grid">
                      <div className="field">
                        <span>Purpose</span>
                        <div className="cluster-policy-value">
                          <strong>System platform services</strong>
                          <small>
                            Defined by the approved platform baseline
                          </small>
                        </div>
                      </div>
                      <label className="field">
                        Node group name *
                        <input
                          required
                          value={group.name}
                          placeholder={recommendedNodeGroupName(
                            value.clusterName,
                            index,
                          )}
                          onChange={(event) =>
                            setValue((current) => ({
                              ...current,
                              nodeGroups: current.nodeGroups.map(
                                (item, itemIndex) =>
                                  itemIndex === index
                                    ? { ...item, name: event.target.value }
                                    : item,
                              ),
                            }))
                          }
                        />
                      </label>
                      <label className="field">
                        EC2 instance type *
                        <AccountPlanNotice plan={eligibility?.accountPlan} />
                        {eligibility && !instanceTypes.length && (
                          <p role="alert">
                            No eligible instance types in this approved
                            baseline. Recheck access, or revise the environment
                            catalogue through the normal approval workflow.
                          </p>
                        )}
                        <select
                          required
                          value={group.instanceTypes[0] || ""}
                          onChange={(event) =>
                            setValue((current) => ({
                              ...current,
                              nodeGroups: current.nodeGroups.map(
                                (item, itemIndex) =>
                                  itemIndex === index
                                    ? {
                                        ...item,
                                        instanceTypes: event.target.value
                                          ? [event.target.value]
                                          : [],
                                      }
                                    : item,
                              ),
                            }))
                          }
                        >
                          <option value="">
                            Select a regional instance type
                          </option>
                          {instanceTypes.map((instanceType) => (
                            <option value={instanceType} key={instanceType}>
                              {instanceType}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="field">
                        Capacity type *
                        <select
                          value={group.capacityType}
                          disabled
                          onChange={(event) =>
                            setValue((current) => ({
                              ...current,
                              nodeGroups: current.nodeGroups.map(
                                (item, itemIndex) =>
                                  itemIndex === index
                                    ? {
                                        ...item,
                                        capacityType: event.target.value as
                                          "ON_DEMAND" | "SPOT",
                                      }
                                    : item,
                              ),
                            }))
                          }
                        >
                          <option value="ON_DEMAND">On-demand</option>
                          <option value="SPOT">Spot</option>
                        </select>
                      </label>
                      {(
                        [
                          ["minSize", "Minimum nodes"],
                          ["desiredSize", "Desired nodes"],
                          ["maxSize", "Maximum nodes"],
                          ["diskSizeGiB", "Disk size (GiB)"],
                        ] as const
                      ).map(([key, label]) => (
                        <label className="field" key={key}>
                          {label} *
                          <input
                            required
                            type="number"
                            min={
                              key === "diskSizeGiB"
                                ? 20
                                : key === "maxSize"
                                  ? 1
                                  : 0
                            }
                            max={key === "diskSizeGiB" ? 16384 : 1000}
                            value={group[key]}
                            onChange={(event) =>
                              setValue((current) => ({
                                ...current,
                                nodeGroups: current.nodeGroups.map(
                                  (item, itemIndex) =>
                                    itemIndex === index
                                      ? {
                                          ...item,
                                          [key]: Number(event.target.value),
                                        }
                                      : item,
                                ),
                              }))
                            }
                          />
                        </label>
                      ))}
                    </div>
                    <div
                      className="cluster-worker-capacity-view"
                      aria-label={`Configured capacity for ${group.name || "system workers"}`}
                    >
                      <span>Configured scaling range</span>
                      <progress
                        max={Math.max(1, group.maxSize)}
                        value={Math.max(
                          0,
                          Math.min(group.desiredSize, group.maxSize),
                        )}
                        aria-label="Desired nodes within configured maximum"
                      />
                      <dl>
                        <div>
                          <dt>Minimum</dt>
                          <dd>{group.minSize}</dd>
                        </div>
                        <div>
                          <dt>Desired</dt>
                          <dd>{group.desiredSize}</dd>
                        </div>
                        <div>
                          <dt>Maximum</dt>
                          <dd>{group.maxSize}</dd>
                        </div>
                      </dl>
                    </div>
                  </div>
                ))}
              </fieldset>
            </ClusterSetupSection>
            <ClusterSetupSection
              id="cluster-repository-access"
              title="System repository"
              description={`${value.githubOrganization || "Select GitHub organization"} · Private system repository`}
              icon={<Github size={20} />}
              open={!!expanded["cluster-repository-access"]}
              onToggle={(open) =>
                sectionState("cluster-repository-access", open)
              }
            >
              <fieldset className="panel panel-padding cluster-creation-section blueprint-section">
                <legend>
                  <Github size={20} aria-hidden="true" />
                  System repository
                </legend>
                <p className="muted">
                  Navigan creates one private GitOps repository for this
                  cluster’s approved platform services. During review, Navigan
                  checks the GitHub connection before planning.
                </p>
                <div className="cluster-setup-grid">
                  <label className="field">
                    GitHub organization *
                    <input
                      required
                      maxLength={39}
                      pattern="[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?"
                      value={value.githubOrganization}
                      placeholder="customer-github-org"
                      onChange={(event) =>
                        setValue({
                          ...value,
                          githubOrganization: event.target.value,
                        })
                      }
                    />
                    <small>
                      Do not enter a token. An organization owner installs the
                      GitHub App using GitHub’s authorization screen.
                    </small>
                  </label>
                  <div className="cluster-baseline-card">
                    <strong>Private repository</strong>
                    <p className="metadata">
                      The repository name is derived from the customer and
                      cluster, ending in <code>-system</code>.
                    </p>
                    <span className="security-chip">
                      Short-lived GitHub App credentials
                    </span>
                  </div>
                </div>
              </fieldset>
            </ClusterSetupSection>
            <ClusterSetupSection
              id="cluster-provisioning-access"
              title="Provisioning access"
              description={
                value.provisioningRoleArn && value.externalIdSecretArn
                  ? "Approved role and registered External ID selected"
                  : "Choose the approved role and registered External ID secret"
              }
              icon={<KeyRound size={20} />}
              open={!!expanded["cluster-provisioning-access"]}
              onToggle={(open) =>
                sectionState("cluster-provisioning-access", open)
              }
            >
              <fieldset className="panel panel-padding cluster-creation-section blueprint-section">
                <legend>Provisioning access</legend>
                <div className="cluster-setup-grid">
                  <label className="field">
                    Provisioning role ARN *
                    <select
                      required
                      value={value.provisioningRoleArn}
                      onChange={(event) =>
                        setValue({
                          ...value,
                          provisioningRoleArn: event.target.value,
                        })
                      }
                    >
                      <option value="">Select an approved role</option>
                      {provisioningRoles.map((role) => (
                        <option
                          value={String(role.roleArn)}
                          key={String(role.roleArn)}
                        >
                          {String(role.roleName || role.roleArn)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    External ID secret ARN *
                    <select
                      required
                      disabled={liveProvisioningOptions.isPending}
                      value={value.externalIdSecretArn}
                      onChange={(event) =>
                        setValue({
                          ...value,
                          externalIdSecretArn: event.target.value,
                        })
                      }
                    >
                      <option value="">Select an approved secret</option>
                      {provisioningSecrets.map((secret) => (
                        <option
                          value={String(secret.arn)}
                          key={String(secret.arn)}
                        >
                          {String(secret.name || secret.arn)}
                        </option>
                      ))}
                    </select>
                    {liveProvisioningOptions.isPending && (
                      <small className="muted">
                        Loading registered provisioning secrets…
                      </small>
                    )}
                    {!liveProvisioningOptions.isPending &&
                      provisioningSecrets.length === 0 && (
                        <small className="field-error">
                          No External ID secret is registered for this customer.
                          Complete or verify the environment bootstrap first.
                        </small>
                      )}
                  </label>
                </div>
              </fieldset>
            </ClusterSetupSection>
          </div>
          <aside className="cluster-setup-sidebar">
            <section className="panel panel-padding">
              <h2>Request summary</h2>
              <div className="cluster-cloud">
                <ProviderBadges codes={["AWS"]} compact />
                <img
                  src="/logos/kubernetes.svg"
                  width="28"
                  height="28"
                  alt="Kubernetes"
                />
                <strong>Amazon EKS</strong>
              </div>
              <dl>
                {[
                  {
                    label: "Customer",
                    value:
                      customers.data?.items.find(
                        (item) => item.customerId === customerId,
                      )?.name || "Select customer",
                  },
                  {
                    label: "Environment",
                    value:
                      selectedEnvironment.data?.environmentName ||
                      "Select approved environment",
                  },
                  {
                    label: "Approved baseline",
                    value: value.environmentApprovedVersion
                      ? `Version ${value.environmentApprovedVersion}`
                      : "Not selected",
                  },
                  { label: "AWS account", value: textValue(account.accountId) },
                  { label: "Region", value: textValue(location.region) },
                  { label: "VPC", value: textValue(vpc.vpcId) },
                  {
                    label: "Cluster name",
                    value: value.clusterName || "Not named",
                  },
                  {
                    label: "Kubernetes",
                    value: value.kubernetesVersion || "Not selected",
                  },
                ].map((item) => (
                  <div key={item.label}>
                    <dt>{item.label}</dt>
                    <dd>{item.value}</dd>
                  </div>
                ))}
              </dl>
            </section>
            <section className="panel panel-padding">
              <h2>Configuration checklist</h2>
              <p className="muted">
                Required selections before draft saving. Existing validation
                still applies.
              </p>
              <ul className="cluster-setup-checklist">
                {[
                  {
                    label: "Approved environment selected",
                    ready:
                      !!value.environmentApprovedVersion &&
                      !selectedEnvironment.isPending,
                  },
                  {
                    label: "Kubernetes version selected",
                    ready: !!value.kubernetesVersion,
                  },
                  {
                    label: "Worker groups configured",
                    ready: !value.nodeGroups.some(
                      (group) =>
                        !group.name ||
                        !group.instanceTypes.length ||
                        group.minSize > group.desiredSize ||
                        group.desiredSize > group.maxSize,
                    ),
                  },
                  {
                    label: "Provisioning role selected",
                    ready: !!value.provisioningRoleArn,
                  },
                  {
                    label: "External ID secret selected",
                    ready: !!value.externalIdSecretArn,
                  },
                  {
                    label: "GitHub organization selected",
                    ready: !!value.githubOrganization,
                  },
                ].map((item) => (
                  <li
                    key={item.label}
                    className={item.ready ? "ready" : "pending"}
                  >
                    {item.ready ? <Check size={17} /> : <Clock3 size={17} />}
                    <span>{item.label}</span>
                  </li>
                ))}
              </ul>
            </section>
            <section className="panel panel-padding">
              <h2>Governed provisioning</h2>
              <p className="muted">
                Saving creates a draft request. Review, plan and provisioning
                retain their existing approval workflow.
              </p>
            </section>
          </aside>
          <div className="form-actions cluster-setup-actions">
            <div className="cluster-setup-save-copy">
              <Link href="/clusters">← Back to clusters</Link>
              <span>
                {value.clusterName || "Draft setup request"} ·{" "}
                {value.environmentApprovedVersion
                  ? `approved baseline v${value.environmentApprovedVersion}`
                  : "Select an approved environment"}
              </span>
            </div>
            <div className="cluster-setup-save-buttons">
              <Link className="button button-secondary" href="/clusters">
                Cancel
              </Link>
              <button
                className="button button-primary"
                onClick={(event) =>
                  revealInvalidFields(event.currentTarget.form)
                }
                disabled={
                  saving ||
                  invalidCapacity ||
                  !value.environmentApprovedVersion ||
                  !value.kubernetesVersion ||
                  !value.provisioningRoleArn ||
                  !value.externalIdSecretArn ||
                  !value.githubOrganization ||
                  value.nodeGroups.some(
                    (group) =>
                      !group.name ||
                      !group.instanceTypes.length ||
                      group.minSize > group.desiredSize ||
                      group.desiredSize > group.maxSize,
                  ) ||
                  selectedEnvironment.isPending
                }
              >
                {saving ? "Saving…" : "Save setup request draft"}
              </button>
            </div>
          </div>
        </div>
      </form>
    </div>
  );
}

export function ClusterAccessPage({
  initialClusterId = "",
}: {
  initialClusterId?: string;
}) {
  const { identity } = useAuth();
  const queryClient = useQueryClient();
  const canManage = hasPermission(identity, "cluster.access.manage");
  const clusterId = initialClusterId;
  const cluster = useQuery({
    queryKey: ["cluster", clusterId],
    queryFn: () => clusters.get(clusterId),
    enabled: Boolean(clusterId) && canManage,
    retry: false,
  });
  const [subjectType, setSubjectType] = useState<"USER" | "GROUP">("GROUP");
  const [selectedSubjects, setSelectedSubjects] = useState<string[]>([]);
  const [subjectSearch, setSubjectSearch] = useState("");
  const [identityPickerOpen, setIdentityPickerOpen] = useState(false);
  const [profileCode, setProfileCode] = useState("");
  const [namespace, setNamespace] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>();
  const [connectorInstallation, setConnectorInstallation] = useState<{
    connectorId: string;
    executionId: string | null;
  }>();
  const access = useQuery({
    queryKey: ["cluster-access", clusterId],
    queryFn: () => clusters.access(clusterId),
    enabled: Boolean(clusterId) && canManage,
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.assignments.some(
        (assignment) => assignment.status === "PENDING",
      )
        ? 5000
        : false,
  });
  const directory = useQuery({
    queryKey: ["cluster-access-subjects", clusterId],
    queryFn: () => clusters.accessSubjects(clusterId),
    enabled: Boolean(clusterId) && canManage,
    staleTime: 60_000,
    retry: false,
  });
  const selectedProfile = access.data?.profiles.find(
    (profile) => profile.profileCode === profileCode,
  );
  const namespaceInventory = useQuery({
    queryKey: ["cluster-access-namespaces", clusterId],
    queryFn: () => clusters.accessNamespaces(clusterId),
    enabled: Boolean(clusterId) && canManage,
    staleTime: 30_000,
    retry: false,
    refetchInterval: (query) =>
      connectorInstallation && query.state.data?.status !== "READY"
        ? 5000
        : false,
  });
  const subjects =
    subjectType === "USER"
      ? (directory.data?.users ?? [])
      : (directory.data?.groups ?? []);
  const normalizedSearch = subjectSearch.trim().toLowerCase();
  const visibleSubjects = subjects.filter((subject) =>
    [
      subject.displayName,
      subject.email,
      subject.username,
      subject.description,
      ...subject.aliases,
    ]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(normalizedSearch)),
  );
  const assignmentsBySubject = new Map(
    access.data?.assignments.map((assignment) => [
      `${assignment.subjectType}:${assignment.subjectId}`,
      assignment,
    ]),
  );
  const subjectNames = new Map(
    [...(directory.data?.users ?? []), ...(directory.data?.groups ?? [])].map(
      (subject) => [
        `${subject.type}:${subject.id}`,
        identityDisplayName(subject),
      ],
    ),
  );
  const assign = useMutation({
    mutationFn: async () => {
      if (
        !clusterId ||
        !profileCode ||
        !selectedSubjects.length ||
        !reason.trim()
      )
        return;
      for (const subjectId of selectedSubjects) {
        await clusters.assignAccess(clusterId, {
          subjectType,
          subjectId,
          profileCode,
          namespace:
            selectedProfile?.scopeType === "NAMESPACE"
              ? namespace.trim()
              : undefined,
          reason: reason.trim(),
        });
      }
    },
    onSuccess: async () => {
      setError(undefined);
      setSelectedSubjects([]);
      setReason("");
      await queryClient.invalidateQueries({
        queryKey: ["cluster-access", clusterId],
      });
    },
    onError: setError,
  });
  const revoke = useMutation({
    mutationFn: async (assignmentId: string) => {
      const revokeReason = window
        .prompt("Why should this Kubernetes access be revoked?")
        ?.trim();
      if (!revokeReason) return;
      await clusters.revokeAccess(clusterId, assignmentId, revokeReason);
    },
    onSuccess: async () =>
      queryClient.invalidateQueries({
        queryKey: ["cluster-access", clusterId],
      }),
    onError: setError,
  });
  const installConnector = useMutation({
    mutationFn: async () => {
      if (!cluster.data) return;
      const reinstalling = Boolean(namespaceInventory.data?.connectorId);
      if (
        !window.confirm(
          reinstalling
            ? "Retry the secure platform bootstrap for this cluster?"
            : "Complete the one-time secure platform bootstrap for this legacy cluster?",
        )
      )
        return;
      return clusters.installConnector(
        clusterId,
        cluster.data.version,
        reinstalling
          ? "Authorized retry of secure platform bootstrap"
          : "Legacy cluster migration to automatic platform bootstrap",
      );
    },
    onSuccess: async (value) => {
      if (!value) return;
      setError(undefined);
      setConnectorInstallation({
        connectorId: value.connectorId,
        executionId: value.executionId,
      });
      await namespaceInventory.refetch();
    },
    onError: setError,
  });
  const toggleSubject = (subjectId: string) =>
    setSelectedSubjects((current) =>
      current.includes(subjectId)
        ? current.filter((item) => item !== subjectId)
        : [...current, subjectId],
    );
  if (!canManage) {
    return (
      <ErrorNotice
        error={{
          status: 403,
          code: "PERMISSION_DENIED",
          message: "You do not have permission to manage Kubernetes access.",
        }}
      />
    );
  }
  if (!clusterId) {
    return (
      <ErrorNotice
        error={{
          status: 400,
          code: "CLUSTER_REQUIRED",
          message:
            "Open Kubernetes access from a cluster's three-dot action menu.",
        }}
      />
    );
  }
  return (
    <>
      <PageHeading
        className="cluster-access-page-heading"
        eyebrow="KUBERNETES GOVERNANCE"
        title={
          cluster.data
            ? `Authorization · ${cluster.data.clusterName}`
            : "Kubernetes Authorization"
        }
        description={
          cluster.data
            ? `${cluster.data.customerName || cluster.data.customerId} · ${
                cluster.data.environmentName || cluster.data.environmentId
              }`
            : "Grant least-privilege access to people and teams."
        }
      />
      {error && <ErrorNotice error={error} />}
      {cluster.error ? (
        <ErrorNotice error={cluster.error} onRetry={() => cluster.refetch()} />
      ) : (
        <div className="access-workspace-grid">
          <section className="panel panel-padding access-workspace">
            <div className="access-workspace-heading">
              <div className="access-step-number">1</div>
              <div>
                <h2>Choose people or teams</h2>
                <p className="muted">
                  Identities are loaded securely from the configured Cognito
                  user pool.
                </p>
              </div>
            </div>
            <div className="access-subject-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={subjectType === "GROUP"}
                className={subjectType === "GROUP" ? "selected" : ""}
                onClick={() => {
                  setSubjectType("GROUP");
                  setSelectedSubjects([]);
                  setSubjectSearch("");
                  setIdentityPickerOpen(false);
                }}
              >
                <UsersRound size={18} /> Teams
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={subjectType === "USER"}
                className={subjectType === "USER" ? "selected" : ""}
                onClick={() => {
                  setSubjectType("USER");
                  setSelectedSubjects([]);
                  setSubjectSearch("");
                  setIdentityPickerOpen(false);
                }}
              >
                <UserRound size={18} /> Individual users
              </button>
            </div>
            {directory.isPending ? (
              <Loading label="Loading identity directory…" />
            ) : directory.error ? (
              <ErrorNotice
                error={directory.error}
                onRetry={() => directory.refetch()}
              />
            ) : (
              <div className="identity-multiselect">
                <button
                  type="button"
                  className="identity-multiselect-trigger"
                  aria-haspopup="listbox"
                  aria-expanded={identityPickerOpen}
                  onClick={() => setIdentityPickerOpen((open) => !open)}
                >
                  <span>
                    <strong>
                      {selectedSubjects.length
                        ? `${selectedSubjects.length} selected`
                        : `Select ${subjectType === "USER" ? "users" : "teams"}`}
                    </strong>
                    <small>
                      Search the Cognito directory and select one or more.
                    </small>
                  </span>
                  <ChevronDown
                    size={18}
                    className={identityPickerOpen ? "rotated" : ""}
                    aria-hidden="true"
                  />
                </button>
                {identityPickerOpen && (
                  <div className="identity-multiselect-popover">
                    <label className="search-field access-subject-search">
                      <Search size={18} aria-hidden="true" />
                      <span className="sr-only">Search identities</span>
                      <input
                        autoFocus
                        type="search"
                        value={subjectSearch}
                        onChange={(event) =>
                          setSubjectSearch(event.target.value)
                        }
                        placeholder={
                          subjectType === "USER"
                            ? "Search by name, email, or username"
                            : "Search teams"
                        }
                      />
                    </label>
                    <div
                      className="access-subject-list compact"
                      role="listbox"
                      aria-multiselectable="true"
                    >
                      {visibleSubjects.map((subject) => {
                        const existing = assignmentsBySubject.has(
                          `${subject.type}:${subject.id}`,
                        );
                        const disabled = existing || subject.enabled === false;
                        const checked = selectedSubjects.includes(subject.id);
                        return (
                          <label
                            className={`access-subject-option ${
                              checked ? "selected" : ""
                            } ${disabled ? "disabled" : ""}`}
                            key={`${subject.type}:${subject.id}`}
                            role="option"
                            aria-selected={checked}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={disabled}
                              onChange={() => toggleSubject(subject.id)}
                            />
                            <span
                              className="access-subject-avatar"
                              aria-hidden="true"
                            >
                              {subject.type === "GROUP" ? (
                                <UsersRound size={17} />
                              ) : (
                                identityDisplayName(subject)
                                  .slice(0, 2)
                                  .toUpperCase()
                              )}
                            </span>
                            <span>
                              <strong>{identityDisplayName(subject)}</strong>
                              <small>
                                {subject.email ||
                                  subject.description ||
                                  subject.username ||
                                  "Cognito team"}
                              </small>
                            </span>
                            {existing && (
                              <span className="metadata">Assigned</span>
                            )}
                            {subject.enabled === false && (
                              <span className="metadata">Disabled</span>
                            )}
                          </label>
                        );
                      })}
                      {!visibleSubjects.length && (
                        <p className="identity-picker-empty">
                          No matching{" "}
                          {subjectType === "USER" ? "users" : "teams"}.
                        </p>
                      )}
                    </div>
                    <div className="identity-picker-footer">
                      <span>{selectedSubjects.length} selected</span>
                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => setIdentityPickerOpen(false)}
                      >
                        Done
                      </Button>
                    </div>
                  </div>
                )}
                {selectedSubjects.length > 0 && (
                  <div
                    className="identity-selection-chips"
                    aria-label="Selected identities"
                  >
                    {selectedSubjects.map((subjectId) => {
                      const subject = subjects.find(
                        (item) => item.id === subjectId,
                      );
                      return (
                        <button
                          type="button"
                          key={subjectId}
                          title="Remove selection"
                          onClick={() => toggleSubject(subjectId)}
                        >
                          {subject ? identityDisplayName(subject) : subjectId}
                          <span aria-hidden="true">×</span>
                        </button>
                      );
                    })}
                    <button
                      type="button"
                      className="clear"
                      onClick={() => setSelectedSubjects([])}
                    >
                      Clear
                    </button>
                  </div>
                )}
              </div>
            )}
          </section>

          <section className="panel panel-padding access-workspace access-grant-panel">
            <div className="access-workspace-heading">
              <div className="access-step-number">2</div>
              <div>
                <h2>Define their access</h2>
                <p className="muted">
                  Select an approved least-privilege profile and record the
                  purpose.
                </p>
              </div>
            </div>
            {access.isPending ? (
              <Loading label="Loading access profiles…" />
            ) : access.error ? (
              <ErrorNotice
                error={access.error}
                onRetry={() => access.refetch()}
              />
            ) : (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  assign.mutate();
                }}
              >
                <fieldset className="access-profile-options">
                  <legend>Access level</legend>
                  {access.data?.profiles.map((profile) => (
                    <label
                      key={profile.profileCode}
                      className={
                        profileCode === profile.profileCode ? "selected" : ""
                      }
                    >
                      <input
                        type="radio"
                        name="access-profile"
                        value={profile.profileCode}
                        checked={profileCode === profile.profileCode}
                        onChange={() => {
                          setProfileCode(profile.profileCode);
                          setNamespace("");
                        }}
                      />
                      <KeyRound size={19} aria-hidden="true" />
                      <span>
                        <strong>{profile.profileName}</strong>
                        <small>{profile.description}</small>
                      </span>
                    </label>
                  ))}
                </fieldset>
                {selectedProfile?.scopeType === "NAMESPACE" && (
                  <label className="field">
                    Kubernetes namespace
                    {namespaceInventory.isPending ? (
                      <div className="namespace-inventory-state">
                        <Loading label="Loading cluster namespaces…" />
                      </div>
                    ) : namespaceInventory.error ? (
                      <div className="namespace-inventory-state warning">
                        <strong>Namespace inventory could not be loaded</strong>
                        <span>
                          Retry after confirming the Dev API is available.
                        </span>
                        <Button
                          type="button"
                          variant="secondary"
                          onClick={() => namespaceInventory.refetch()}
                        >
                          Try again
                        </Button>
                      </div>
                    ) : namespaceInventory.data?.status !== "READY" ? (
                      <div className="namespace-inventory-state">
                        {connectorInstallation ? (
                          <>
                            <strong>
                              {connectorInstallation.executionId
                                ? "Connector installation started"
                                : "Installer launch not yet verified"}
                            </strong>
                            <span>
                              {connectorInstallation.executionId
                                ? "Navigan is installing the connector through the customer-side private installer."
                                : "AWS may have accepted the installation. Check the recorded attempt in ECS; do not restart it."}
                            </span>
                            <dl className="connector-credentials">
                              <div>
                                <dt>Connector ID</dt>
                                <dd>{connectorInstallation.connectorId}</dd>
                              </div>
                              <div>
                                <dt>Operation</dt>
                                <dd>
                                  {connectorInstallation.executionId ||
                                    "Launch unverified"}
                                </dd>
                              </div>
                            </dl>
                          </>
                        ) : (
                          <>
                            <strong>
                              {namespaceInventory.data?.connectorId
                                ? "Platform bootstrap is in progress"
                                : cluster.data?.status === "ACTIVE"
                                  ? "Legacy cluster requires platform bootstrap"
                                  : "Waiting for automatic platform bootstrap"}
                            </strong>
                            <span>
                              {cluster.data?.status === "ACTIVE"
                                ? "Complete the one-time migration so this existing cluster can report namespaces and platform health."
                                : "Navigan installs the secure connector automatically after the system node group becomes ready."}
                            </span>
                            {(cluster.data?.status === "ACTIVE" ||
                              cluster.data?.status === "BOOTSTRAP_FAILED") && (
                              <Button
                                type="button"
                                variant="secondary"
                                disabled={installConnector.isPending}
                                onClick={() => installConnector.mutate()}
                              >
                                {installConnector.isPending
                                  ? "Starting bootstrap…"
                                  : namespaceInventory.data?.connectorId
                                    ? "Update cluster connector"
                                    : "Complete platform bootstrap"}
                              </Button>
                            )}
                          </>
                        )}
                      </div>
                    ) : (
                      <>
                        <select
                          required
                          value={namespace}
                          onChange={(event) => setNamespace(event.target.value)}
                        >
                          <option value="">Select a namespace</option>
                          {namespaceInventory.data.namespaces
                            .filter((item) => !item.isSystem)
                            .map((item) => (
                              <option
                                key={item.namespace}
                                value={item.namespace}
                              >
                                {item.namespace}
                              </option>
                            ))}
                        </select>
                        <small>
                          Verified from this cluster. System namespaces are
                          hidden.
                        </small>
                      </>
                    )}
                  </label>
                )}
                <label className="field">
                  Business justification
                  <textarea
                    required
                    minLength={3}
                    maxLength={2000}
                    rows={4}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                    placeholder="Explain why this access is needed and what work it supports."
                  />
                </label>
                <div className="access-grant-summary">
                  <strong>Assignment summary</strong>
                  <span>
                    {selectedSubjects.length || "No"}{" "}
                    {subjectType === "USER" ? "user(s)" : "team(s)"} selected
                  </span>
                  <span>
                    {selectedProfile?.profileName || "No access level selected"}
                  </span>
                  <span>
                    {selectedProfile?.scopeType === "NAMESPACE"
                      ? namespace
                        ? `Namespace: ${namespace}`
                        : "Namespace required"
                      : selectedProfile
                        ? "Entire cluster"
                        : ""}
                  </span>
                </div>
                <Button
                  disabled={
                    assign.isPending ||
                    !selectedSubjects.length ||
                    !profileCode ||
                    !reason.trim() ||
                    (selectedProfile?.scopeType === "NAMESPACE" &&
                      (!namespace.trim() ||
                        namespaceInventory.data?.status !== "READY"))
                  }
                >
                  {assign.isPending
                    ? "Creating assignments…"
                    : `Grant access to ${selectedSubjects.length || 0} selected`}
                </Button>
                <p className="metadata">
                  Navigan applies the assignment automatically through the
                  existing cluster connector.
                </p>
              </form>
            )}
          </section>
        </div>
      )}

      {access.data && (
        <section className="panel panel-padding access-workspace">
          <div className="access-workspace-heading">
            <ShieldCheck size={26} aria-hidden="true" />
            <div>
              <h2>Current access</h2>
              <p className="muted">
                Review active and pending Kubernetes access for this cluster.
              </p>
            </div>
          </div>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Person or team</th>
                  <th>Access level</th>
                  <th>Scope</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {access.data.assignments.map((assignment) => (
                  <tr key={assignment.assignmentId}>
                    <td className="access-subject-cell">
                      <strong>
                        {subjectNames.get(
                          `${assignment.subjectType}:${assignment.subjectId}`,
                        ) || assignment.subjectId}
                      </strong>
                      <span className="metadata">
                        {assignment.subjectType === "USER"
                          ? "Individual user"
                          : "Team"}
                      </span>
                    </td>
                    <td>{assignment.profileName}</td>
                    <td>
                      {assignment.scopeType === "NAMESPACE"
                        ? `Namespace: ${assignment.namespace}`
                        : "Entire cluster"}
                    </td>
                    <td>
                      <span
                        className={`status-badge status-${assignment.status.toLowerCase()}`}
                        title={
                          assignment.status === "PENDING"
                            ? "Navigan is applying this assignment automatically through the cluster connector."
                            : undefined
                        }
                      >
                        {assignment.status === "PENDING"
                          ? "Applying"
                          : assignment.status === "ACTIVE"
                            ? "Enabled"
                            : assignment.status.toLowerCase()}
                      </span>
                    </td>
                    <td>
                      <Button
                        variant="danger"
                        disabled={revoke.isPending}
                        onClick={() => revoke.mutate(assignment.assignmentId)}
                      >
                        Revoke
                      </Button>
                    </td>
                  </tr>
                ))}
                {!access.data.assignments.length && (
                  <tr>
                    <td colSpan={5}>No Kubernetes access has been assigned.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}

function InstallerAccess({ id, version }: { id: string; version: number }) {
  const check = useMutation({
    mutationFn: () => clusters.bootstrapAccess(id),
    retry: false,
  });
  const result = check.data;
  const labels = {
    VERIFIED: "Verified",
    DENIED: "Denied",
    UNVERIFIED: "Unverified",
  };
  return (
    <section
      className="panel panel-padding cluster-tab-panel cluster-tab-operations"
      aria-label="Installer role access"
    >
      <h2>Installer role access</h2>
      <p>
        Check the restart and status roles without launching the installer.
        Automatic access is recorded during planning.
      </p>
      <Button
        type="button"
        variant="secondary"
        disabled={check.isPending}
        onClick={() => check.mutate()}
      >
        {check.isPending ? "Checking access…" : "Recheck access"}
      </Button>
      <div aria-live="polite">
        {check.isError && <ErrorNotice error={check.error} />}
        {result &&
          (result.clusterId !== id || result.version !== version ? (
            <p>The cluster changed. Refresh and check again.</p>
          ) : (
            <>
              <p>Automatic at plan time · {labels[result.automaticAtPlan]}</p>
              <p>
                Manual restart · {labels[result.manual]} · Status polling ·{" "}
                {labels[result.status]}
              </p>
              <p>
                Checked {new Date(result.checkedAt).toLocaleString()}. This
                verifies role assumption only.
              </p>
              {(result.manual !== "VERIFIED" ||
                result.status !== "VERIFIED") && (
                <p>
                  Review the AWS account in Environments with the customer
                  administrator. Verify both installer principals and the
                  provisioning External ID before retrying.
                </p>
              )}
            </>
          ))}
      </div>
    </section>
  );
}

export function ClusterRequestPage({ id }: { id: string }) {
  const { identity } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const requestedTab = searchParams.get("tab") || "overview";
  const activeTab = [
    "overview",
    "compute",
    "access",
    "operations",
    "audit",
  ].includes(requestedTab)
    ? requestedTab
    : "overview";
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["cluster", id],
    queryFn: () => clusters.get(id),
    refetchInterval: (state) =>
      [
        "PLAN_RUNNING",
        "APPLYING",
        "STOPPING",
        "STARTING",
        "DELETING",
        "BOOTSTRAPPING",
      ].includes(state.state.data?.status || "")
        ? 5000
        : false,
  });
  const platformComponents = useQuery({
    queryKey: ["cluster-platform-components", id],
    queryFn: () => clusters.platformComponents(id),
    enabled: ["BOOTSTRAPPING", "BOOTSTRAP_FAILED", "ACTIVE"].includes(
      query.data?.status || "",
    ),
    refetchInterval: (state) =>
      state.state.data?.status === "READY" ? 30_000 : 5000,
    refetchIntervalInBackground: false,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    retry: false,
  });
  const toolAccess = useQuery({
    queryKey: ["cluster-tools", id],
    queryFn: () => clusters.tools(id),
    enabled: ["ACTIVE", "READY", "RUNNING"].includes(query.data?.status || ""),
    refetchInterval: (state) =>
      state.state.data?.tunnel.status === "READY" ? 30_000 : 5000,
    refetchIntervalInBackground: false,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    retry: false,
  });
  const logs = useQuery({
    queryKey: ["cluster-execution-logs", id, query.data?.providerExecutionId],
    queryFn: () => clusters.executionLogs(id),
    enabled: Boolean(query.data?.providerExecutionId),
    refetchInterval: (state) => (state.state.data?.complete ? false : 4000),
    retry: false,
  });
  const canViewAccess = hasPermission(identity, "cluster.access.view");
  const access = useQuery({
    queryKey: ["cluster-access", id],
    queryFn: () => clusters.access(id),
    enabled: canViewAccess,
    retry: false,
  });
  const nodeGroupRequests = useQuery({
    queryKey: ["cluster-node-group-requests", id],
    queryFn: () => clusters.nodeGroupRequests(id),
    enabled: Boolean(query.data),
    refetchInterval: (state) =>
      state.state.data?.items.some((item) =>
        ["PLAN_RUNNING", "APPLYING"].includes(item.status),
      )
        ? 5000
        : false,
  });
  const trackedNodeGroupRequest = nodeGroupRequests.data?.items.find(
    (item) =>
      Boolean(item.providerExecutionId) &&
      ["PLAN_RUNNING", "PLAN_READY", "APPLYING", "ACTIVE", "FAILED"].includes(
        item.status,
      ),
  );
  const nodeGroupLogs = useQuery({
    queryKey: [
      "cluster-node-group-execution-logs",
      id,
      trackedNodeGroupRequest?.requestId,
      trackedNodeGroupRequest?.providerExecutionId,
    ],
    queryFn: () =>
      clusters.nodeGroupExecutionLogs(id, trackedNodeGroupRequest!.requestId),
    enabled: Boolean(trackedNodeGroupRequest?.providerExecutionId),
    refetchInterval: (state) => (state.state.data?.complete ? false : 4000),
    retry: false,
  });
  const nodeGroupProviderRunning =
    (nodeGroupLogs.data?.executionId ===
      trackedNodeGroupRequest?.providerExecutionId &&
      nodeGroupLogs.data?.status === "IN_PROGRESS" &&
      trackedNodeGroupRequest?.status !== "FAILED") ||
    ["PLAN_RUNNING", "APPLYING"].includes(
      trackedNodeGroupRequest?.status || "",
    );
  const nodeGroupDisplayStatus = nodeGroupProviderRunning
    ? nodeGroupLogs.data?.operation === "apply"
      ? "APPLYING"
      : "PLAN RUNNING"
    : trackedNodeGroupRequest?.status.replaceAll("_", " ");
  const nodeRun = objectValue(trackedNodeGroupRequest?.workflow?.lastExecution);
  const nodeOperation =
    (nodeGroupLogs.data?.executionId ===
      trackedNodeGroupRequest?.providerExecutionId &&
      nodeGroupLogs.data?.operation) ||
    textValue(nodeRun.mode, "");
  const nodeFailure =
    trackedNodeGroupRequest?.status === "FAILED" && !nodeGroupProviderRunning
      ? executionGuidance(
          nodeGroupLogs.data,
          trackedNodeGroupRequest.providerExecutionId,
          nodeOperation,
          true,
        )
      : null;
  const nodeWarning =
    trackedNodeGroupRequest?.status === "PLAN_READY"
      ? planWarning(
          nodeGroupLogs.data,
          trackedNodeGroupRequest.providerExecutionId,
          objectValue(trackedNodeGroupRequest.workflow?.validation)
            .warningCount,
        )
      : null;
  const nodeGroupLastEvent =
    nodeGroupLogs.data?.events[nodeGroupLogs.data.events.length - 1];
  const canViewAudit = hasPermission(identity, "cluster.audit.view");
  const auditLog = useQuery({
    queryKey: ["cluster-audit-log", id],
    queryFn: () => clusters.auditLog(id),
    enabled: canViewAudit && activeTab === "audit",
    refetchInterval: activeTab === "audit" ? 10_000 : false,
    retry: false,
  });
  const pinnedEnvironment = useQuery({
    queryKey: [
      "cluster-node-group-baseline",
      query.data?.environmentId,
      query.data?.environmentApprovedVersion,
    ],
    queryFn: () =>
      environments.version(
        query.data!.environmentId,
        query.data!.environmentApprovedVersion,
      ),
    enabled: Boolean(
      query.data?.environmentId && query.data?.environmentApprovedVersion,
    ),
    staleTime: 60_000,
  });
  const currentEnvironment = useQuery({
    queryKey: [
      "cluster-node-group-current-environment",
      query.data?.environmentId,
    ],
    queryFn: () => environments.get(query.data!.environmentId),
    enabled: Boolean(query.data?.environmentId),
    staleTime: 60_000,
  });
  const accountPlans = useQuery({
    queryKey: [
      "customer-cloud-connections",
      query.data?.customerId,
      "plan-view",
    ],
    queryFn: () => cloudConnections.list(query.data!.customerId),
    enabled: Boolean(query.data?.customerId && query.data?.platform === "EKS"),
    retry: false,
  });
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [launchingTool, setLaunchingTool] = useState<ClusterToolCode>();
  const [actionComments, setActionComments] = useState("");
  const [replacement, setReplacement] = useState({ key: "", type: "" });
  const [reviewedPlan, setReviewedPlan] = useState("");
  const [showNodeGroupForm, setShowNodeGroupForm] = useState(false);
  const [resourceCategory, setResourceCategory] = useState("All resources");
  const [resourceSearch, setResourceSearch] = useState("");
  const [resourcePage, setResourcePage] = useState(0);
  const [nodeGroupDraft, setNodeGroupDraft] = useState({
    name: "",
    instanceTypes: "",
    capacityType: "ON_DEMAND" as "ON_DEMAND" | "SPOT",
    minSize: 1,
    desiredSize: 1,
    maxSize: 3,
    diskSizeGiB: 50,
    reason: "",
  });
  if (query.isPending) return <Loading label="Loading cluster request…" />;
  if (query.error || !query.data)
    return <ErrorNotice error={query.error} onRetry={() => query.refetch()} />;
  const row = query.data;
  const canRequestNodeGroup = hasPermission(identity, "cluster.create");
  const canReviewNodeGroup = hasPermission(identity, "cluster.review");
  const canSubmitCluster = hasPermission(identity, "cluster.submit");
  const canReviewCluster = hasPermission(identity, "cluster.review");
  const canOperate = hasPermission(identity, "cluster.apply");
  const canDelete = hasPermission(identity, "cluster.decommission");
  const configuration = objectValue(row.configuration);
  const platformBaseline = objectValue(configuration.platformBaseline);
  const systemRepository = objectValue(platformBaseline.repository);
  const canApproveCluster = hasPermission(identity, "cluster.approve");
  const organization = textValue(systemRepository.organization, "").trim();
  const githubAuthorizationRequired =
    needsGitHubConnection(
      row.status,
      organization,
      textValue(systemRepository.connectionStatus, ""),
      systemRepository.ownerVerified === true,
    ) ||
    (row.status === "UNDER_REVIEW" &&
      !!organization &&
      error instanceof ApiError &&
      error.code === "GITHUB_AUTHORIZATION_REQUIRED");
  const reviewNeedsGitHub =
    githubAuthorizationRequired &&
    ["UNDER_REVIEW", "APPROVED"].includes(row.status);
  const githubAccessError =
    error instanceof ApiError &&
    [
      "GITHUB_INSTALLATION_NOT_VERIFIED",
      "GITHUB_ORGANIZATION_MISMATCH",
      "GITHUB_APP_PERMISSIONS_INSUFFICIENT",
      "GITHUB_AUTHORIZATION_REQUIRED",
      "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED",
      "GITHUB_NEW_REPOSITORY_ACCESS_FAILED",
      "GITHUB_REPOSITORY_PROVISIONING_FAILED",
      "GITHUB_REPOSITORY_CHECK_UNAVAILABLE",
      "GITHUB_APP_AUTHENTICATION_FAILED",
      "SYSTEM_REPOSITORY_MISMATCH",
      "GITHUB_REPOSITORY_NOT_PRIVATE",
    ].includes(error.code);
  const githubSettingsUrl =
    error instanceof ApiError &&
    typeof error.details?.githubSettingsUrl === "string" &&
    /^https:\/\/github\.com\/organizations\/[A-Za-z0-9-]+\/settings\/installations\/[1-9][0-9]*$/.test(
      error.details.githubSettingsUrl,
    )
      ? error.details.githubSettingsUrl
      : undefined;
  const githubReady =
    systemRepository.status === "ACTIVE" &&
    systemRepository.ownerVerified === true &&
    Boolean(systemRepository.accessVerifiedAt) &&
    !githubAccessError;
  const githubPreparationRequired =
    row.status === "UNDER_REVIEW" &&
    !!organization &&
    !reviewNeedsGitHub &&
    !githubReady;
  const nodeGroups = arrayValue(configuration.nodeGroups);
  const recordedSystemGroup = nodeGroups.find(
    (group, index) =>
      textValue(group.purpose, index === 0 ? "SYSTEM" : "APPLICATION") ===
      "SYSTEM",
  );
  const currentSystemGroupRecorded = nodeGroups.some((group) =>
    ["navigan-system-v1", recommendedNodeGroupName(row.clusterName)].includes(
      textValue(group.name, ""),
    ),
  );
  const configuredAddOns = arrayValue(
    configuration.addOns ?? configuration.addons,
  );
  const pinnedConfiguration = objectValue(
    pinnedEnvironment.data?.configuration,
  );
  const pinnedNetwork = objectValue(pinnedConfiguration.network);
  const pinnedSecurity = objectValue(pinnedConfiguration.security);
  const pinnedIam = objectValue(pinnedConfiguration.iam);
  const clusterSubnets = arrayValue(pinnedNetwork.clusterSubnets);
  const nodeSubnets = arrayValue(pinnedNetwork.nodeSubnets);
  const clusterSecurityGroups = arrayValue(
    pinnedSecurity.clusterSecurityGroups,
  );
  const nodeSecurityGroups = arrayValue(pinnedSecurity.nodeSecurityGroups);
  const pinnedExtensions = objectValue(pinnedConfiguration.extensions);
  const pinnedContract = objectValue(pinnedExtensions.provisioningContract);
  const currentConfiguration = objectValue(
    currentEnvironment.data?.configuration,
  );
  const currentExtensions = objectValue(currentConfiguration.extensions);
  const currentContract = objectValue(currentExtensions.provisioningContract);
  const pinnedBlueprint = arrayValue(pinnedConfiguration.clusters).find(
    (item) =>
      textValue(item.name, "") === textValue(configuration.blueprintName, ""),
  );
  const approvedApplicationInstanceTypes = [
    ...new Set(
      (Array.isArray(currentContract.instanceTypes)
        ? currentContract.instanceTypes.map((item) =>
            typeof item === "string" ? item : objectValue(item).instanceType,
          )
        : Array.isArray(pinnedContract.instanceTypes)
          ? pinnedContract.instanceTypes.map((item) =>
              typeof item === "string" ? item : objectValue(item).instanceType,
            )
          : arrayValue(pinnedBlueprint?.nodeGroups).flatMap((group) =>
              Array.isArray(group.instanceTypes) ? group.instanceTypes : [],
            )
      ).filter(
        (item): item is string => typeof item === "string" && Boolean(item),
      ),
    ),
  ].sort();
  const workflow = objectValue(row.workflow);
  const storageEnrollment = objectValue(workflow.ebsCsiEnrollment);
  const storageStatus = textValue(storageEnrollment.status, "");
  const storageConfiguration = objectValue(storageEnrollment.configuration);
  const storagePlanReady = storageStatus === "PLAN_READY";
  const storageProvisioned =
    row.status === "ACTIVE" && Boolean(configuration.ebsCsi);
  const storageGitOps = objectValue(workflow.ebsCsiGitOps);
  const storageReviewUrl = textValue(storageGitOps.reviewUrl, "");
  const storageManifestsPresent = storageGitOps.status === "MANIFESTS_PRESENT";
  const canManageStorage =
    canOperate && hasPermission(identity, "cluster.plan");
  const showStorageExecution = [
    "PLAN_READY",
    "PLAN_RUNNING",
    "APPLYING",
    "FAILED",
  ].includes(storageStatus);
  const storageInFlight = ["PLAN_RUNNING", "APPLYING"].includes(storageStatus);
  const storageApplyFailed =
    storageStatus === "FAILED" && storageEnrollment.applyAttempted === true;
  const platformBootstrap = objectValue(workflow.platformBootstrap);
  const bootstrapFailed = row.status === "BOOTSTRAP_FAILED";
  const installerId = textValue(platformBootstrap.executionId, "").trim();
  const roleDenied =
    bootstrapFailed &&
    !installerId &&
    platformBootstrap.failureCode === "CONNECTOR_ROLE_ACCESS_DENIED";
  const capacityExceeded =
    bootstrapFailed &&
    !installerId &&
    platformBootstrap.failureCode === "CONNECTOR_INSTALLER_CAPACITY_EXCEEDED";
  const startUnverified =
    row.status === "BOOTSTRAPPING" &&
    platformBootstrap.status === "START_UNVERIFIED";
  const stageGuidance: Record<string, string> = {
    BOOTSTRAP_EXECUTOR_START_DENIED:
      "Verify permission to launch the approved Fargate task.",
    BOOTSTRAP_CLUSTER_ACCESS_DENIED:
      "Review customer EKS access-entry and security group permissions.",
    BOOTSTRAP_SECRET_CREATE_DENIED:
      "Check Secrets Manager creation and KMS encryption permissions.",
    CONNECTOR_INSTALLER_NETWORK_NOT_CONFIGURED:
      "Configure the approved private installer subnets.",
    CONNECTOR_INSTALLER_SECURITY_GROUP_INVALID:
      "Review the installer security group in the approved VPC.",
    CONNECTOR_INSTALLER_NOT_CONFIGURED:
      "Complete the customer account installer setup.",
    BOOTSTRAP_EXECUTOR_ACCESS_DENIED:
      "Verify the customer Fargate executor role and trust.",
    BOOTSTRAP_EXECUTOR_INVALID: "Review the customer Fargate configuration.",
    BOOTSTRAP_EKS_ACCESS_FAILED:
      "Review private EKS endpoint connectivity and installer access.",
    BOOTSTRAP_SYSTEM_NODES_NOT_READY:
      "Verify the system worker nodes are ready.",
    BOOTSTRAP_SECRET_ACCESS_FAILED:
      "Check Secrets Manager endpoint connectivity, endpoint policy, IAM and KMS access.",
    BOOTSTRAP_TOOL_DOWNLOAD_FAILED:
      "Check installer access to the required tool downloads.",
    BOOTSTRAP_CHART_ACCESS_FAILED:
      "Check outbound access to the Helm chart repository.",
    BOOTSTRAP_PLATFORM_INSTALL_FAILED:
      "Review the platform Helm and GitOps installation logs.",
    BOOTSTRAP_CONNECTOR_ROLLOUT_FAILED:
      "Check connector image pull permissions, registry connectivity and pod events.",
    BOOTSTRAP_SECRET_CLEANUP_FAILED:
      "Ask the cloud administrator to verify removal of the attempt's temporary secret.",
    BOOTSTRAP_EXECUTOR_IMAGE_PULL_FAILED:
      "Check the Fargate execution role, image repository and registry network access.",
    BOOTSTRAP_EXECUTOR_INITIALIZATION_FAILED:
      "Check the task subnet, execution role and AWS service endpoints.",
    BOOTSTRAP_EXECUTOR_START_FAILED:
      "Review the stopped ECS task and its initialization status.",
  };
  const failureCode = textValue(platformBootstrap.failureCode, "");
  const stageMessage = Object.hasOwn(stageGuidance, failureCode)
    ? stageGuidance[failureCode]
    : "";
  const bootstrapNextStep = roleDenied
    ? "Ask your cloud administrator to verify cross-account access before restarting platform bootstrap."
    : capacityExceeded
      ? "Check installer capacity in the customer AWS account and region. For Fargate, verify available on-demand vCPUs and subnet IPs. For legacy CodeBuild, verify concurrent build capacity."
      : stageMessage ||
        (installerId
          ? "Ask the platform team to review the installer execution in the customer AWS account before retrying."
          : "Ask the platform team to check the bootstrap logs before retrying.");
  const missingBootstrapFact = bootstrapFailed ? "Not recorded" : "Pending";
  const connectorReported =
    platformComponents.data?.components.some(
      (component) =>
        component.componentCode === "connector" && component.status === "READY",
    ) || false;
  const pendingPlatformComponents =
    platformComponents.data?.components.filter(
      (component) => component.status !== "READY",
    ) || [];
  const componentStatus = (code: string) =>
    platformComponents.data?.components.find(
      (component) => component.componentCode === code,
    );
  const componentLabel = (code: string) => {
    const component = componentStatus(code);
    if (!component) return "Not reported";
    if (component.status === "READY") return "Healthy";
    return [component.syncStatus, component.healthStatus]
      .filter(Boolean)
      .join(" · ");
  };
  const toolByCode = (code: string) =>
    toolAccess.data?.tools.find((tool) => tool.code === code);
  const openTool = async (code: ClusterToolCode) => {
    const popup = window.open("about:blank", "_blank");
    if (!popup) {
      setError(
        new Error(
          "Your browser blocked the tool window. Allow pop-ups for Navigan and try again.",
        ),
      );
      return;
    }
    popup.opener = null;
    popup.document.title = "Opening Navigan tool…";
    popup.document.body.textContent = "Preparing your secure tool session…";
    setLaunchingTool(code);
    setError(undefined);
    try {
      const session = await clusters.createToolSession(id, code);
      const targetName = `navigan-tool-${crypto.randomUUID()}`;
      popup.name = targetName;
      const form = document.createElement("form");
      form.method = "POST";
      form.action = session.exchangeUrl;
      form.target = targetName;
      for (const [name, value] of [
        ["sessionId", session.sessionId],
        ["exchangeToken", session.exchangeToken],
      ]) {
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = name;
        input.value = value;
        form.appendChild(input);
      }
      document.body.appendChild(form);
      form.submit();
      form.remove();
    } catch (caught) {
      popup.close();
      setError(caught);
    } finally {
      setLaunchingTool(undefined);
    }
  };
  const toolLaunch = (code: ClusterToolCode, label: string) => {
    const tool = toolByCode(code);
    return tool?.launchUrl ? (
      <Button
        type="button"
        variant="secondary"
        disabled={Boolean(launchingTool)}
        onClick={() => openTool(code)}
      >
        {launchingTool === code ? `Opening ${label}…` : `Open ${label}`}
        <ExternalLink size={15} aria-hidden="true" />
      </Button>
    ) : (
      <Button
        type="button"
        variant="secondary"
        disabled
        title={
          tool?.disabledReason ||
          (toolAccess.error
            ? "Tool access status is temporarily unavailable."
            : "Checking tool access readiness.")
        }
      >
        Open {label}
      </Button>
    );
  };
  const monitoringReady = ["prometheus", "grafana"].every(
    (code) => componentStatus(code)?.status === "READY",
  );
  const runtimeInventory = platformComponents.data?.runtimeInventory;
  const runtimeResources = runtimeInventory?.resources || [];
  const runtimeMetrics = runtimeInventory?.metrics || {};
  const runtimeInventoryReady = runtimeInventory?.status === "READY";
  const telemetryReady = monitoringReady && runtimeInventoryReady;
  const resourceCategories = [
    { label: "All resources", kinds: [] },
    {
      label: "Workloads",
      kinds: ["Deployment", "StatefulSet", "DaemonSet", "Pod"],
    },
    { label: "Cluster", kinds: ["Node"] },
    { label: "Service and networking", kinds: ["Service"] },
  ];
  const selectedResourceKinds =
    resourceCategories.find((category) => category.label === resourceCategory)
      ?.kinds || [];
  const normalizedResourceSearch = resourceSearch.trim().toLowerCase();
  const filteredRuntimeResources = runtimeResources.filter(
    (resource) =>
      (!selectedResourceKinds.length ||
        selectedResourceKinds.includes(resource.kind)) &&
      (!normalizedResourceSearch ||
        [resource.name, resource.namespace, resource.kind, resource.status]
          .filter(Boolean)
          .some((value) =>
            String(value).toLowerCase().includes(normalizedResourceSearch),
          )),
  );
  const resourcePageSize = 12;
  const resourcePageCount = Math.max(
    1,
    Math.ceil(filteredRuntimeResources.length / resourcePageSize),
  );
  const visibleResourcePage = Math.min(resourcePage, resourcePageCount - 1);
  const visibleRuntimeResources = filteredRuntimeResources.slice(
    visibleResourcePage * resourcePageSize,
    (visibleResourcePage + 1) * resourcePageSize,
  );
  const nodeCount = Number(runtimeMetrics.nodeCount || 0);
  const readyNodeCount = Number(runtimeMetrics.readyNodeCount || 0);
  const podCount = Number(runtimeMetrics.podCount || 0);
  const readyPodCount = Number(runtimeMetrics.readyPodCount || 0);
  const readinessPercent = (ready: number, total: number) =>
    total > 0 ? Math.min(100, Math.round((ready / total) * 100)) : 0;
  const workloadResources = runtimeResources.filter((resource) =>
    ["Deployment", "StatefulSet", "DaemonSet", "Pod"].includes(resource.kind),
  );
  const workloadDesired = workloadResources.reduce(
    (total, resource) => total + resource.desired,
    0,
  );
  const workloadReady = workloadResources.reduce(
    (total, resource) => total + Math.min(resource.ready, resource.desired),
    0,
  );
  const resourceKindCounts = [
    "Node",
    "Deployment",
    "StatefulSet",
    "DaemonSet",
    "Pod",
    "Service",
  ]
    .map((kind) => ({
      kind,
      count: runtimeResources.filter((resource) => resource.kind === kind)
        .length,
    }))
    .filter((item) => item.count > 0);
  const largestResourceKindCount = Math.max(
    1,
    ...resourceKindCounts.map((item) => item.count),
  );
  const restartCountsByNamespace = Array.from(
    runtimeResources
      .filter((resource) => resource.kind === "Pod")
      .reduce((counts, resource) => {
        const namespace = resource.namespace || "Cluster-wide";
        counts.set(namespace, (counts.get(namespace) || 0) + resource.restarts);
        return counts;
      }, new Map<string, number>()),
  )
    .map(([namespace, restarts]) => ({ namespace, restarts }))
    .sort((left, right) => right.restarts - left.restarts)
    .slice(0, 6);
  const largestNamespaceRestartCount = Math.max(
    1,
    ...restartCountsByNamespace.map((item) => item.restarts),
  );
  const systemNodeGroupMigration = objectValue(
    configuration.systemNodeGroupMigration,
  );
  const showSystemNodeGroupMigration =
    Boolean(systemNodeGroupMigration.targetNodeGroupName) &&
    Boolean(row.providerExecutionId);
  const platformReadiness =
    row.status === "ACTIVE"
      ? "Ready"
      : row.status === "BOOTSTRAPPING"
        ? "Installing"
        : row.status === "BOOTSTRAP_FAILED"
          ? "Needs attention"
          : "Pending";
  const executionOperation =
    (logs.data?.executionId === row.providerExecutionId &&
      logs.data?.operation) ||
    textValue(objectValue(workflow.currentExecution).mode, "") ||
    textValue(objectValue(workflow.lastExecution).mode, "");
  const executionCopy: Record<
    string,
    { eyebrow: string; title: string; description: string; steps: string[] }
  > = {
    plan: {
      eyebrow: "TERRAFORM PLANNING",
      title: "Plan progress",
      description:
        "Validation, security checks and Terraform planning for this request.",
      steps: ["Request approved", "Configuration validated", "Plan generated"],
    },
    apply: {
      eyebrow: "CLUSTER PROVISIONING",
      title: "Provisioning progress",
      description:
        "Terraform and AWS progress for this cluster provisioning operation.",
      steps: ["Plan certified", "Infrastructure applying", "Cluster active"],
    },
    "storage-plan": {
      eyebrow: "EKS STORAGE",
      title: "Storage planning",
      description:
        "The plan checks the approved add-ons and rejects unrelated resource changes.",
      steps: ["Storage requested", "Add-ons checked", "Plan generated"],
    },
    "storage-apply": {
      eyebrow: "EKS STORAGE",
      title: "Storage add-on installation",
      description:
        "The runner applies the reviewed plan and verifies both add-ons in EKS.",
      steps: ["Plan certified", "Add-ons installing", "Add-ons healthy"],
    },
    stop: {
      eyebrow: "CLUSTER LIFECYCLE",
      title: "Stop operation",
      description:
        "AWS progress for scaling the cluster worker capacity to zero.",
      steps: [
        "Stop requested",
        "Node groups scaling down",
        "Worker capacity scaled to zero",
      ],
    },
    start: {
      eyebrow: "CLUSTER LIFECYCLE",
      title: "Start operation",
      description: "AWS progress for restoring the approved worker capacity.",
      steps: ["Start requested", "Node groups scaling up", "Cluster active"],
    },
    delete: {
      eyebrow: "CLUSTER LIFECYCLE",
      title: "Delete operation",
      description:
        "Terraform and AWS progress for decommissioning this cluster.",
      steps: [
        "Deletion requested",
        "Infrastructure destroying",
        "Removal confirmation pending",
      ],
    },
  };
  const executionPresentation =
    executionCopy[executionOperation] || executionCopy.apply;
  const executionTargetStatus: Record<string, string> = {
    plan: "PLAN_READY",
    apply: "ACTIVE",
    "storage-plan": "PLAN_READY",
    "storage-apply": storageStatus === "COMPLETE" ? "ACTIVE" : "",
    stop: "STOPPED",
    start: "ACTIVE",
    delete: "DELETED",
  };
  const executionReachedTarget =
    Boolean(executionOperation) &&
    row.status === executionTargetStatus[executionOperation];
  const executionFailed =
    row.status === "FAILED" ||
    (showStorageExecution &&
      executionOperation.startsWith("storage-") &&
      storageStatus === "FAILED");
  const failure = executionFailed
    ? executionGuidance(
        logs.data,
        row.providerExecutionId,
        executionOperation,
        false,
      )
    : null;
  const failedPlanning = Boolean(
    failure && row.status === "FAILED" && executionOperation === "plan",
  );
  const historicalExecution =
    Boolean(logs.data?.complete) &&
    Boolean(executionOperation) &&
    !executionReachedTarget &&
    !executionFailed;
  const showExecutionPanel = shouldShowClusterExecutionPanel({
    hasExecutionId: Boolean(row.providerExecutionId),
    historicalExecution,
    status: row.status,
  });
  const executionTitle = historicalExecution
    ? `Previous ${executionPresentation.title.toLowerCase()}`
    : executionPresentation.title;
  const validation = objectValue(workflow.validation);
  const clusterWarning =
    row.status === "PLAN_READY"
      ? planWarning(logs.data, row.providerExecutionId, validation.warningCount)
      : null;
  const securityScan = objectValue(workflow.securityScan);
  const certification = objectValue(workflow.certification);
  const planSummary = objectValue(workflow.planSummary);
  const recovery = workflow.nodeGroupRecovery
    ? objectValue(workflow.nodeGroupRecovery)
    : undefined;
  const previousRun = objectValue(workflow.lastExecution);
  const failedType =
    Array.isArray(recordedSystemGroup?.instanceTypes) &&
    recordedSystemGroup.instanceTypes.length === 1
      ? String(recordedSystemGroup.instanceTypes[0])
      : "";
  const canCorrectInitial =
    canRequestNodeGroup &&
    canSubmitCluster &&
    row.status === "FAILED" &&
    row.platform === "EKS" &&
    configuration.blueprintName === "environment-default" &&
    !!failedType &&
    nodeGroups.length === 1 &&
    previousRun.mode === "plan" &&
    previousRun.buildId === row.providerExecutionId &&
    !!workflow.approved &&
    !workflow.currentExecution &&
    !workflow.hasFailedInitialApply &&
    !workflow.nodeGroupRecovery &&
    !workflow.lastNodeGroupRecovery &&
    !workflow.ebsCsiEnrollment &&
    !configuration.systemNodeGroupMigration &&
    Object.keys(row.outputs ?? {}).length === 0;
  const canPlanRecovery =
    canOperate &&
    hasPermission(identity, "cluster.plan") &&
    row.platform === "EKS" &&
    row.terraformModuleVersion === "1.1.0" &&
    configuration.blueprintName === "environment-default" &&
    configuration.endpointAccess === "PRIVATE" &&
    nodeGroups.length === 1 &&
    recordedSystemGroup?.purpose === "SYSTEM" &&
    (recordedSystemGroup.managementMode ?? "MANAGED") === "MANAGED" &&
    recordedSystemGroup.capacityType === "ON_DEMAND" &&
    !!failedType &&
    !configuration.systemNodeGroupMigration &&
    !configuration.ebsCsi &&
    !workflow.ebsCsiEnrollment &&
    !workflow.lastNodeGroupRecovery &&
    !!workflow.approved &&
    Object.keys(row.outputs ?? {}).length === 0 &&
    (!!recovery ||
      (previousRun.buildId === row.providerExecutionId &&
        ((row.status === "FAILED" &&
          previousRun.mode === "apply" &&
          previousRun.status === "FAILED" &&
          !!row.planSha256) ||
          (previousRun.mode === "plan" &&
            workflow.hasFailedInitialApply === true))));
  const replacementOptions = [
    ...new Set(
      (Array.isArray(pinnedContract.instanceTypes)
        ? pinnedContract.instanceTypes
        : []
      )
        .map((t) => (typeof t === "string" ? t : objectValue(t).instanceType))
        .filter(
          (t): t is string =>
            typeof t === "string" &&
            t !== failedType &&
            !/\.(nano|micro)$/.test(t),
        ),
    ),
  ].sort();
  const replacementKey = JSON.stringify([
    row.clusterId,
    row.version,
    row.providerExecutionId,
  ]);
  const replacementType =
    replacement.key === replacementKey ? replacement.type : "";
  const recoveryRequested = Boolean(recovery || replacementType);
  const recoveryReady =
    canPlanRecovery &&
    replacementOptions.includes(replacementType) &&
    Boolean(actionComments.trim());
  const certificationPassed =
    !failedPlanning &&
    planCertified(
      certification,
      row.planSha256,
      row.clusterId,
      row.providerExecutionId,
      storagePlanReady,
      undefined,
      recovery,
    );
  const accessProof = objectValue(workflow.bootstrapAccess);
  const needsAccessPlan =
    row.status === "PLAN_READY" &&
    !storagePlanReady &&
    (accessProof.automatic !== "VERIFIED" ||
      accessProof.buildId !== row.providerExecutionId ||
      accessProof.planSha256 !== row.planSha256 ||
      accessProof.environmentVersion !== row.environmentApprovedVersion);
  const planIdentity = JSON.stringify([
    row.clusterId,
    row.version,
    row.planSha256,
    row.providerExecutionId,
  ]);
  const planConfirmed = certificationPassed && reviewedPlan === planIdentity;
  const checkResults = objectValue(certification.checks);
  const planAvailable = row.status !== "PLAN_RUNNING" && !failedPlanning;
  const historicalPlan =
    Boolean(row.planSha256) &&
    [
      "APPLYING",
      "ACTIVE",
      "STOPPING",
      "STOPPED",
      "STARTING",
      "DELETING",
    ].includes(row.status) &&
    !(
      storageStatus === "FAILED" &&
      storageEnrollment.failedPhase === "storage-plan"
    );
  const actions = storagePlanReady
    ? clusterLifecycleActions({
        status: row.status,
        canSubmit: false,
        canReview: canManageStorage,
        canOperate: false,
        canDelete: false,
        certificationPassed,
      }).filter((action) => action === "apply")
    : storageApplyFailed
      ? []
      : clusterLifecycleActions({
          status: row.status,
          canSubmit: canSubmitCluster,
          canReview: canReviewCluster,
          canApprove: canApproveCluster,
          githubPending: githubAuthorizationRequired,
          canOperate,
          // The failed-cluster delete API requires an architect as well as
          // decommission permission; do not expose the new action to other roles.
          canDelete:
            canDelete &&
            (row.status !== "FAILED" ||
              identity?.roles.includes("PLATFORM_ARCHITECT") === true),
          certificationPassed: certificationPassed && !needsAccessPlan,
        });
  const actionPanelTab =
    reviewNeedsGitHub ||
    ["DRAFT", "REJECTED", "SUBMITTED", "UNDER_REVIEW"].includes(row.status)
      ? "overview"
      : "operations";
  const act = async (action: (typeof actions)[number]) => {
    if (action === "plan" && recoveryRequested && !recoveryReady) return;
    if (action === "apply" && (!planConfirmed || (recovery && !canOperate)))
      return;
    if (
      action === "apply" &&
      !window.confirm(
        recovery
          ? `Replace only the failed ${recovery.group} group using ${recovery.toType}? The other eight resources must stay unchanged.`
          : "Apply the exact approved Terraform plan to the customer AWS account?",
      )
    )
      return;
    if (
      action === "stop" &&
      !window.confirm(
        "Stop this cluster's worker capacity? The EKS control plane remains active and billed.",
      )
    )
      return;
    if (
      action === "start" &&
      !window.confirm("Restore the approved worker capacity for this cluster?")
    )
      return;
    if (
      action === "delete" &&
      !window.confirm(
        "Permanently destroy this cluster through its recorded Terraform state? This cannot be undone.",
      )
    )
      return;
    const comments = actionComments.trim();
    if (["reject", "delete"].includes(action) && !comments) return;
    setBusy(true);
    setError(undefined);
    try {
      const changed = await clusters.action(
        id,
        action,
        row.version,
        comments,
        action === "plan" && recoveryReady
          ? { recoveryInstanceType: replacementType }
          : action === "apply" && recovery && row.planSha256
            ? { recoveryPlanSha256: row.planSha256 }
            : action === "apply" && storagePlanReady && row.planSha256
              ? { storagePlanSha256: row.planSha256 }
              : undefined,
      );
      setActionComments("");
      setReviewedPlan("");
      // Review and repository preparation are separate governed operations.
      // Keep the review state even if GitHub subsequently rejects preparation.
      if (
        action === "review" &&
        changed?.status === "UNDER_REVIEW" &&
        canApproveCluster &&
        organization
      ) {
        queryClient.setQueryData(["cluster", id], changed);
        try {
          const prepared = await clusters.prepareGitHubRepository(
            id,
            changed.version,
          );
          queryClient.setQueryData(["cluster", id], prepared);
        } catch (caught) {
          // The first cluster in an organization legitimately needs owner consent.
          // If the record claimed authorization, surface the live rejection too.
          if (!(
            caught instanceof ApiError &&
            caught.code === "GITHUB_AUTHORIZATION_REQUIRED" &&
            systemRepository.connectionStatus !== "ACTIVE"
          ))
            throw caught;
        }
      }
      await query.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const prepareGitHubRepository = async () => {
    setBusy(true);
    setError(undefined);
    try {
      const prepared = await clusters.prepareGitHubRepository(id, row.version);
      queryClient.setQueryData(["cluster", id], prepared);
      await query.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const changeStoragePlan = async (storageAction: "enable" | "cancel") => {
    const reason =
      storageAction === "enable"
        ? window.prompt("Why are you enabling EBS CSI on this cluster?")?.trim()
        : "";
    if (storageAction === "enable" && !reason) return;
    setBusy(true);
    setError(undefined);
    try {
      await clusters.action(id, "plan", row.version, reason || "", {
        storageAction,
      });
      setReviewedPlan("");
      await query.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const prepareStorageGitOps = async () => {
    setBusy(true);
    setError(undefined);
    try {
      await clusters.prepareStorageGitOps(id, row.version);
      await query.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const authorizeGitHubOrganization = async () => {
    if (
      actionComments.trim() &&
      !window.confirm(
        "Connecting to GitHub will discard your unsaved review comments. Continue?",
      )
    )
      return;
    setBusy(true);
    setError(undefined);
    try {
      const authorization = await clusters.beginGitHubAuthorization(
        id,
        row.version,
      );
      if (
        authorization.organization.toLowerCase() !==
          organization.toLowerCase() ||
        authorization.repositoryName !== systemRepository.name
      ) {
        throw new Error(
          "The GitHub organization or repository changed. Reload the request.",
        );
      }
      window.location.assign(beginGitHubReturn(id, row.version, authorization));
    } catch (caught) {
      setError(caught);
      setBusy(false);
    }
  };
  const createNodeGroup = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await clusters.createNodeGroupRequest(
        id,
        {
          name: nodeGroupDraft.name.trim(),
          purpose: "APPLICATION",
          instanceTypes: nodeGroupDraft.instanceTypes
            .split(",")
            .map((item) => item.trim())
            .filter(Boolean),
          capacityType: nodeGroupDraft.capacityType,
          minSize: nodeGroupDraft.minSize,
          desiredSize: nodeGroupDraft.desiredSize,
          maxSize: nodeGroupDraft.maxSize,
          diskSizeGiB: nodeGroupDraft.diskSizeGiB,
        },
        nodeGroupDraft.reason.trim(),
      );
      setShowNodeGroupForm(false);
      setNodeGroupDraft({
        name: "",
        instanceTypes: "",
        capacityType: "ON_DEMAND",
        minSize: 1,
        desiredSize: 1,
        maxSize: 3,
        diskSizeGiB: 50,
        reason: "",
      });
      await nodeGroupRequests.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const migrateDefaultSystemGroup = async () => {
    const legacyName = textValue(recordedSystemGroup?.name, "");
    if (!legacyName || currentSystemGroupRecorded) return;
    if (
      !window.confirm(
        `Adopt navigan-system-v1 as the default system node group and generate a certified plan to retire ${legacyName}? Application node groups will not be changed.`,
      )
    )
      return;
    setBusy(true);
    setError(undefined);
    try {
      await clusters.migrateSystemNodeGroup(
        id,
        row.version,
        legacyName,
        {
          name: "navigan-system-v1",
          purpose: "SYSTEM",
          managementMode: "ADOPTED",
          instanceTypes: ["t3.medium"],
          capacityType: "ON_DEMAND",
          minSize: 2,
          desiredSize: 2,
          maxSize: 4,
          diskSizeGiB: 40,
        },
        "Adopt the verified Navigan system node group and retire the legacy system capacity",
      );
      const parameters = new URLSearchParams(searchParams.toString());
      parameters.set("tab", "operations");
      router.replace(`?${parameters.toString()}`, { scroll: false });
      await query.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const restartPlatformBootstrap = async () => {
    if (
      !window.confirm("Restart the secure platform bootstrap for this cluster?")
    )
      return;
    setBusy(true);
    setError(undefined);
    try {
      await clusters.installConnector(
        id,
        row.version,
        "Authorized retry of secure platform bootstrap",
      );
      await query.refetch();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const actOnNodeGroup = async (
    requestId: string,
    requestVersion: number,
    action: "submit" | "approve" | "reject" | "apply" | "retry",
  ) => {
    const comments =
      action === "reject"
        ? window.prompt("Provide the rejection reason:")?.trim() || ""
        : "";
    if (action === "reject" && !comments) return;
    if (
      action === "apply" &&
      !window.confirm("Apply this certified node-group plan to the cluster?")
    )
      return;
    setBusy(true);
    setError(undefined);
    try {
      await clusters.nodeGroupAction(
        id,
        requestId,
        action,
        requestVersion,
        comments,
      );
      await Promise.all([nodeGroupRequests.refetch(), query.refetch()]);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div
      className={`cluster-ui cluster-workspace cluster-workspace-${activeTab}`}
    >
      <PageHeading
        title={row.clusterName}
        description={
          row.platform +
          " pinned to " +
          (row.environmentName || row.environmentId) +
          ", approved version " +
          row.environmentApprovedVersion +
          "."
        }
        action={
          <span className={"status-badge status-" + row.status.toLowerCase()}>
            {clusterStatusLabel(row.status)}
          </span>
        }
      />
      <div className="cluster-detail-context">
        <Link href="/clusters">← Back to clusters</Link>
        <div className="cluster-cloud">
          <ProviderBadges codes={["AWS"]} compact />
          <span>{row.platform}</span>
        </div>
        <Link href={`/environments/${row.environmentId}`}>
          {row.environmentName || row.environmentId} · approved v
          {row.environmentApprovedVersion}
        </Link>
        <Link href={`/customers/${row.customerId}`}>
          {row.customerName || row.customerId}
        </Link>
      </div>
      {Boolean(error) && <ErrorNotice error={error} />}
      {error instanceof ApiError &&
        typeof error.details?.githubStage === "string" &&
        [
          "INSTALLATION_LOOKUP",
          "REGISTERED_REPOSITORY_TOKEN",
          "REGISTERED_REPOSITORY_READ",
          "NEW_REPOSITORY_TOKEN",
          "NEW_REPOSITORY_READ",
          "PROVISIONING_TOKEN",
          "REPOSITORY_CREATE",
          "EXISTING_REPOSITORY_READ",
        ].includes(error.details.githubStage) && (
          <p className="notice" role="status">
            GitHub check:{" "}
            {error.details.githubStage.toLowerCase().replaceAll("_", " ")}
            {typeof error.details.githubStatus === "number"
              ? ` · HTTP ${error.details.githubStatus}`
              : ""}
            . {row.status === "UNDER_REVIEW" && "Approval has not completed."}
          </p>
        )}
      {row.status === "DRAFT" && Boolean(workflow.initialCorrection) && (
        <div className="notice notice-success" role="status">
          Corrected draft saved. Review the updated configuration and submit for
          independent architecture review.
          {activeTab !== "overview" && (
            <Button
              variant="secondary"
              onClick={() => {
                const parameters = new URLSearchParams(searchParams.toString());
                parameters.set("tab", "overview");
                router.replace(`?${parameters.toString()}`, { scroll: false });
              }}
            >
              Go to review
            </Button>
          )}
        </div>
      )}
      <nav className="cluster-workspace-tabs" aria-label="Cluster workspace">
        {[
          ["overview", "Overview"],
          ["compute", "Compute"],
          ["access", "Authorization"],
          ["operations", "Operations"],
          ...(canViewAudit ? [["audit", "Audit"]] : []),
        ].map(([code, label]) => (
          <button
            key={code}
            type="button"
            className={activeTab === code ? "active" : ""}
            aria-current={activeTab === code ? "page" : undefined}
            onClick={() => {
              const parameters = new URLSearchParams(searchParams.toString());
              parameters.set("tab", code);
              router.replace(`?${parameters.toString()}`, { scroll: false });
            }}
          >
            {label}
          </button>
        ))}
      </nav>
      <div
        className={`cluster-review-layout ${
          activeTab === actionPanelTab ? "has-action-panel" : ""
        }`}
      >
        <main className="cluster-review-main">
          {failure &&
            (row.status === "FAILED" || activeTab === "operations") && (
              <div
                className="operation-outcome operation-outcome-failed"
                role="alert"
              >
                <strong>{failure.title}</strong>
                <span>{failure.action}</span>
              </div>
            )}
          <section className="panel panel-padding cluster-review-hero cluster-tab-panel cluster-tab-overview">
            <div className="cluster-review-status">
              <span
                className={"status-badge status-" + row.status.toLowerCase()}
              >
                {clusterStatusLabel(row.status)}
              </span>
              <span>Last updated {formatDate(row.updatedAt)}</span>
            </div>
            <h2>Cluster information</h2>
            {row.platform === "EKS" && (
              <AccountPlanNotice
                plan={
                  accountPlans.data?.find(
                    (item) =>
                      item.accountId ===
                      objectValue(
                        objectValue(pinnedEnvironment.data?.configuration)
                          .account,
                      ).accountId,
                  )?.accountPlan
                }
              />
            )}
            <dl className="details-grid">
              <div>
                <dt>Status</dt>
                <dd>{clusterStatusLabel(row.status)}</dd>
              </div>
              <div>
                <dt>Kubernetes version</dt>
                <dd>{textValue(configuration.kubernetesVersion)}</dd>
              </div>
              <div>
                <dt>Provider</dt>
                <dd>{row.platform}</dd>
              </div>
              <div>
                <dt>Endpoint access</dt>
                <dd>{textValue(configuration.endpointAccess)}</dd>
              </div>
              <div>
                <dt>Environment</dt>
                <dd>{row.environmentName || row.environmentId}</dd>
              </div>
              <div>
                <dt>Cluster blueprint</dt>
                <dd>{textValue(configuration.blueprintName)}</dd>
              </div>
            </dl>
            {row.description && (
              <div className="cluster-review-description">
                <span className="metadata">REQUEST CONTEXT</span>
                <p className="preserve-lines">{row.description}</p>
              </div>
            )}
          </section>

          <section
            className="cluster-operational-summary cluster-tab-panel cluster-tab-overview"
            aria-label="Cluster operational summary"
          >
            <article className="panel">
              <span className="eyebrow">CLUSTER STATE</span>
              <strong>{clusterStatusLabel(row.status)}</strong>
              <span>Current lifecycle state</span>
              <small>Automatically refreshed during operations</small>
            </article>
            <article className="panel">
              <span className="eyebrow">DECLARED CAPACITY</span>
              <strong>{nodeGroups.length}</strong>
              <span>Managed node groups</span>
              <small>Open Compute for actual and requested capacity</small>
            </article>
            <article className="panel">
              <span className="eyebrow">KUBERNETES ACCESS</span>
              <strong>{access.data?.assignments.length ?? "—"}</strong>
              <span>Active or pending assignments</span>
              <small>Managed through approved access profiles</small>
            </article>
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-overview cluster-overview-command-center">
            {platformComponents.error && (
              <ErrorNotice
                error={platformComponents.error}
                onRetry={() => platformComponents.refetch()}
              />
            )}
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">PLATFORM WORKSPACE</span>
                <h2>Operate and observe</h2>
                <p className="muted">
                  Open the cluster&apos;s private management tools and review
                  its latest health snapshot from one place.
                </p>
              </div>
              <span
                className={`security-chip ${telemetryReady ? "" : "needs-review"}`}
              >
                {telemetryReady ? "All systems healthy" : "Health updating"}
              </span>
            </div>

            <dl className="overview-health-strip">
              <div>
                <dt>Ready nodes</dt>
                <dd>
                  {runtimeMetrics.readyNodeCount ?? "—"} /{" "}
                  {runtimeMetrics.nodeCount ?? "—"}
                </dd>
              </div>
              <div>
                <dt>Ready pods</dt>
                <dd>
                  {runtimeMetrics.readyPodCount ?? "—"} /{" "}
                  {runtimeMetrics.podCount ?? "—"}
                </dd>
              </div>
              <div>
                <dt>Warning events</dt>
                <dd>{runtimeMetrics.warningEventCount ?? "—"}</dd>
              </div>
              <div>
                <dt>Container restarts</dt>
                <dd>{runtimeMetrics.containerRestartCount ?? "—"}</dd>
              </div>
            </dl>

            <div className="overview-tool-grid">
              {[
                {
                  code: "HEADLAMP" as ClusterToolCode,
                  component: "headlamp",
                  eyebrow: "CLUSTER DASHBOARD",
                  label: "Headlamp",
                  description:
                    "Browse Kubernetes workloads, objects and namespaces.",
                },
                {
                  code: "GRAFANA" as ClusterToolCode,
                  component: "grafana",
                  eyebrow: "VISUAL ANALYTICS",
                  label: "Grafana",
                  description:
                    "Explore dashboards for cluster and workload usage.",
                },
                {
                  code: "PROMETHEUS" as ClusterToolCode,
                  component: "prometheus",
                  eyebrow: "METRICS ENGINE",
                  label: "Prometheus",
                  description:
                    "Run metric queries and inspect targets and alerts.",
                },
                {
                  code: "ARGOCD" as ClusterToolCode,
                  component: "argocd",
                  eyebrow: "GITOPS CONTROL PLANE",
                  label: "Argo CD",
                  description:
                    "Review application synchronization and deployment health.",
                },
              ].map((tool) => (
                <article className="overview-tool-card" key={tool.code}>
                  <header>
                    <span className="eyebrow">{tool.eyebrow}</span>
                    <span
                      className={`overview-tool-status ${
                        componentStatus(tool.component)?.status === "READY"
                          ? "ready"
                          : ""
                      }`}
                    >
                      <span aria-hidden="true" />
                      {componentLabel(tool.component)}
                    </span>
                  </header>
                  <div>
                    <h3>{tool.label}</h3>
                    <p>{tool.description}</p>
                  </div>
                  <footer>
                    <small>
                      {toolByCode(tool.code)?.disabledReason ||
                        "Private access through the shared Navigan gateway."}
                    </small>
                    {toolLaunch(tool.code, tool.label)}
                  </footer>
                </article>
              ))}
            </div>

            <div className="overview-telemetry-grid">
              <article className="telemetry-chart">
                <header>
                  <div>
                    <span className="eyebrow">LIVE READINESS</span>
                    <h3>Cluster capacity</h3>
                  </div>
                  <strong>
                    {readinessPercent(workloadReady, workloadDesired)}%
                  </strong>
                </header>
                {[
                  { label: "Nodes", ready: readyNodeCount, total: nodeCount },
                  { label: "Pods", ready: readyPodCount, total: podCount },
                  {
                    label: "Workload replicas",
                    ready: workloadReady,
                    total: workloadDesired,
                  },
                ].map((metric) => (
                  <div className="telemetry-progress-row" key={metric.label}>
                    <div>
                      <span>{metric.label}</span>
                      <strong>
                        {metric.ready} / {metric.total}
                      </strong>
                    </div>
                    <span className="telemetry-progress-track">
                      <span
                        style={{
                          width: `${readinessPercent(metric.ready, metric.total)}%`,
                        }}
                      />
                    </span>
                  </div>
                ))}
              </article>
              <article className="telemetry-chart">
                <header>
                  <div>
                    <span className="eyebrow">RESOURCE MIX</span>
                    <h3>Reported Kubernetes objects</h3>
                  </div>
                  <strong>{runtimeResources.length}</strong>
                </header>
                <div className="telemetry-bars">
                  {resourceKindCounts.map((item) => (
                    <div key={item.kind}>
                      <span>{item.kind}</span>
                      <span className="telemetry-bar-track">
                        <span
                          style={{
                            width: `${Math.max(
                              5,
                              (item.count / largestResourceKindCount) * 100,
                            )}%`,
                          }}
                        />
                      </span>
                      <strong>{item.count}</strong>
                    </div>
                  ))}
                </div>
              </article>
            </div>
          </section>

          <section className="panel cluster-context-panel cluster-tab-panel cluster-tab-resources">
            <aside
              className="resource-type-nav"
              aria-label="Kubernetes resource types"
            >
              <strong>Resource types</strong>
              {resourceCategories.map((category) => (
                <button
                  type="button"
                  className={
                    resourceCategory === category.label ? "active" : ""
                  }
                  key={category.label}
                  onClick={() => {
                    setResourceCategory(category.label);
                    setResourcePage(0);
                  }}
                >
                  <span>{category.label}</span>
                  <small>
                    {
                      runtimeResources.filter(
                        (resource) =>
                          !category.kinds.length ||
                          category.kinds.includes(resource.kind),
                      ).length
                    }
                  </small>
                </button>
              ))}
            </aside>
            <div className="resource-inventory">
              {platformComponents.error && (
                <ErrorNotice
                  error={platformComponents.error}
                  onRetry={() => platformComponents.refetch()}
                />
              )}
              <div className="cluster-review-section-heading">
                <div>
                  <span className="eyebrow">KUBERNETES INVENTORY</span>
                  <h2>Cluster resources</h2>
                  <p className="muted">
                    Read-only workloads and Kubernetes objects reported by the
                    in-cluster connector.
                  </p>
                </div>
                <span
                  className={`security-chip ${
                    runtimeInventory?.status === "READY" ? "" : "needs-review"
                  }`}
                >
                  {runtimeInventory?.status.replaceAll("_", " ") || "Loading"}
                </span>
              </div>
              <div className="resource-inventory-toolbar">
                <label>
                  <span className="sr-only">Search cluster resources</span>
                  <Search size={16} aria-hidden="true" />
                  <input
                    type="search"
                    value={resourceSearch}
                    placeholder="Search name, namespace, kind or status"
                    onChange={(event) => {
                      setResourceSearch(event.target.value);
                      setResourcePage(0);
                    }}
                  />
                </label>
                <span className="metadata">
                  {filteredRuntimeResources.length} of {runtimeResources.length}{" "}
                  resources
                </span>
              </div>
              {runtimeResources.length ? (
                <div>
                  <div className="table-scroll cluster-node-table resource-compact-table">
                    <table>
                      <thead>
                        <tr>
                          <th>Resource</th>
                          <th>Namespace</th>
                          <th>Status</th>
                          <th>Ready</th>
                          <th>Restarts</th>
                        </tr>
                      </thead>
                      <tbody>
                        {visibleRuntimeResources.map((resource) => (
                          <tr
                            key={`${resource.kind}:${resource.namespace}:${resource.name}`}
                          >
                            <td>
                              <strong>{resource.name}</strong>
                              <span className="metadata">{resource.kind}</span>
                            </td>
                            <td>{resource.namespace || "Cluster-wide"}</td>
                            <td>{resource.status}</td>
                            <td>
                              {resource.ready} / {resource.desired}
                            </td>
                            <td>{resource.restarts}</td>
                          </tr>
                        ))}
                        {!visibleRuntimeResources.length && (
                          <tr>
                            <td colSpan={5}>No resources match this view.</td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                  {resourcePageCount > 1 && (
                    <div className="resource-pagination">
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={visibleResourcePage === 0}
                        onClick={() =>
                          setResourcePage((current) => Math.max(0, current - 1))
                        }
                      >
                        Previous
                      </Button>
                      <span>
                        Page {visibleResourcePage + 1} of {resourcePageCount}
                      </span>
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={visibleResourcePage + 1 >= resourcePageCount}
                        onClick={() =>
                          setResourcePage((current) =>
                            Math.min(resourcePageCount - 1, current + 1),
                          )
                        }
                      >
                        Next
                      </Button>
                    </div>
                  )}
                </div>
              ) : (
                <EmptyState title="Waiting for runtime inventory">
                  The connector will report nodes, workloads, pods and services
                  without exposing the cluster API publicly.
                </EmptyState>
              )}
            </div>
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-resources">
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">CLUSTER DASHBOARD</span>
                <h2>Headlamp resource dashboard</h2>
                <p className="muted">
                  Read-only Kubernetes resource views provided by the
                  cluster&apos;s managed dashboard service.
                </p>
              </div>
              <span className="security-chip">
                {componentLabel("headlamp")}
              </span>
            </div>
            <div className="capability-list">
              <article>
                <div>
                  <strong>Dashboard access</strong>
                  <span>
                    Open the cluster&apos;s managed, read-only Headlamp
                    interface through the shared Navigan tools gateway.
                  </span>
                  <small>
                    {toolByCode("HEADLAMP")?.disabledReason ||
                      "Access is authenticated, authorized and routed without a public cluster endpoint."}
                  </small>
                </div>
                {toolLaunch("HEADLAMP", "dashboard")}
              </article>
            </div>
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-networking">
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">AWS NETWORK</span>
                <h2>Networking</h2>
                <p className="muted">
                  Network resources inherited from the pinned environment
                  revision.
                </p>
              </div>
              <span className="security-chip">
                {textValue(configuration.endpointAccess)}
              </span>
            </div>
            <dl className="compact-facts">
              <div>
                <dt>VPC</dt>
                <dd>{textValue(objectValue(pinnedNetwork.vpc).vpcId)}</dd>
              </div>
              <div>
                <dt>Cluster subnets</dt>
                <dd>{clusterSubnets.length}</dd>
              </div>
              <div>
                <dt>Node subnets</dt>
                <dd>{nodeSubnets.length}</dd>
              </div>
              <div>
                <dt>Security groups</dt>
                <dd>
                  {clusterSecurityGroups.length + nodeSecurityGroups.length}
                </dd>
              </div>
            </dl>
            <div className="compact-inventory-grid">
              <section>
                <h3>Approved subnets</h3>
                {[...clusterSubnets, ...nodeSubnets].map((subnet, index) => (
                  <div key={`${textValue(subnet.subnetId, "subnet")}-${index}`}>
                    <strong>{textValue(subnet.subnetId)}</strong>
                    <span>
                      {textValue(
                        subnet.availabilityZone ?? subnet.AvailabilityZone,
                        "Availability zone not reported",
                      )}
                    </span>
                  </div>
                ))}
              </section>
              <section>
                <h3>Security groups</h3>
                {[...clusterSecurityGroups, ...nodeSecurityGroups].map(
                  (group, index) => (
                    <div
                      key={`${textValue(group.securityGroupId, "security-group")}-${index}`}
                    >
                      <strong>{textValue(group.securityGroupId)}</strong>
                      <span>
                        {index < clusterSecurityGroups.length
                          ? "Control plane"
                          : "Worker nodes"}
                      </span>
                    </div>
                  ),
                )}
              </section>
            </div>
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-observability">
            {platformComponents.error && (
              <ErrorNotice
                error={platformComponents.error}
                onRetry={() => platformComponents.refetch()}
              />
            )}
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">OBSERVABILITY</span>
                <h2>Health and telemetry</h2>
                <p className="muted">
                  Cluster signals exposed through approved platform
                  integrations.
                </p>
              </div>
              <span
                className={`security-chip ${telemetryReady ? "" : "needs-review"}`}
              >
                {telemetryReady
                  ? "Healthy"
                  : runtimeInventory?.status === "STALE"
                    ? "Refreshing telemetry"
                    : "Needs attention"}
              </span>
            </div>
            {!platformComponents.error &&
              runtimeInventory?.status !== "READY" && (
                <div className="notice">
                  <strong>
                    {runtimeInventory?.status === "STALE"
                      ? "The last runtime snapshot has expired."
                      : "Runtime telemetry has not been reported yet."}
                  </strong>{" "}
                  Navigan will refresh automatically, or you can request it now.
                  <div className="action-row">
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={platformComponents.isFetching}
                      onClick={() => platformComponents.refetch()}
                    >
                      {platformComponents.isFetching
                        ? "Refreshing telemetry…"
                        : "Refresh telemetry"}
                    </Button>
                  </div>
                </div>
              )}
            <dl className="compact-facts">
              <div>
                <dt>Ready nodes</dt>
                <dd>
                  {runtimeMetrics.readyNodeCount ?? "—"} /{" "}
                  {runtimeMetrics.nodeCount ?? "—"}
                </dd>
              </div>
              <div>
                <dt>Ready pods</dt>
                <dd>
                  {runtimeMetrics.readyPodCount ?? "—"} /{" "}
                  {runtimeMetrics.podCount ?? "—"}
                </dd>
              </div>
              <div>
                <dt>Container restarts</dt>
                <dd>{runtimeMetrics.containerRestartCount ?? "—"}</dd>
              </div>
              <div>
                <dt>Warning events</dt>
                <dd>{runtimeMetrics.warningEventCount ?? "—"}</dd>
              </div>
              <div>
                <dt>Prometheus</dt>
                <dd>{componentLabel("prometheus")}</dd>
              </div>
              <div>
                <dt>Grafana</dt>
                <dd>{componentLabel("grafana")}</dd>
              </div>
              <div>
                <dt>Falco</dt>
                <dd>{componentLabel("falco")}</dd>
              </div>
              <div>
                <dt>Connector</dt>
                <dd>{componentLabel("connector")}</dd>
              </div>
            </dl>
            <div className="telemetry-visual-grid">
              <article className="telemetry-chart">
                <header>
                  <div>
                    <span className="eyebrow">PROMETHEUS SNAPSHOT</span>
                    <h3>Readiness</h3>
                  </div>
                  <strong>
                    {readinessPercent(workloadReady, workloadDesired)}%
                  </strong>
                </header>
                {[
                  {
                    label: "Nodes",
                    ready: readyNodeCount,
                    total: nodeCount,
                  },
                  {
                    label: "Pods",
                    ready: readyPodCount,
                    total: podCount,
                  },
                  {
                    label: "Workload replicas",
                    ready: workloadReady,
                    total: workloadDesired,
                  },
                ].map((metric) => (
                  <div className="telemetry-progress-row" key={metric.label}>
                    <div>
                      <span>{metric.label}</span>
                      <strong>
                        {metric.ready} / {metric.total}
                      </strong>
                    </div>
                    <span className="telemetry-progress-track">
                      <span
                        style={{
                          width: `${readinessPercent(metric.ready, metric.total)}%`,
                        }}
                      />
                    </span>
                  </div>
                ))}
              </article>
              <article className="telemetry-chart">
                <header>
                  <div>
                    <span className="eyebrow">GRAFANA OVERVIEW</span>
                    <h3>Resource mix</h3>
                  </div>
                  <strong>{runtimeResources.length}</strong>
                </header>
                <div className="telemetry-bars">
                  {resourceKindCounts.map((item) => (
                    <div key={item.kind}>
                      <span>{item.kind}</span>
                      <span className="telemetry-bar-track">
                        <span
                          style={{
                            width: `${Math.max(
                              5,
                              (item.count / largestResourceKindCount) * 100,
                            )}%`,
                          }}
                        />
                      </span>
                      <strong>{item.count}</strong>
                    </div>
                  ))}
                </div>
              </article>
              <article className="telemetry-chart telemetry-chart-wide">
                <header>
                  <div>
                    <span className="eyebrow">POD STABILITY</span>
                    <h3>Container restarts by namespace</h3>
                  </div>
                  <strong>
                    {Number(runtimeMetrics.containerRestartCount || 0)}
                  </strong>
                </header>
                <div className="telemetry-bars">
                  {restartCountsByNamespace.map((item) => (
                    <div key={item.namespace}>
                      <span title={item.namespace}>{item.namespace}</span>
                      <span className="telemetry-bar-track restart">
                        <span
                          style={{
                            width: `${Math.max(
                              item.restarts ? 5 : 0,
                              (item.restarts / largestNamespaceRestartCount) *
                                100,
                            )}%`,
                          }}
                        />
                      </span>
                      <strong>{item.restarts}</strong>
                    </div>
                  ))}
                </div>
              </article>
            </div>
            {runtimeInventory?.warningEvents.length ? (
              <div className="compact-inventory-grid">
                <section>
                  <h3>Recent warning events</h3>
                  {runtimeInventory.warningEvents
                    .slice(-10)
                    .reverse()
                    .map((event, index) => (
                      <div
                        key={`${event.resourceKind}:${event.resourceName}:${index}`}
                      >
                        <strong>{event.reason}</strong>
                        <span>
                          {event.resourceKind} {event.resourceName}:{" "}
                          {event.message}
                        </span>
                      </div>
                    ))}
                </section>
              </div>
            ) : null}
            <div className="capability-list">
              {[
                ["GRAFANA", "Grafana", "dashboards and metric exploration"],
                ["PROMETHEUS", "Prometheus", "queries, targets and alerts"],
              ].map(([code, label, description]) => (
                <article key={code}>
                  <div>
                    <strong>{label}</strong>
                    <span>Use the real {description} interface.</span>
                    <small>
                      {toolByCode(code)?.disabledReason ||
                        "The service remains private and is reached through the shared Navigan gateway."}
                    </small>
                  </div>
                  {toolLaunch(code as ClusterToolCode, label)}
                </article>
              ))}
            </div>
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-addons">
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">PLATFORM BASELINE</span>
                <h2>Mandatory cluster services</h2>
                <p className="muted">
                  Protected services installed on the system node group and
                  managed as part of cluster readiness.
                </p>
              </div>
              <span className="security-chip">{platformReadiness}</span>
            </div>
            <div className="platform-service-grid">
              {[
                [
                  "Navigan connector",
                  platformBootstrap.connectorId ? "Ready" : platformReadiness,
                ],
                ["Argo CD cluster registration", "Not reported"],
                ["Falco", "Planned"],
                ["AWS Private CA connector", "Planned"],
                ["Observability", "Planned"],
                ["Cluster dashboard services", "Planned"],
              ].map(([name, status]) => (
                <article key={name}>
                  <strong>{name}</strong>
                  <span>{String(status)}</span>
                </article>
              ))}
            </div>
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-compute">
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">COMPUTE MANAGEMENT</span>
                <h2>Application node-group requests</h2>
                <p className="muted">
                  Network, IAM, encryption and subnet constraints are inherited
                  from the cluster&apos;s pinned environment blueprint.
                </p>
              </div>
              <div className="cluster-heading-action">
                <Button
                  type="button"
                  variant="secondary"
                  disabled={!canRequestNodeGroup || row.status !== "ACTIVE"}
                  title={
                    !canRequestNodeGroup
                      ? "Cloud Engineer or Platform Administrator permission is required"
                      : row.status === "ACTIVE"
                        ? "Request application capacity"
                        : "Node groups can be requested when the cluster is Active"
                  }
                  onClick={() => setShowNodeGroupForm((current) => !current)}
                >
                  <Plus size={16} />
                  New node group
                </Button>
                {!canRequestNodeGroup && (
                  <small>Cloud Engineer permission required</small>
                )}
                {canRequestNodeGroup && row.status !== "ACTIVE" && (
                  <small>Available when the cluster is Active</small>
                )}
              </div>
            </div>

            <section
              className="compute-baseline"
              aria-label="Compute provisioning baseline"
            >
              <div>
                <span className="eyebrow">ENVIRONMENT</span>
                <strong>{row.environmentName || row.environmentId}</strong>
                <small>{row.environmentId}</small>
              </div>
              <div>
                <span className="eyebrow">APPROVED REVISION</span>
                <strong>Version {row.environmentApprovedVersion}</strong>
                <small>Pinned at cluster creation</small>
              </div>
              <div>
                <span className="eyebrow">CLUSTER BLUEPRINT</span>
                <strong>{textValue(configuration.blueprintName)}</strong>
                <small>Source of inherited compute constraints</small>
              </div>
            </section>

            <div className="table-scroll cluster-node-table">
              <table>
                <thead>
                  <tr>
                    <th>Current node group</th>
                    <th>Purpose</th>
                    <th>Instance types</th>
                    <th>Capacity</th>
                    <th>Scaling</th>
                  </tr>
                </thead>
                <tbody>
                  {nodeGroups.map((group, index) => (
                    <tr key={`compute-${String(group.name || index)}`}>
                      <td>
                        <strong>{textValue(group.name)}</strong>
                      </td>
                      <td>
                        {textValue(
                          group.purpose,
                          index === 0 ? "SYSTEM" : "APPLICATION",
                        ) === "SYSTEM"
                          ? "System"
                          : "Application"}
                      </td>
                      <td>
                        {Array.isArray(group.instanceTypes)
                          ? group.instanceTypes.join(", ")
                          : "Not configured"}
                      </td>
                      <td>{textValue(group.capacityType)}</td>
                      <td>
                        {String(group.minSize)} / {String(group.desiredSize)} /{" "}
                        {String(group.maxSize)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {!currentSystemGroupRecorded &&
              recordedSystemGroup &&
              row.status === "ACTIVE" &&
              canOperate && (
                <div className="compute-migration-action">
                  <div>
                    <strong>Default system node-group migration</strong>
                    <small>
                      Adopt navigan-system-v1 and retire{" "}
                      {textValue(recordedSystemGroup.name)} through a certified
                      Terraform plan.
                    </small>
                  </div>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={busy}
                    onClick={migrateDefaultSystemGroup}
                  >
                    Migrate system node group
                  </Button>
                </div>
              )}

            {showNodeGroupForm && (
              <form
                className="node-group-request-form"
                onSubmit={createNodeGroup}
              >
                <label>
                  Node-group name
                  <input
                    required
                    pattern="[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
                    value={nodeGroupDraft.name}
                    onChange={(event) =>
                      setNodeGroupDraft((current) => ({
                        ...current,
                        name: event.target.value,
                      }))
                    }
                    placeholder="checkout-workers"
                  />
                </label>
                <label>
                  Instance types
                  <select
                    required
                    disabled={
                      pinnedEnvironment.isPending ||
                      currentEnvironment.isPending ||
                      approvedApplicationInstanceTypes.length === 0
                    }
                    value={nodeGroupDraft.instanceTypes}
                    onChange={(event) =>
                      setNodeGroupDraft((current) => ({
                        ...current,
                        instanceTypes: event.target.value,
                      }))
                    }
                  >
                    <option value="">
                      {pinnedEnvironment.isPending ||
                      currentEnvironment.isPending
                        ? "Loading approved instance types…"
                        : approvedApplicationInstanceTypes.length
                          ? "Select an approved instance type"
                          : "No approved instance types available"}
                    </option>
                    {approvedApplicationInstanceTypes.map((instanceType) => (
                      <option key={instanceType} value={instanceType}>
                        {instanceType}
                      </option>
                    ))}
                  </select>
                  <small>
                    Loaded from the approved environment catalogue, with the
                    pinned cluster blueprint as fallback.
                  </small>
                </label>
                <label>
                  Capacity
                  <select
                    value={nodeGroupDraft.capacityType}
                    onChange={(event) =>
                      setNodeGroupDraft((current) => ({
                        ...current,
                        capacityType: event.target.value as
                          "ON_DEMAND" | "SPOT",
                      }))
                    }
                  >
                    <option value="ON_DEMAND">On demand</option>
                    <option value="SPOT">Spot</option>
                  </select>
                </label>
                {(
                  ["minSize", "desiredSize", "maxSize", "diskSizeGiB"] as const
                ).map((field) => (
                  <label key={field}>
                    {field === "minSize"
                      ? "Minimum"
                      : field === "desiredSize"
                        ? "Desired"
                        : field === "maxSize"
                          ? "Maximum"
                          : "Disk (GiB)"}
                    <input
                      type="number"
                      min={field === "diskSizeGiB" ? 20 : 0}
                      required
                      value={nodeGroupDraft[field]}
                      onChange={(event) =>
                        setNodeGroupDraft((current) => ({
                          ...current,
                          [field]: Number(event.target.value),
                        }))
                      }
                    />
                  </label>
                ))}
                <label className="node-group-request-reason">
                  Application onboarding justification
                  <textarea
                    required
                    minLength={3}
                    value={nodeGroupDraft.reason}
                    onChange={(event) =>
                      setNodeGroupDraft((current) => ({
                        ...current,
                        reason: event.target.value,
                      }))
                    }
                  />
                </label>
                <div className="node-group-request-actions">
                  <Button type="submit" disabled={busy}>
                    Save request
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => setShowNodeGroupForm(false)}
                  >
                    Cancel
                  </Button>
                </div>
              </form>
            )}

            {nodeGroupRequests.isPending ? (
              <Loading label="Loading node-group requests…" />
            ) : nodeGroupRequests.data?.items.length ? (
              <div className="table-scroll cluster-node-table">
                <table>
                  <thead>
                    <tr>
                      <th>Requested group</th>
                      <th>Compute</th>
                      <th>Scaling</th>
                      <th>Status</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {nodeGroupRequests.data.items.map((request) => {
                      const approvedBy = objectValue(
                        request.workflow.approved,
                      ).by;
                      const requestCertified = planCertified(
                        request.workflow.certification,
                        request.planSha256,
                        request.clusterId,
                        request.providerExecutionId,
                        false,
                        request.nodeGroup.name,
                      );
                      const canRegeneratePlan =
                        row.status === "ACTIVE" &&
                        request.status === "PLAN_READY" &&
                        !requestCertified &&
                        typeof approvedBy === "string" &&
                        Boolean(approvedBy) &&
                        approvedBy !== request.createdBy;
                      return (
                        <tr key={request.requestId}>
                          <td>
                            <strong>{request.nodeGroup.name}</strong>
                            <span className="metadata">{request.reason}</span>
                          </td>
                          <td>
                            {request.nodeGroup.instanceTypes.join(", ")}
                            <span className="metadata">
                              {request.nodeGroup.capacityType}
                            </span>
                          </td>
                          <td>
                            {request.nodeGroup.minSize} /{" "}
                            {request.nodeGroup.desiredSize} /{" "}
                            {request.nodeGroup.maxSize}
                          </td>
                          <td>
                            <span
                              className={
                                "status-badge status-" +
                                request.status.toLowerCase()
                              }
                            >
                              {request.status.replaceAll("_", " ")}
                            </span>
                            {request.status === "FAILED" && (
                              <span className="metadata">
                                {trackedNodeGroupRequest?.requestId ===
                                request.requestId
                                  ? "See Operations for the reason and next step."
                                  : "Ask the platform team to check this request before retrying."}
                              </span>
                            )}
                          </td>
                          <td>
                            {canRequestNodeGroup &&
                              ["DRAFT", "REJECTED"].includes(
                                request.status,
                              ) && (
                                <Button
                                  type="button"
                                  disabled={busy}
                                  onClick={() =>
                                    actOnNodeGroup(
                                      request.requestId,
                                      request.version,
                                      "submit",
                                    )
                                  }
                                >
                                  Submit
                                </Button>
                              )}
                            {canReviewNodeGroup &&
                              request.status === "SUBMITTED" && (
                                <div className="node-group-request-actions">
                                  <Button
                                    type="button"
                                    disabled={busy}
                                    onClick={() =>
                                      actOnNodeGroup(
                                        request.requestId,
                                        request.version,
                                        "approve",
                                      )
                                    }
                                  >
                                    Approve
                                  </Button>
                                  <Button
                                    type="button"
                                    variant="secondary"
                                    disabled={busy}
                                    onClick={() =>
                                      actOnNodeGroup(
                                        request.requestId,
                                        request.version,
                                        "reject",
                                      )
                                    }
                                  >
                                    Reject
                                  </Button>
                                </div>
                              )}
                            {canReviewNodeGroup &&
                              request.status === "PLAN_READY" && (
                                <Button
                                  type="button"
                                  disabled={busy || !requestCertified}
                                  onClick={() =>
                                    actOnNodeGroup(
                                      request.requestId,
                                      request.version,
                                      "apply",
                                    )
                                  }
                                >
                                  Apply plan
                                </Button>
                              )}
                            {canReviewNodeGroup &&
                              (request.status === "FAILED" ||
                                canRegeneratePlan) && (
                                <Button
                                  type="button"
                                  disabled={busy}
                                  onClick={() =>
                                    actOnNodeGroup(
                                      request.requestId,
                                      request.version,
                                      "retry",
                                    )
                                  }
                                >
                                  {canRegeneratePlan
                                    ? "Regenerate plan"
                                    : "Retry plan"}
                                </Button>
                              )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState title="No application node groups requested">
                The protected system node group remains the only cluster
                capacity.
              </EmptyState>
            )}
          </section>

          <section className="panel panel-padding cluster-tab-panel cluster-tab-addons">
            <div className="cluster-review-section-heading">
              <div>
                <span className="eyebrow">OPTIONAL EXTENSIONS</span>
                <h2>Cluster add-ons</h2>
                <p className="muted">
                  Govern optional capabilities separately from the mandatory
                  platform baseline. Versions, configuration and lifecycle
                  changes remain auditable.
                </p>
              </div>
              <span className="security-chip">
                {configuredAddOns.length} configured
              </span>
            </div>

            {configuredAddOns.length ? (
              <div className="addon-inventory-grid">
                {configuredAddOns.map((addOn, index) => (
                  <article key={textValue(addOn.name, `add-on-${index}`)}>
                    <div>
                      <CloudCog size={20} aria-hidden="true" />
                      <strong>{textValue(addOn.name)}</strong>
                    </div>
                    <span
                      className={`status-badge status-${textValue(
                        addOn.status,
                        "configured",
                      ).toLowerCase()}`}
                    >
                      {textValue(addOn.status, "Configured")}
                    </span>
                    <dl>
                      <div>
                        <dt>Version</dt>
                        <dd>{textValue(addOn.version, "Managed")}</dd>
                      </div>
                      <div>
                        <dt>Source</dt>
                        <dd>{textValue(addOn.source, "Approved catalog")}</dd>
                      </div>
                    </dl>
                  </article>
                ))}
              </div>
            ) : (
              <>
                <EmptyState title="No optional add-ons installed">
                  This cluster currently contains only its mandatory platform
                  baseline. Optional extensions will appear here when requested
                  through the approved add-on catalog.
                </EmptyState>
                <div
                  className="addon-category-grid"
                  aria-label="Planned add-on categories"
                >
                  {[
                    ["Networking", "Ingress controllers, DNS and service mesh"],
                    ["Security", "Policy engines and secrets integrations"],
                    ["Observability", "Metrics, logging and tracing agents"],
                    ["Data protection", "Backup and recovery extensions"],
                  ].map(([name, description]) => (
                    <article key={name}>
                      <strong>{name}</strong>
                      <span>{description}</span>
                      <small>Catalog integration planned</small>
                    </article>
                  ))}
                </div>
              </>
            )}
          </section>

          {canViewAccess && (
            <section className="panel panel-padding cluster-access-summary cluster-tab-panel cluster-tab-access">
              <div className="cluster-review-section-heading">
                <div>
                  <span className="eyebrow">AUTHORIZATION & RBAC</span>
                  <h2>Access assignments and Kubernetes scope</h2>
                  <p className="muted">
                    Review effective access and assignments awaiting connector
                    reconciliation.
                  </p>
                </div>
                {hasPermission(identity, "cluster.access.manage") ? (
                  <Link
                    className="button button-primary"
                    href={`/clusters/access?cluster=${row.clusterId}`}
                  >
                    Manage Authorization
                  </Link>
                ) : (
                  <span className="security-chip">View only</span>
                )}
              </div>
              <div className="cluster-operational-summary cluster-access-metrics">
                <article>
                  <span className="eyebrow">TOTAL</span>
                  <strong>{access.data?.assignments.length ?? "—"}</strong>
                  <span>Assignments</span>
                  <small>Active, pending and historical access</small>
                </article>
                <article>
                  <span className="eyebrow">ENABLED</span>
                  <strong>
                    {access.data?.assignments.filter(
                      (item) => item.status === "ACTIVE",
                    ).length ?? "—"}
                  </strong>
                  <span>Active access</span>
                  <small>Successfully reconciled to Kubernetes</small>
                </article>
                <article>
                  <span className="eyebrow">ATTENTION</span>
                  <strong>
                    {access.data?.assignments.filter(
                      (item) => item.status === "PENDING",
                    ).length ?? "—"}
                  </strong>
                  <span>Awaiting sync</span>
                  <small>Pending connector reconciliation</small>
                </article>
              </div>
              <div className="capability-list">
                <article>
                  <div>
                    <strong>WebKubectl</strong>
                    <span>
                      Start a short-lived interactive Kubernetes session using
                      the current approved access assignment.
                    </span>
                    <small>
                      {toolByCode("WEBKUBECTL")?.disabledReason ||
                        "Sessions are user-bound, time-limited and audited."}
                    </small>
                  </div>
                  {toolLaunch("WEBKUBECTL", "WebKubectl")}
                </article>
              </div>
              {access.data?.assignments.length ? (
                <div className="table-scroll cluster-node-table cluster-access-table">
                  <table>
                    <thead>
                      <tr>
                        <th>Person or team</th>
                        <th>Access profile</th>
                        <th>Scope</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {access.data.assignments.map((assignment) => (
                        <tr key={assignment.assignmentId}>
                          <td>
                            <strong>{assignment.subjectId}</strong>
                            <span className="metadata">
                              {assignment.subjectType === "GROUP"
                                ? "Team"
                                : "Individual user"}
                            </span>
                          </td>
                          <td>{assignment.profileName}</td>
                          <td>
                            {assignment.scopeType === "CLUSTER"
                              ? "Entire cluster"
                              : `Namespace: ${assignment.namespace || "Not set"}`}
                          </td>
                          <td>
                            <span
                              className={`status-badge status-${assignment.status.toLowerCase()}`}
                            >
                              {assignment.status === "ACTIVE"
                                ? "Enabled"
                                : assignment.status}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <EmptyState
                  title={
                    access.isPending
                      ? "Loading access assignments"
                      : "No access assignments"
                  }
                >
                  {access.error
                    ? "Access information is temporarily unavailable."
                    : "No Kubernetes access has been granted for this cluster."}
                </EmptyState>
              )}
            </section>
          )}

          {trackedNodeGroupRequest?.providerExecutionId &&
            !showSystemNodeGroupMigration && (
              <section className="panel panel-padding execution-console cluster-tab-panel cluster-tab-operations">
                <header>
                  <div>
                    <span className="eyebrow">NODE-GROUP EXECUTION</span>
                    <h2>{trackedNodeGroupRequest.nodeGroup.name}</h2>
                    <p className="muted">
                      Follow this governed request from approval through
                      certified planning and applied EKS capacity.
                    </p>
                  </div>
                  <span
                    className={`execution-state ${
                      nodeFailure
                        ? "failed"
                        : nodeGroupProviderRunning
                          ? "running"
                          : "complete"
                    }`}
                  >
                    <span aria-hidden="true" />
                    {nodeGroupProviderRunning
                      ? `${nodeGroupDisplayStatus} · refreshing`
                      : nodeGroupDisplayStatus}
                  </span>
                </header>
                <dl className="operation-facts" aria-label="Execution summary">
                  <div>
                    <dt>Operation</dt>
                    <dd>
                      {nodeOperation === "apply"
                        ? "Apply certified plan"
                        : nodeOperation === "plan"
                          ? "Generate certified plan"
                          : "Node group request"}
                    </dd>
                  </div>
                  <div>
                    <dt>Provider status</dt>
                    <dd>{nodeGroupDisplayStatus || "Loading"}</dd>
                  </div>
                  <div>
                    <dt>Last activity</dt>
                    <dd>
                      {nodeGroupLastEvent
                        ? new Date(
                            nodeGroupLastEvent.timestamp,
                          ).toLocaleTimeString([], {
                            hour: "2-digit",
                            minute: "2-digit",
                            second: "2-digit",
                          })
                        : nodeGroupLogs.data?.complete
                          ? "No events recorded"
                          : "Waiting for events"}
                    </dd>
                  </div>
                </dl>
                <div
                  className="execution-progress"
                  aria-label="Node-group progress"
                >
                  {[
                    "Request approved",
                    "Plan certified",
                    "Capacity applied",
                  ].map((label, index) => {
                    const completed =
                      index === 0 ||
                      (index === 1 &&
                        (nodeOperation === "apply" ||
                          trackedNodeGroupRequest.status === "ACTIVE" ||
                          (trackedNodeGroupRequest.status === "PLAN_READY" &&
                            planCertified(
                              trackedNodeGroupRequest.workflow.certification,
                              trackedNodeGroupRequest.planSha256,
                              trackedNodeGroupRequest.clusterId,
                              trackedNodeGroupRequest.providerExecutionId,
                              false,
                              trackedNodeGroupRequest.nodeGroup.name,
                            )))) ||
                      (index === 2 &&
                        ["ACTIVE", "SUCCEEDED"].includes(
                          trackedNodeGroupRequest.status,
                        ));
                    const running =
                      index === 2 &&
                      nodeGroupProviderRunning &&
                      nodeGroupLogs.data?.operation === "apply";
                    return (
                      <div
                        className={
                          completed ? "complete" : running ? "running" : ""
                        }
                        key={label}
                      >
                        <span aria-hidden="true" />
                        <strong>{running ? "Capacity applying" : label}</strong>
                      </div>
                    );
                  })}
                </div>
                {nodeFailure && (
                  <div
                    className="operation-outcome operation-outcome-failed"
                    role="alert"
                  >
                    <strong>{nodeFailure.title}</strong>
                    <span>{nodeFailure.action}</span>
                  </div>
                )}
                {nodeWarning && (
                  <div
                    className="operation-outcome operation-outcome-warning"
                    role="status"
                  >
                    {nodeWarning}
                  </div>
                )}
                <details
                  className="execution-diagnostics"
                  open={nodeGroupProviderRunning}
                >
                  <summary>
                    <span>Technical execution log</span>
                    <small>
                      {nodeGroupLogs.data?.events.length || 0} provider events
                    </small>
                  </summary>
                  <div className="execution-log" role="log" aria-live="polite">
                    {nodeGroupLogs.isPending && (
                      <p>Connecting to the execution log…</p>
                    )}
                    {nodeGroupLogs.error && (
                      <p>
                        Node-group execution logs are temporarily unavailable.
                      </p>
                    )}
                    {nodeGroupLogs.data?.events.map((event, index) => (
                      <p key={`${event.timestamp}-${index}`}>
                        <time>
                          {new Date(event.timestamp).toLocaleTimeString([], {
                            hour: "2-digit",
                            minute: "2-digit",
                            second: "2-digit",
                          })}
                        </time>
                        <span>{event.message}</span>
                      </p>
                    ))}
                    {nodeGroupLogs.data &&
                      !nodeGroupLogs.data.events.length && (
                        <p>
                          {nodeGroupLogs.data.complete
                            ? "No events are available for this request."
                            : "Waiting for the first execution event…"}
                        </p>
                      )}
                  </div>
                </details>
              </section>
            )}
          {hasPermission(identity, "cluster.access.manage") &&
            !["DELETED", "DELETING"].includes(row.status) && (
              <InstallerAccess
                key={id + ":" + row.version}
                id={id}
                version={row.version}
              />
            )}
          {["ACTIVE", "BOOTSTRAPPING", "BOOTSTRAP_FAILED"].includes(
            row.status,
          ) && (
            <section className="panel panel-padding execution-console cluster-tab-panel cluster-tab-operations">
              <header>
                <div>
                  <span className="eyebrow">PLATFORM BOOTSTRAP</span>
                  <h2>
                    {startUnverified
                      ? "Installer launch not yet verified"
                      : roleDenied
                        ? "AWS denied access to the customer provisioning role"
                        : bootstrapFailed
                          ? "Platform service installation failed"
                          : row.status === "ACTIVE"
                            ? "Platform services"
                            : "Installing platform services"}
                  </h2>
                  <p className="muted">
                    {startUnverified
                      ? "AWS may have accepted the installation. Ask the cloud administrator to find the ECS task using the recorded connector ID. Do not restart this attempt."
                      : bootstrapFailed
                        ? roleDenied
                          ? "Cluster infrastructure is in place. The installer did not start."
                          : installerId
                            ? "Cluster infrastructure is in place. Platform installation did not finish."
                            : "Cluster infrastructure is in place. No installer execution was recorded."
                        : row.status === "ACTIVE"
                          ? "Cluster infrastructure is in place. Review the reported platform health below."
                          : "Navigan is installing the connector and checking platform health."}
                  </p>
                </div>
                <span
                  className={`execution-state ${bootstrapFailed ? "failed" : row.status === "ACTIVE" ? "complete" : "running"}`}
                >
                  <span aria-hidden="true" />
                  {startUnverified
                    ? "Launch unverified"
                    : bootstrapFailed
                      ? "Installation failed"
                      : row.status === "ACTIVE"
                        ? "Active"
                        : connectorReported
                          ? "Live · verifying platform health"
                          : "Live · awaiting connector"}
                </span>
              </header>
              <dl
                className="operation-facts"
                aria-label="Platform bootstrap summary"
              >
                {bootstrapFailed && !installerId ? (
                  <>
                    <div>
                      <dt>Installer</dt>
                      <dd>
                        {roleDenied ? "Not started" : "No execution recorded"}
                      </dd>
                    </div>
                    <div>
                      <dt>Cluster</dt>
                      <dd>{textValue(row.clusterName, "Not recorded")}</dd>
                    </div>
                    {typeof platformBootstrap.failedAt === "string" && (
                      <div>
                        <dt>Failed at</dt>
                        <dd>{formatDate(platformBootstrap.failedAt)}</dd>
                      </div>
                    )}
                  </>
                ) : (
                  <>
                    <div>
                      <dt>Installer execution</dt>
                      <dd>{installerId || missingBootstrapFact}</dd>
                    </div>
                    <div>
                      <dt>Connector</dt>
                      <dd>
                        {textValue(
                          platformBootstrap.connectorId,
                          missingBootstrapFact,
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt>Started</dt>
                      <dd>
                        {typeof platformBootstrap.startedAt === "string"
                          ? formatDate(platformBootstrap.startedAt)
                          : missingBootstrapFact}
                      </dd>
                    </div>
                  </>
                )}
              </dl>
              <div
                className="execution-progress"
                aria-label="Platform bootstrap progress"
              >
                <div className="complete">
                  <span aria-hidden="true" />
                  <strong>Cluster infrastructure provisioned</strong>
                </div>
                <div
                  className={
                    connectorReported && !roleDenied
                      ? "complete"
                      : row.status === "BOOTSTRAP_FAILED"
                        ? ""
                        : "running"
                  }
                >
                  <span aria-hidden="true" />
                  <strong>
                    {roleDenied
                      ? "Connector installation not started"
                      : "Connector installation"}
                  </strong>
                </div>
                <div
                  className={
                    bootstrapFailed
                      ? ""
                      : row.status === "ACTIVE" &&
                          connectorReported &&
                          pendingPlatformComponents.length === 0
                        ? "complete"
                        : connectorReported
                          ? "running"
                          : ""
                  }
                >
                  <span aria-hidden="true" />
                  <strong>
                    {row.status === "ACTIVE"
                      ? "Platform health verified"
                      : "Platform health unverified"}
                  </strong>
                </div>
              </div>
              {!bootstrapFailed &&
                connectorReported &&
                pendingPlatformComponents.length > 0 && (
                  <div className="notice">
                    <strong>Waiting for platform components:</strong>{" "}
                    {pendingPlatformComponents
                      .map(
                        (component) =>
                          `${component.componentCode} (${component.syncStatus || component.status}, ${component.healthStatus || component.status})`,
                      )
                      .join(", ")}
                  </div>
                )}
              {row.status !== "BOOTSTRAPPING" &&
                hasPermission(identity, "cluster.access.manage") && (
                  <div className="action-row">
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={busy}
                      onClick={restartPlatformBootstrap}
                    >
                      {busy
                        ? "Restarting bootstrap…"
                        : row.status === "ACTIVE"
                          ? "Refresh platform services"
                          : "Restart platform bootstrap"}
                    </Button>
                  </div>
                )}
              {installerId && (
                <p className="notice">
                  {installerId.includes(":ecs:")
                    ? "Use the installer execution ID above to review ECS task logs in the customer AWS account."
                    : installerId.includes(":codebuild:") ||
                        /^[^:]+:[^:]+$/.test(installerId)
                      ? "Use the installer execution ID above to review CodeBuild events in the customer AWS account."
                      : "Review the installer execution in the customer cloud account."}
                </p>
              )}
            </section>
          )}
          {row.platform === "EKS" &&
            (storageStatus ||
              storageProvisioned ||
              (row.status === "ACTIVE" &&
                canManageStorage &&
                !configuration.ebsCsi)) && (
              <section className="panel panel-padding cluster-tab-panel cluster-tab-operations">
                <h2>EBS CSI storage</h2>
                {storageStatus === "COMPLETE" || storageProvisioned ? (
                  <p className="muted">
                    {storageManifestsPresent
                      ? "Storage manifests are in the system repository. Verify Argo CD sync and mount a test volume before migrating workloads."
                      : "Verify the GitOps StorageClass and mount a test volume before migrating workloads."}
                  </p>
                ) : storagePlanReady ? (
                  <>
                    <p className="muted">
                      {Array.isArray(storageEnrollment.addonsToCreate) &&
                      storageEnrollment.addonsToCreate.length
                        ? `Add-ons to install: ${storageEnrollment.addonsToCreate.join(", ")}.`
                        : "The plan retains the add-ons already managed by this cluster."}
                    </p>
                    <dl className="details-grid">
                      <div>
                        <dt>Approved environment revision</dt>
                        <dd>
                          {String(storageEnrollment.environmentApprovedVersion)}
                        </dd>
                      </div>
                      <div>
                        <dt>EBS CSI driver</dt>
                        <dd>{textValue(storageConfiguration.addonVersion)}</dd>
                      </div>
                      <div>
                        <dt>Pod Identity Agent</dt>
                        <dd>
                          {textValue(
                            storageConfiguration.podIdentityAgentVersion,
                            "Reuse existing agent",
                          )}
                        </dd>
                      </div>
                      <div>
                        <dt>Controller role</dt>
                        <dd className="plan-hash">
                          {textValue(storageConfiguration.controllerRoleArn)}
                        </dd>
                      </div>
                    </dl>
                  </>
                ) : storageStatus === "FAILED" ? (
                  <p className="muted">
                    The storage operation did not complete. Review the execution
                    log before requesting a new plan.
                  </p>
                ) : storageInFlight ? (
                  <p className="muted">
                    {storageStatus === "APPLYING"
                      ? "Applying the reviewed storage plan."
                      : "Checking add-ons and building a storage plan."}
                  </p>
                ) : (
                  <p className="muted">
                    Plan EBS CSI installation using the approved environment
                    settings.
                  </p>
                )}
                {storageProvisioned && (
                  <div className="cluster-actions">
                    {storageReviewUrl && (
                      <a
                        href={storageReviewUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        Open GitOps pull request
                      </a>
                    )}
                    {canOperate && (
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={busy}
                        onClick={prepareStorageGitOps}
                      >
                        {storageReviewUrl || storageManifestsPresent
                          ? "Check storage manifests"
                          : "Prepare StorageClass review"}
                      </Button>
                    )}
                  </div>
                )}
                {canManageStorage &&
                  !storageProvisioned &&
                  !storageInFlight &&
                  storageStatus !== "COMPLETE" && (
                    <div className="cluster-actions">
                      {(row.status === "ACTIVE" || storagePlanReady) && (
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={busy}
                          onClick={() => changeStoragePlan("enable")}
                        >
                          {storagePlanReady || storageStatus === "FAILED"
                            ? "Replan storage"
                            : "Plan EBS CSI"}
                        </Button>
                      )}
                      {(storagePlanReady || storageStatus === "FAILED") &&
                        !storageEnrollment.applyAttempted && (
                          <Button
                            type="button"
                            variant="secondary"
                            disabled={busy}
                            onClick={() => changeStoragePlan("cancel")}
                          >
                            Discard storage plan
                          </Button>
                        )}
                    </div>
                  )}
              </section>
            )}
          {historicalPlan &&
            (!trackedNodeGroupRequest?.providerExecutionId ||
              showSystemNodeGroupMigration ||
              showStorageExecution) && (
              <section className="panel panel-padding cluster-certification cluster-tab-panel cluster-tab-operations">
                <h2>Previous Terraform plan</h2>
                <p className="muted">
                  Historical record only. A new apply requires a newly verified
                  plan.
                </p>
                <dl className="details-grid cluster-plan-summary">
                  <div>
                    <dt>Planned resources</dt>
                    <dd>{String(planSummary.resourceCount ?? "Unknown")}</dd>
                  </div>
                  <div>
                    <dt>Validation warnings</dt>
                    <dd>{String(validation.warningCount ?? "Unknown")}</dd>
                  </div>
                  <div>
                    <dt>Blocking findings</dt>
                    <dd>
                      {String(securityScan.blockingFindings ?? "Unknown")}
                    </dd>
                  </div>
                  <div>
                    <dt>Plan SHA-256</dt>
                    <dd className="plan-hash">{row.planSha256}</dd>
                  </div>
                </dl>
              </section>
            )}
          {(["PLAN_RUNNING", "PLAN_READY"].includes(row.status) ||
            failedPlanning ||
            (storageStatus === "FAILED" &&
              storageEnrollment.failedPhase === "storage-plan")) &&
            (!trackedNodeGroupRequest?.providerExecutionId ||
              showSystemNodeGroupMigration ||
              showStorageExecution) && (
              <section className="panel panel-padding cluster-certification cluster-tab-panel cluster-tab-operations">
                <div className="cluster-review-section-heading">
                  <div>
                    <span className="eyebrow">TERRAFORM ASSURANCE</span>
                    <h2>Plan validation and certification</h2>
                    <p className="muted">
                      Apply is permitted only after the saved plan passes all
                      blocking checks.
                    </p>
                  </div>
                  <span
                    className={
                      certificationPassed
                        ? "security-chip"
                        : "security-chip needs-review"
                    }
                  >
                    {row.status === "PLAN_RUNNING"
                      ? "Checks running"
                      : certificationPassed
                        ? "Certified for apply"
                        : "Not certified"}
                  </span>
                </div>

                <div
                  className={
                    row.status === "PLAN_RUNNING"
                      ? "cluster-assurance-grid checking"
                      : "cluster-assurance-grid"
                  }
                >
                  <div
                    className={
                      planAvailable && validation.valid === true
                        ? "assurance-pass"
                        : ""
                    }
                  >
                    <Check size={20} aria-hidden="true" />
                    <span>Terraform validation</span>
                    <strong>
                      {planAvailable && validation.valid === true
                        ? "Passed"
                        : row.status === "PLAN_RUNNING"
                          ? "Running"
                          : !failedPlanning && validation.valid === false
                            ? "Not passed"
                            : "No result"}
                    </strong>
                  </div>
                  <div className={certificationPassed ? "assurance-pass" : ""}>
                    <ShieldCheck size={20} aria-hidden="true" />
                    <span>Security policy checks</span>
                    <strong>
                      {certificationPassed
                        ? "No blocking findings"
                        : row.status === "PLAN_RUNNING"
                          ? "Running"
                          : "Review required"}
                    </strong>
                  </div>
                  <div className={certificationPassed ? "assurance-pass" : ""}>
                    <Network size={20} aria-hidden="true" />
                    <span>Immutable plan artifact</span>
                    <strong>
                      {certificationPassed ? "Hash verified" : "Unverified"}
                    </strong>
                  </div>
                </div>
                {planAvailable && (
                  <>
                    <dl className="details-grid cluster-plan-summary">
                      <div>
                        <dt>Planned resources</dt>
                        <dd>
                          {String(planSummary.resourceCount ?? "Unknown")}
                        </dd>
                      </div>
                      <div>
                        <dt>Validation warnings</dt>
                        <dd>{String(validation.warningCount ?? "Unknown")}</dd>
                      </div>
                      <div>
                        <dt>Blocking findings</dt>
                        <dd>
                          {String(securityScan.blockingFindings ?? "Unknown")}
                        </dd>
                      </div>
                      <div>
                        <dt>Plan SHA-256</dt>
                        <dd className="plan-hash">{row.planSha256}</dd>
                      </div>
                    </dl>
                    {recovery && certificationPassed && (
                      <p>
                        <strong>1 replacement · 8 unchanged</strong>
                        <br />
                        Delete and recreate {String(recovery.group)} with the
                        same name. {String(recovery.fromType)} →{" "}
                        {String(recovery.toType)}. The system labels, taint and
                        capacity are retained.
                      </p>
                    )}
                    {typeof certification.policyVersion === "string" && (
                      <p>Policy {certification.policyVersion}</p>
                    )}
                    {typeof certification.runnerDigest === "string" && (
                      <p className="plan-hash">
                        Runner {certification.runnerDigest}
                      </p>
                    )}
                    <dl className="details-grid cluster-plan-summary">
                      {Object.entries(planChecks)
                        .filter(([key]) => key in checkResults)
                        .map(([key, label]) => (
                          <div key={key}>
                            <dt>{label}</dt>
                            <dd>
                              {checkResults[key] === true ? "Passed" : "Failed"}
                            </dd>
                          </div>
                        ))}
                    </dl>
                    {!certificationPassed && !failedPlanning && (
                      <p role="alert">
                        {certificationRemedy(certification.reason)}
                      </p>
                    )}
                    {clusterWarning && (
                      <div
                        className="operation-outcome operation-outcome-warning"
                        role="status"
                      >
                        {clusterWarning}
                      </div>
                    )}
                    {certificationPassed && row.status === "PLAN_READY" && (
                      <label className="plan-confirmation">
                        <input
                          type="checkbox"
                          checked={planConfirmed}
                          onChange={(event) =>
                            setReviewedPlan(
                              event.target.checked ? planIdentity : "",
                            )
                          }
                        />
                        <span>
                          I reviewed this exact plan hash and confirm it is
                          ready to apply.
                        </span>
                      </label>
                    )}
                  </>
                )}
              </section>
            )}
          {showExecutionPanel &&
            (!trackedNodeGroupRequest?.providerExecutionId ||
              showSystemNodeGroupMigration ||
              showStorageExecution) && (
              <section className="panel panel-padding execution-console cluster-tab-panel cluster-tab-operations">
                <header>
                  <div>
                    <span className="eyebrow">
                      {executionPresentation.eyebrow}
                    </span>
                    <h2>{executionTitle}</h2>
                    <p className="muted">
                      {historicalExecution
                        ? `Historical execution record. The cluster's current lifecycle state is ${clusterStatusLabel(row.status)}.`
                        : executionPresentation.description}
                    </p>
                  </div>
                  <span
                    className={`execution-state ${failure ? "failed" : logs.data?.complete ? "complete" : "running"}`}
                  >
                    <span aria-hidden="true" />
                    {failure
                      ? "Execution failed"
                      : logs.data?.complete
                        ? "Execution finished"
                        : "Live · refreshing"}
                  </span>
                </header>
                <div
                  className="execution-progress"
                  aria-label="Execution progress"
                >
                  {executionPresentation.steps.map((label, index) => {
                    const displayLabel =
                      executionOperation === "delete" &&
                      index === 2 &&
                      executionReachedTarget
                        ? "Cluster removed"
                        : label;
                    return (
                      <div
                        className={
                          index === 0 ||
                          (index === 1 &&
                            !executionFailed &&
                            (!logs.data?.complete || executionReachedTarget)) ||
                          (index === 2 && executionReachedTarget)
                            ? "complete"
                            : ""
                        }
                        key={label}
                      >
                        <span aria-hidden="true" />
                        <strong>{displayLabel}</strong>
                      </div>
                    );
                  })}
                </div>

                <details
                  className="execution-diagnostics"
                  key={row.providerExecutionId}
                  open={!failure}
                >
                  <summary>Technical execution log</summary>
                  <div className="execution-log" role="log" aria-live="polite">
                    {logs.isPending && <p>Connecting to the execution log…</p>}
                    {logs.error && <p>Live log is temporarily unavailable.</p>}
                    {logs.data?.events.map((event, index) => (
                      <p key={`${event.timestamp}-${index}`}>
                        <time>
                          {new Date(event.timestamp).toLocaleTimeString([], {
                            hour: "2-digit",
                            minute: "2-digit",
                            second: "2-digit",
                          })}
                        </time>
                        <span>{event.message}</span>
                      </p>
                    ))}
                    {logs.data && !logs.data.events.length && (
                      <p>
                        {logs.data.complete
                          ? "No events were recorded."
                          : "Waiting for the first execution event…"}
                      </p>
                    )}
                  </div>
                </details>
              </section>
            )}

          {canViewAudit && (
            <section className="panel panel-padding cluster-tab-panel cluster-tab-audit">
              <div className="cluster-review-section-heading">
                <div>
                  <span className="eyebrow">IMMUTABLE HISTORY</span>
                  <h2>Cluster audit trail</h2>
                  <p className="muted">
                    Recorded lifecycle, node-group, connector and governance
                    events with actor and correlation references.
                  </p>
                </div>
                <span className="security-chip">
                  {auditLog.data?.items.length ?? 0} events
                </span>
              </div>
              {auditLog.isPending ? (
                <Loading label="Loading audit history…" />
              ) : auditLog.error ? (
                <ErrorNotice
                  error={auditLog.error}
                  onRetry={() => auditLog.refetch()}
                />
              ) : auditLog.data?.items.length ? (
                <ol className="cluster-audit-timeline">
                  {auditLog.data.items.map((event) => (
                    <li key={event.auditId}>
                      <span
                        className="cluster-audit-marker"
                        aria-hidden="true"
                      />
                      <div className="cluster-audit-content">
                        <div>
                          <strong>
                            {event.action
                              .replace(/([a-z])([A-Z])/g, "$1 $2")
                              .replaceAll("_", " ")}
                          </strong>
                          <time>{formatDate(event.occurredAt)}</time>
                        </div>
                        <p>
                          Performed by <strong>{event.performedBy}</strong>
                        </p>
                        <small>Correlation: {event.correlationId}</small>
                      </div>
                    </li>
                  ))}
                </ol>
              ) : (
                <EmptyState title="No audit events recorded">
                  Cluster activity will appear here as governed actions occur.
                </EmptyState>
              )}
            </section>
          )}
        </main>

        {(!trackedNodeGroupRequest?.providerExecutionId ||
          showSystemNodeGroupMigration ||
          storagePlanReady) && (
          <aside
            className={`cluster-review-aside cluster-tab-panel cluster-tab-${actionPanelTab}`}
          >
            <section className="panel panel-padding cluster-action-panel">
              <span className="eyebrow">NEXT ACTION</span>
              <h2>
                {reviewNeedsGitHub
                  ? canApproveCluster
                    ? "Connect the GitHub organization"
                    : "Waiting for GitHub connection"
                  : row.status === "DRAFT"
                    ? "Submit for architecture review"
                    : row.status === "SUBMITTED"
                      ? "Begin independent review"
                      : row.status === "UNDER_REVIEW"
                        ? githubPreparationRequired
                          ? "Verify GitHub repository access"
                          : "Record review decision"
                        : row.status === "PLAN_RUNNING"
                          ? "Terraform checks are running"
                          : row.status === "PLAN_READY"
                            ? certificationPassed && !needsAccessPlan
                              ? "Confirm and apply"
                              : "Generate a certified plan"
                            : row.status === "APPLYING"
                              ? "Applying approved plan"
                              : "Request status"}
              </h2>
              <p className="muted">
                {reviewNeedsGitHub
                  ? !canApproveCluster
                    ? `A platform architect must connect ${organization} before planning.`
                    : row.status === "APPROVED"
                      ? "Sign in to GitHub as an organization owner. Connecting verifies the private repository and starts planning. Applying the plan requires a separate decision."
                      : `Sign in to GitHub as an owner of ${organization}. Install the app if prompted. Navigan checks membership and creates or verifies the private repository. Planning waits for approval.`
                  : "Comments are saved in the request audit history."}
              </p>
              {["DRAFT", "REJECTED", "SUBMITTED", "UNDER_REVIEW"].includes(
                row.status,
              ) &&
                organization && (
                  <div className="notice">
                    <strong>GitHub repository readiness</strong>
                    <p>
                      {organization}
                      {typeof systemRepository.name === "string" &&
                      systemRepository.name
                        ? `/${systemRepository.name}`
                        : ""}
                    </p>
                    <p>
                      {!githubAuthorizationRequired &&
                      systemRepository.connectionStatus === "ACTIVE" &&
                      systemRepository.ownerVerified === true
                        ? githubReady
                          ? "Repository access verified. Approval rechecks access before planning."
                          : "Organization owner authorization is recorded. Navigan prepares and verifies the repository during review."
                        : "Organization owner authorization is required before planning. The platform architect can connect during review."}
                    </p>
                    {githubReady && (
                      <p>
                        Last verified:{" "}
                        {new Date(
                          systemRepository.accessVerifiedAt as string,
                        ).toLocaleString()}
                      </p>
                    )}
                    {githubSettingsUrl && (
                      <p>
                        <a
                          href={githubSettingsUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          Open GitHub App repository access settings
                        </a>
                        . Ask the organization owner to select the exact
                        repository above, save, then recheck access in Navigan.
                      </p>
                    )}
                  </div>
                )}
              {needsAccessPlan && certificationPassed && (
                <p role="alert">
                  Automatic installer access{" "}
                  {accessProof.automatic === "DENIED"
                    ? "was denied"
                    : "is unverified"}
                  . Review the AWS account trust in Environments and generate a
                  fresh plan before applying.
                </p>
              )}
              {canCorrectInitial && (
                <InitialRequestCorrection
                  key={row.version}
                  cluster={row}
                  failedType={failedType}
                  onCorrected={async (corrected) => {
                    setError(undefined);
                    setActionComments("");
                    setReviewedPlan("");
                    const parameters = new URLSearchParams(
                      searchParams.toString(),
                    );
                    parameters.set("tab", "overview");
                    router.replace(`?${parameters.toString()}`, {
                      scroll: false,
                    });
                    // Use the saved version immediately; do not leave the failed
                    // Operations panel visible while a refetch is in flight.
                    queryClient.setQueryData(["cluster", id], corrected);
                    await queryClient.invalidateQueries({
                      queryKey: ["cluster", id],
                    });
                  }}
                />
              )}
              {actions.includes("plan") && canPlanRecovery && (
                <>
                  <label className="field">
                    Recover failed system group
                    <select
                      value={replacementType}
                      disabled={busy || !replacementOptions.length}
                      onChange={(event) =>
                        setReplacement({
                          key: replacementKey,
                          type: event.target.value,
                        })
                      }
                    >
                      <option value="">
                        {recovery
                          ? "Choose replacement type"
                          : `Keep ${failedType} (ordinary plan)`}
                      </option>
                      {replacementOptions.map((type) => (
                        <option key={type} value={type}>
                          {type}
                        </option>
                      ))}
                    </select>
                  </label>
                  <p className="muted">
                    Choose a different type from environment v
                    {row.environmentApprovedVersion} and enter a reason to plan
                    recovery. Navigan checks that{" "}
                    {String(recordedSystemGroup?.name)} failed to launch and is
                    empty. Only that group may be replaced. Applying requires a
                    separate review.
                  </p>
                  {!replacementOptions.length && (
                    <p role="alert">
                      No replacement types available from the pinned
                      environment.
                    </p>
                  )}
                </>
              )}
              {actions.length > 0 && !reviewNeedsGitHub && (
                <label className="field">
                  {actions.includes("reject")
                    ? "Review comments (required to reject)"
                    : actions.includes("delete")
                      ? "Action comments (required to delete)"
                      : "Action comments"}
                  <textarea
                    rows={4}
                    maxLength={4000}
                    value={actionComments}
                    onChange={(event) => setActionComments(event.target.value)}
                    placeholder="Add the reason, review notes, or implementation context."
                  />
                </label>
              )}
              <div className="cluster-action-buttons">
                {canApproveCluster && githubAuthorizationRequired && (
                  <button
                    type="button"
                    disabled={busy}
                    className={
                      reviewNeedsGitHub || !actions.length
                        ? "button button-primary"
                        : "button button-secondary"
                    }
                    onClick={() => void authorizeGitHubOrganization()}
                  >
                    Connect {organization}
                    {row.status === "APPROVED" ? " and start planning" : ""}
                  </button>
                )}
                {canApproveCluster && githubPreparationRequired && (
                  <Button
                    disabled={busy}
                    onClick={() => void prepareGitHubRepository()}
                  >
                    {githubAccessError
                      ? "Recheck GitHub repository access"
                      : "Prepare and verify GitHub repository"}
                  </Button>
                )}
                {canApproveCluster &&
                  row.status === "UNDER_REVIEW" &&
                  !githubAuthorizationRequired &&
                  organization &&
                  githubAccessError &&
                  error instanceof ApiError &&
                  [
                    "GITHUB_INSTALLATION_NOT_VERIFIED",
                    "GITHUB_ORGANIZATION_MISMATCH",
                    "GITHUB_APP_PERMISSIONS_INSUFFICIENT",
                    "GITHUB_AUTHORIZATION_REQUIRED",
                    "GITHUB_REGISTERED_REPOSITORY_ACCESS_FAILED",
                    "GITHUB_NEW_REPOSITORY_ACCESS_FAILED",
                    "GITHUB_REPOSITORY_PROVISIONING_FAILED",
                  ].includes(error.code) && (
                    <Button
                      variant="secondary"
                      disabled={busy}
                      onClick={() => void authorizeGitHubOrganization()}
                    >
                      Reconnect {organization}
                    </Button>
                  )}
                {reviewNeedsGitHub && actions.includes("reject") && (
                  <details>
                    <summary>Return for changes</summary>
                    <label className="field">
                      Reason for rejection *
                      <textarea
                        rows={3}
                        maxLength={4000}
                        value={actionComments}
                        onChange={(event) =>
                          setActionComments(event.target.value)
                        }
                        placeholder="Explain what needs to change."
                      />
                    </label>
                    <button
                      type="button"
                      disabled={busy || !actionComments.trim()}
                      className="button button-danger"
                      onClick={() => void act("reject")}
                    >
                      Reject
                    </button>
                  </details>
                )}
                {!reviewNeedsGitHub &&
                  actions
                    .filter(
                      (action) =>
                        action !== "approve" || !githubPreparationRequired,
                    )
                    .map((action) => (
                      <button
                        key={action}
                        disabled={
                          busy ||
                          (["reject", "delete"].includes(action) &&
                            !actionComments.trim()) ||
                          (action === "plan" &&
                            recoveryRequested &&
                            !recoveryReady) ||
                          (action === "apply" &&
                            (!planConfirmed || (!!recovery && !canOperate)))
                        }
                        className={
                          ["reject", "delete"].includes(action)
                            ? "button button-danger"
                            : "button button-primary"
                        }
                        onClick={() => void act(action)}
                      >
                        {action === "plan"
                          ? recoveryRequested
                            ? "Generate recovery plan"
                            : "Generate certified plan"
                          : action === "apply"
                            ? "Apply certified plan"
                            : action === "review"
                              ? "Start review"
                              : action === "stop"
                                ? "Stop worker capacity"
                                : action === "start"
                                  ? "Start worker capacity"
                                  : action === "delete"
                                    ? "Delete cluster"
                                    : action === "approve"
                                      ? "Approve and generate plan"
                                      : action.replace(/^./, (letter) =>
                                          letter.toUpperCase(),
                                        )}
                      </button>
                    ))}
              </div>
              {actions.length === 0 && !githubAuthorizationRequired && (
                <p className="notice">
                  {bootstrapFailed
                    ? bootstrapNextStep
                    : [
                          "PLAN_RUNNING",
                          "APPLYING",
                          "STOPPING",
                          "STARTING",
                          "DELETING",
                        ].includes(row.status)
                      ? "This page refreshes automatically as the execution progresses."
                      : "No action is currently required from your role."}
                </p>
              )}
            </section>
          </aside>
        )}
      </div>
    </div>
  );
}
