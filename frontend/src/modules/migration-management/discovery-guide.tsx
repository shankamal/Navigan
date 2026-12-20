"use client";

import { useState, type ReactNode } from "react";
import {
  Check,
  CheckCircle2,
  LoaderCircle,
  TriangleAlert,
  Radar,
  FolderOpen,
  Activity,
} from "lucide-react";
import { WorkspaceHeading } from "@/shared/components/workspace-heading";
import { chartColors } from "@/shared/components/chart-palette";
import { MigrationNavigation } from "./migration-navigation";
import type { Assessment, SourceClusterRegistration } from "./model";

import guide from "./source-guide.module.css";
import css from "./discovery-guide.module.css";

type Finding = Assessment["findings"][number];
const levels = [
  ["BLOCKER", "Blockers", chartColors.blocked],
  ["WARNING", "Warnings", chartColors.pending],
  ["INFO", "Information", chartColors.running],
] as const;

export function SeverityOverview({
  items,
  selected,
  select,
}: {
  items: Finding[];
  selected: string;
  select: (severity: string) => void;
}) {
  return (
    <section aria-label="Observations by severity" className={css.severity}>
      {levels.map(([severity, label, color]) => {
        const count = items.filter((f) => f.severity === severity).length;
        return (
          <button
            key={severity}
            type="button"
            aria-pressed={severity === selected}
            aria-label={label + " " + count + " · Filter observations"}
            onClick={() => select(selected === severity ? "" : severity)}
          >
            <span>{label}</span>
            <strong>{count}</strong>
            <span className={css.track} aria-hidden="true">
              <i
                style={{
                  width:
                    (items.length ? (100 * count) / items.length : 0) + "%",
                  background: color,
                }}
              />
            </span>
          </button>
        );
      })}
    </section>
  );
}

type Props = {
  name: string;
  customer: string;
  source?: SourceClusterRegistration;
  fresh: boolean;
  headingAction: ReactNode;
  sourceAccess: ReactNode;
  access: string;
  canAssess: boolean;
  rows: { name: string; category: string; workloads: number; claims: number }[];
  notices: ReactNode;
  actions: (inventoryView: boolean, back: () => void) => ReactNode;
  status: string;
  running: boolean;
  waiting: boolean;
  recovering: boolean;
  timedOut: boolean;
  canDiscover: boolean;
  ready: boolean;
  catalogue?: number;
  inventory?: number;
  controllers: number;
  findings: Finding[];
  groups: number;
  hasAssessment: boolean;
  view: "inventory" | "assessment";
  selectView: (view: "inventory" | "assessment") => void;
  children: ReactNode;
};

