"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Download,
  Search,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { useAuth } from "@/shared/auth/auth-provider";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Loading,
  PageHeading,
  Pagination,
  formatDateTime,
} from "@/shared/components/ui";
import { environments } from "../services/environments";
import {
  useBootstrapRemediation,
  useBootstrapRemediations,
} from "../hooks/queries";
import type {
  BootstrapRemediation,
  BootstrapRemediationFilters,
} from "../model/types";
import { requestedResourceVariables } from "./aws-discovery-panel";
import { GovernedBootstrap } from "./governed-bootstrap";

const statusLabels: Record<BootstrapRemediation["status"], string> = {
  REQUESTED: "Awaiting review",
  APPROVED: "Approved for plan",
  REJECTED: "Rejected",
  PLAN_RUNNING: "Plan running",
  PLAN_READY: "Plan ready",
  APPLY_RUNNING: "Apply running",
  COMPLETED: "Completed",
  FAILED: "Failed",
};

function StatusBadge({ status }: { status: BootstrapRemediation["status"] }) {
  return (
    <span className={`status-badge status-${status.toLowerCase()}`}>
      {statusLabels[status]}
    </span>
  );
}

export function BootstrapRemediationQueue() {
  const { identity } = useAuth();
  const [filters, setFilters] = useState<BootstrapRemediationFilters>({
    page: 0,
    pageSize: 20,
    status: "REQUESTED",
  });
  const [search, setSearch] = useState("");
  const query = useBootstrapRemediations(
    filters,
    identity?.roles.includes("PLATFORM_ARCHITECT") === true,
  );

  useEffect(() => {
    const timer = setTimeout(
      () =>
        setFilters((old) => ({
          ...old,
          page: 0,
          search: search.trim() || undefined,
        })),
      300,
    );
    return () => clearTimeout(timer);
  }, [search]);

  if (!identity?.roles.includes("PLATFORM_ARCHITECT")) {
    return (
      <EmptyState title="Platform Architect access required">
        Bootstrap remediation approvals require an independent Platform
        Architect review.
      </EmptyState>
    );
  }

  return (
    <>
      <PageHeading
        title="Bootstrap Approvals"
        description="Review requests for planning and certified changes for execution."
      />
      <section className="panel">
        <div className="list-heading">
          <div>
            <h2>Remediation request queue</h2>
            <p className="muted">Governed remediation</p>
            <p className="muted">
              Planning and execution have separate decisions. Approving either
              decision leaves AWS unchanged.
            </p>
          </div>
        </div>
        <div className="filter-bar">
          <label className="search-field">
            <Search size={18} aria-hidden="true" />
            <span className="sr-only">Search remediation requests</span>
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search request, customer, or AWS account"
            />
          </label>
          <label className="filter-field">
            <span className="sr-only">Filter by status</span>
            <select
              value={filters.status ?? ""}
              onChange={(event) =>
                setFilters((old) => ({
                  ...old,
                  page: 0,
                  status:
                    (event.target.value as BootstrapRemediation["status"]) ||
                    undefined,
                }))
              }
            >
              <option value="">All statuses</option>
              {Object.entries(statusLabels).map(([value, label]) => (
                <option value={value} key={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        </div>
        {query.isPending ? (
          <Loading label="Loading remediation requests…" />
        ) : query.isError ? (
          <div className="panel-padding">
            <ErrorNotice error={query.error} onRetry={() => query.refetch()} />
          </div>
        ) : query.data.items.length === 0 ? (
          <EmptyState
            icon={<ShieldAlert size={28} />}
            title="No matching requests"
          >
            There are no bootstrap remediation requests in this view.
          </EmptyState>
        ) : (
          <>
            <div className="table-scroll">
              <table className="customer-table">
                <thead>
                  <tr>
                    <th>Request</th>
                    <th>Customer account</th>
                    <th>Resources</th>
                    <th>Status</th>
                    <th>Requested</th>
                  </tr>
                </thead>
                <tbody>
                  {query.data.items.map((item) => (
                    <tr key={item.requestId}>
                      <td>
                        <Link
                          href={`/environments/remediations/${item.requestId}`}
                        >
                          <strong>{item.requestId}</strong>
                        </Link>
                        <div className="metadata">{item.region}</div>
                        {item.dedicatedEnvironment && (
                          <div>
                            {item.dedicatedEnvironment} ·{" "}
                            {item.dedicatedApply
                              ? item.executionStatus === "PLAN_READY"
                                ? "Execution review"
                                : "Dedicated resources"
                              : "Plan only"}
                          </div>
                        )}
                      </td>
                      <td>
                        {item.customerName || item.customerId}
                        <div className="metadata">{item.accountId}</div>
                      </td>
                      <td>{item.missingResources.length} requested</td>
                      <td>
                        {item.executionStatus === "FRESH_PLAN_REQUESTED" ? (
                          <span className="status-badge status-requested">
                            Fresh plan review
                          </span>
                        ) : item.executionStatus ===
                          "OWNERSHIP_REVIEW_PENDING" ? (
                          <span className="status-badge status-requested">
                            Ownership review
                          </span>
                        ) : (
                          <StatusBadge
                            status={
                              item.executionStatus === "PLAN_READY"
                                ? "PLAN_READY"
                                : item.status
                            }
                          />
                        )}
                      </td>
                      <td>{formatDateTime(item.requestedAt)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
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
    </>
  );
}

export function BootstrapRemediationDetails({
  requestId,
}: {
  requestId: string;
}) {
  const { identity } = useAuth();
  const cache = useQueryClient();
  const query = useBootstrapRemediation(requestId);
  const [reason, setReason] = useState("");
  const mutation = useMutation({
    mutationFn: (decision: "approve" | "reject") =>
      environments.decideBootstrapRemediation(
        requestId,
        decision,
        { version: query.data!.version, reason: reason.trim() || undefined },
        { key: crypto.randomUUID() },
      ),
    onSuccess: (value) => {
      cache.setQueryData(["bootstrap-remediation", requestId], value);
      void cache.invalidateQueries({ queryKey: ["bootstrap-remediations"] });
    },
  });

  if (!identity?.roles.includes("PLATFORM_ARCHITECT")) {
    return (
      <EmptyState title="Platform Architect access required">
        This request requires an independent Platform Architect reviewer.
      </EmptyState>
    );
  }
  if (query.isPending) return <Loading label="Loading remediation request…" />;
  if (query.isError)
    return <ErrorNotice error={query.error} onRetry={() => query.refetch()} />;

  const item = query.data;
  const ownRequest = item.requestedBy === identity.subject;
  const pending = item.status === "REQUESTED";
  const submit = (decision: "approve" | "reject") => (event: FormEvent) => {
    event.preventDefault();
    mutation.mutate(decision);
  };
  const downloadRequestedVariables = () => {
    const body = {
      region: item.region,
      customer_id: item.customerId,
      customer_account_id: item.accountId,
      ...requestedResourceVariables(item.desiredResources),
    };
    const blob = new Blob([JSON.stringify(body, null, 2) + "\n"], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `navigan-${item.requestId}.auto.tfvars.json`;
    anchor.click();
    URL.revokeObjectURL(url);
  };

  return (
    <>
      <PageHeading
        eyebrow="BOOTSTRAP REMEDIATION"
        title={item.requestId}
        description="Independent review of proposed customer-account prerequisites."
        action={<StatusBadge status={item.status} />}
      />
      <div className="remediation-detail-grid">
        <section className="panel panel-padding">
          <h2>
            {item.dedicatedEnvironment
              ? "Dedicated plan for " + item.dedicatedEnvironment
              : "Requested account changes"}
          </h2>
          <p className="muted">
            Customer: {item.customerName || item.customerId} · AWS account{" "}
            {item.accountId} · {item.region}
          </p>
          <div className="remediation-resource-list">
            {item.missingResources.map((resource, index) => (
              <article key={`${resource}-${index}`}>
                <CheckCircle2 size={20} aria-hidden="true" />
                <div>
                  <strong>{resource}</strong>
                  <p>
                    {item.requestedActions[index] ||
                      "Create and validate this prerequisite."}
                  </p>
                  {item.desiredResources[resource] && (
                    <p>
                      Requested name:{" "}
                      <code>{item.desiredResources[resource]}</code>
                    </p>
                  )}
                </div>
              </article>
            ))}
          </div>
          <dl className="remediation-audit-grid">
            <div>
              <dt>Requested by</dt>
              <dd>{item.requestedBy}</dd>
            </div>
            <div>
              <dt>Confirmed at</dt>
              <dd>{formatDateTime(item.confirmedAt)}</dd>
            </div>
            <div>
              <dt>Discovery role</dt>
              <dd className="break-all">{item.discoveryRoleArn}</dd>
            </div>
            <div>
              <dt>Correlation ID</dt>
              <dd className="break-all">{item.correlationId}</dd>
            </div>
          </dl>
          {!item.dedicatedEnvironment &&
            [
              "PLAN_RUNNING",
              "PLAN_READY",
              "APPLY_RUNNING",
              "COMPLETED",
            ].includes(item.status) && (
              <div className="form-actions">
                <a
                  className="button button-secondary"
                  href="/downloads/navigan-aws-customer-bootstrap-v1.1.9.zip"
                  download
                >
                  <Download size={16} aria-hidden="true" />
                  Download bootstrap v1.1.9
                </a>
                <Button
                  type="button"
                  variant="secondary"
                  onClick={downloadRequestedVariables}
                >
                  <Download size={16} aria-hidden="true" />
                  Download approved names
                </Button>
              </div>
            )}
        </section>
        <aside className="panel panel-padding remediation-decision">
          <p className="eyebrow">DECISION GATE</p>
          <h2>
            {item.dedicatedApply && !pending
              ? "Dedicated resource approval"
              : "Authorize Terraform planning"}
          </h2>
          <p>
            {item.dedicatedApply
              ? "Planning requires a separate decision from applying the certified changes. The customer must authorize each step. Shared access is excluded."
              : item.dedicatedEnvironment
                ? "Approve planning for only these missing resources. Shared access and execution are excluded."
                : "Approval records permission to prepare a Terraform plan. It does not launch a plan or apply AWS changes. A separate certified-plan gate is required before execution."}
          </p>
          {ownRequest && (
            <div className="notice notice-error">
              <XCircle size={20} />
              <div>
                <strong>Independent reviewer required</strong>
                <p>You cannot approve a request you submitted.</p>
              </div>
            </div>
          )}
          {pending && !ownRequest ? (
            <form>
              <label className="field">
                <span>Decision reason</span>
                <textarea
                  value={reason}
                  onChange={(event) => setReason(event.target.value)}
                  placeholder="Record review evidence or rejection guidance"
                  maxLength={2000}
                />
              </label>
              {mutation.isError && <ErrorNotice error={mutation.error} />}
              <div className="form-actions">
                <Button
                  variant="danger"
                  disabled={mutation.isPending || !reason.trim()}
                  onClick={submit("reject")}
                >
                  Reject
                </Button>
                <Button
                  disabled={mutation.isPending}
                  onClick={submit("approve")}
                >
                  Approve for plan
                </Button>
              </div>
            </form>
          ) : (
            <div className="remediation-decision-record">
              <strong>{statusLabels[item.status]}</strong>
              <p>{item.decisionReason || "No decision reason recorded."}</p>
              {item.decidedBy && (
                <span>
                  {item.decidedBy} · {formatDateTime(item.decidedAt)}
                </span>
              )}
            </div>
          )}
          {(item.status === "APPROVED" ||
            (item.dedicatedEnvironment && item.status === "COMPLETED")) && (
            <GovernedBootstrap
              key={item.requestId}
              dedicatedEnvironment={item.dedicatedEnvironment}
              requestId={item.requestId}
              mode="architect"
              accountId={item.accountId}
              region={item.region}
              requester={item.requestedBy}
              reviewer={identity.subject}
              fallback={
                <div className="form-actions">
                  <a
                    className="button button-secondary"
                    href="/downloads/navigan-aws-customer-bootstrap-v1.1.9.zip"
                    download
                  >
                    <Download size={16} aria-hidden="true" />
                    Download bootstrap v1.1.9
                  </a>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={downloadRequestedVariables}
                  >
                    <Download size={16} aria-hidden="true" />
                    Download approved names
                  </Button>
                </div>
              }
            />
          )}
        </aside>
      </div>
    </>
  );
}