export function DiscoveryGuide(p: Props) {
  const { source, ready, running, waiting, timedOut, recovering } = p;
  const [choice, setChoice] = useState<"overview" | "results" | null>(null);
  const hasData = p.catalogue !== undefined || p.inventory !== undefined;
  const pending = running && !timedOut && !waiting && !recovering;
  const assessing = p.status === "ASSESSING";
  const canAssess = p.status === "INVENTORY_READY" && p.catalogue !== undefined;
  const view =
    choice === "results" &&
    (p.view === "assessment" ? p.hasAssessment : hasData)
      ? p.view
      : "overview";
  function inspect(next: "inventory" | "assessment") {
    p.selectView(next);
    setChoice("results");
  }
  function phaseText() {
    if (ready)
      return [
        "Inventory & assessment complete",
        "Review the findings and choose which workloads to include in migration scope.",
      ];
    if (recovering)
      return [
        "Restoring source connection",
        "Waiting for a new connector heartbeat.",
      ];
    if (waiting)
      return [
        "Waiting for source connector",
        "Check the connector before discovery can resume.",
      ];
    if (timedOut && running)
      return [
        "Check discovery status",
        "Automatic checks have paused. Retry the status check to see the latest result.",
      ];
    if (pending && assessing)
      return [
        "Source assessment in progress",
        "Collecting detailed inventory and evaluating source resources. This page updates automatically.",
      ];
    if (pending)
      return [
        "Source discovery in progress",
        "The connector is collecting the namespace catalogue. This page updates automatically.",
      ];
    if (canAssess)
      return [
        "Namespace catalogue ready",
        "Run the source assessment to collect detailed inventory and identify migration considerations.",
      ];
    if (p.canDiscover)
      return [
        "Ready for source discovery",
        "Discover namespaces first. You can review the catalogue before running the source assessment.",
      ];
    if (p.hasAssessment)
      return [
        "Review the saved assessment",
        "The latest source evidence could not be matched. Check the current inventory and source registration before selecting scope.",
      ];
    return [
      "Check discovery readiness",
      "Review the source connection, access settings and assessment status before continuing.",
    ];
  }
  const [title, hint] = phaseText();
  const positive = ready || canAssess || p.canDiscover;
  const Icon =
    pending || recovering
      ? LoaderCircle
      : positive
        ? CheckCircle2
        : TriangleAlert;
  const blockerCount = p.findings.filter(
    (f) => f.severity === "BLOCKER",
  ).length;
  const tabs = [
    ["overview", "Discovery & assessment", true],
    ["inventory", "Inventory", hasData],
    ["assessment", "Findings", p.hasAssessment],
  ] as const;
  const catalogueReady = p.catalogue !== undefined;
  const activeStep = assessing || canAssess ? 1 : 0;
  const steps = [
    [
      "Discover source inventory",
      catalogueReady
        ? "The connector returned the namespace catalogue for " +
          (source?.name ?? "this source") +
          "."
        : "Collect namespace, workload and storage counts from the source cluster.",
      catalogueReady || ready,
      p.canDiscover,
    ],
    [
      "Run source assessment",
      "Collect detailed Kubernetes resources, dependencies and assessment findings.",
      ready,
      p.canAssess && catalogueReady,
    ],
    [
      "Review the assessment",
      "Open Inventory or Findings to inspect the results before selecting workloads.",
      false,
      ready,
    ],
  ] as const;
  return (
    <div className={guide.guide} data-source-discovery>
      <WorkspaceHeading>
        <header className={guide.heading}>
          <div>
            <h1>
              {view === "inventory"
                ? "Explore source inventory"
                : "Discovery & assessment"}
            </h1>
            <p>
              {"inventory" === view
                ? "Browse application namespaces and inspect resources before choosing what to migrate."
                : "Review the catalogue and run the detailed source assessment here. Progress updates in place."}
            </p>
          </div>
          <div className={css.headerStatus}>
            {p.headingAction}
            <span role="status" title={hint} data-positive={positive}>
              <Icon
                size={16}
                className={pending || recovering ? css.spinner : undefined}
              />
              {title}
            </span>
          </div>
        </header>
      </WorkspaceHeading>
      <MigrationNavigation
        name={p.name}
        customer={p.customer}
        active={2}
        completed={p.fresh ? [1] : []}
      />
      <div className={guide.body}>
        <nav className={guide.tabs} aria-label="Discovery and assessment views">
          {tabs.map(([key, label, enabled]) => (
            <button
              key={key}
              type="button"
              disabled={!enabled}
              aria-current={view === key ? "page" : undefined}
              onClick={() =>
                key === "overview" ? setChoice("overview") : inspect(key)
              }
            >
              {key === "overview" ? (
                <Radar size={15} aria-hidden />
              ) : key === "inventory" ? (
                <FolderOpen size={15} aria-hidden />
              ) : (
                <Activity size={15} aria-hidden />
              )}
              {label}
            </button>
          ))}
        </nav>
        {p.notices}
        {view === "overview" ? (
          <div className={guide.content}>
            <section className={guide.panel} aria-label="Discovery progress">
              <div className={guide.sectionTitle}>
                <h2>
                  <Radar size={18} aria-hidden />
                  Source discovery
                </h2>
                {p.sourceAccess}
              </div>
              {(!positive || pending || recovering) && (
                <p role="status">{hint}</p>
              )}
              <ol className={css.steps}>
                {steps.map(([label, description, complete, actionable], i) => {
                  const inProgress = !complete && pending && i === activeStep;
                  const active = !complete && (inProgress || actionable);
                  return (
                    <li
                      key={label}
                      data-state={
                        complete ? "done" : active ? "active" : "pending"
                      }
                    >
                      <span aria-hidden="true">
                        {complete ? <Check size={14} /> : i + 1}
                      </span>
                      <div>
                        <strong>{label}</strong>
                        <p>{description}</p>
                      </div>
                      <small>
                        {complete
                          ? "Complete"
                          : inProgress
                            ? "In progress"
                            : actionable
                              ? i === 2
                                ? "Ready for review"
                                : "Ready to run"
                              : "Pending"}
                      </small>
                    </li>
                  );
                })}
              </ol>
              <div className={guide.sectionTitle}>
                <h3 className={guide.withIcon}>
                  <FolderOpen size={16} aria-hidden />
                  Namespace catalogue
                </h3>
                <button
                  type="button"
                  onClick={() => inspect("inventory")}
                  disabled={!hasData}
                >
                  View all namespaces
                </button>
              </div>
              {catalogueReady && p.rows.length ? (
                <>
                  <div className={guide.tableWrap}>
                    <table className={guide.table}>
                      <thead>
                        <tr>
                          <th>Namespace</th>
                          <th>Category</th>
                          <th>Workloads</th>
                          <th>Storage claims</th>
                        </tr>
                      </thead>
                      <tbody>
                        {p.rows.slice(0, 5).map((row) => (
                          <tr key={row.name}>
                            <th scope="row">{row.name}</th>
                            <td>{row.category}</td>
                            <td>{row.workloads}</td>
                            <td>{row.claims}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className={css.caption}>
                    Showing {Math.min(5, p.rows.length)} of {p.rows.length}{" "}
                    namespaces.{" "}
                    {p.inventory === undefined
                      ? "Detailed inventory follows the assessment."
                      : "Open Inventory for resource details."}
                  </p>
                </>
              ) : (
                <p>
                  {catalogueReady
                    ? "No namespaces were returned."
                    : "Namespace counts will appear after discovery."}
                </p>
              )}
              {ready && (
                <details className={css.summary}>
                  <summary>Assessment summary</summary>
                  <h3>Evidence for scope selection</h3>
                  <dl className={guide.checks}>
                    {[
                      ["Namespaces", p.catalogue ?? "Not reported"],
                      ["Workload controllers", p.controllers],
                      ["Resources collected", p.inventory],
                      ["Finding observations", p.findings.length],
                      ["Issue groups", p.groups],
                      ["Blockers", blockerCount],
                    ].map(([label, count]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>{count}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
            </section>
            <aside className={guide.side}>
              <section className={guide.panel}>
                <h2>
                  <Activity size={18} aria-hidden />
                  Discovery status
                </h2>
                <dl className={guide.facts}>
                  <div>
                    <dt>Source</dt>
                    <dd>{source?.name ?? "Unavailable"}</dd>
                  </div>
                  <div>
                    <dt>Heartbeat</dt>
                    <dd className={p.fresh ? css.verified : undefined}>
                      {p.fresh ? "Current" : "Unverified"}
                    </dd>
                  </div>
                  <div>
                    <dt>Access</dt>
                    <dd
                      className={
                        p.access === "Verified" ? css.verified : undefined
                      }
                    >
                      {p.access}
                    </dd>
                  </div>
                  <div>
                    <dt>Catalogue</dt>
                    <dd className={catalogueReady ? css.verified : undefined}>
                      {catalogueReady ? "Received" : "Pending"}
                    </dd>
                  </div>
                  <div>
                    <dt>Assessment</dt>
                    <dd>
                      {ready
                        ? "Complete"
                        : pending && assessing
                          ? "Assessing"
                          : p.canAssess && catalogueReady
                            ? "Ready to run"
                            : p.hasAssessment
                              ? "Review evidence"
                              : "Pending"}
                    </dd>
                  </div>
                </dl>
                {source && (
                  <details>
                    <summary>Source details</summary>
                    <dl className={guide.facts}>
                      <div>
                        <dt>Distribution</dt>
                        <dd>{source.distribution || "Not reported"}</dd>
                      </div>
                      <div>
                        <dt>Location</dt>
                        <dd>
                          {source.locationType === "ON_PREMISES"
                            ? "On-premises"
                            : [source.cloudProvider, source.region]
                                .filter(Boolean)
                                .join(" · ") || "Not reported"}
                        </dd>
                      </div>
                      <div>
                        <dt>Delivery</dt>
                        <dd>
                          {{
                            AWS_SSM: "AWS Systems Manager",
                            MANUAL_HELM: "Helm",
                            GITOPS: "GitOps",
                          }[source.deliveryMethod] ?? "Not reported"}
                        </dd>
                      </div>
                    </dl>
                  </details>
                )}
              </section>
              <div className={guide.tip}>
                <strong>
                  {ready ? "Review the assessment" : "While discovery runs"}
                </strong>
                <p>
                  {ready
                    ? hint
                    : "Progress refreshes automatically. If a check fails or times out, use Retry status check to refresh the result."}
                </p>
              </div>
            </aside>
          </div>
        ) : (
          <section className={css.results} aria-label="Discovery results">
            {p.children}
          </section>
        )}
        <div className={css.controls}>
          {p.actions(view === "inventory", () => setChoice("overview"))}
        </div>
      </div>
    </div>
  );
}
