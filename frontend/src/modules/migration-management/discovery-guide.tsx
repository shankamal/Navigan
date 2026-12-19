"use client";

import { useState, type ReactNode } from "react";
import {
  Activity,
  Boxes,
  Check,
  CheckCircle2,
  ClipboardCheck,
  Eye,
  FolderSearch,
  ListChecks,
  LoaderCircle,
  Network,
  TriangleAlert,
} from "lucide-react";
import { WorkspaceHeading } from "@/shared/components/workspace-heading";
import { chartColors } from "@/shared/components/chart-palette";
import { migrationWorkflowSteps } from "./migration-workflow";
import type { Assessment, SourceClusterRegistration } from "./model";
import { PlatformIcon } from "./platform-icon";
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
  notices: ReactNode;
  actions: ReactNode;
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

const steps = [
  [
    FolderSearch,
    "Namespace catalogue",
    "List namespaces and count workloads, services and storage claims.",
  ],
  [
    Boxes,
    "Detailed source inventory",
    "Collect resource definitions and identify shared dependencies.",
  ],
  [
    ListChecks,
    "Source assessment",
    "Group findings by severity and review recommended actions.",
  ],
] as const;

export function DiscoveryGuide(p: Props) {
  const { source, ready, running, waiting, timedOut, recovering } = p;
  const [choice, setChoice] = useState<
    "overview" | "results" | "summary" | null
  >(null);
  const hasData = p.catalogue !== undefined || p.inventory !== undefined;
  const pending = running && !timedOut && !waiting && !recovering;
  const assessing = p.status === "ASSESSING";
  const canAssess = p.status === "INVENTORY_READY" && p.catalogue !== undefined;
  function selectedView() {
    if (choice === "summary" && ready) return "summary";
    if (choice === "overview") return "overview";
    if (choice === "results" && p.view === "assessment" && p.hasAssessment)
      return "assessment";
    if (hasData && (choice === "results" || (!running && (canAssess || ready))))
      return "inventory";
    return "overview";
  }
  const view = selectedView();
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
  const showOverview = view === "overview" || view === "summary";
  const tabs = [
    ["overview", "Discovery", true],
    ["inventory", "Inventory", hasData],
    [
      "assessment",
      p.hasAssessment ? "Assessment (" + p.findings.length + ")" : "Assessment",
      p.hasAssessment,
    ],
    ["summary", "Summary", ready],
  ] as const;
  const banner = (
    <div
      role="status"
      className={
        pending || recovering
          ? guide.note
          : positive
            ? guide.success
            : guide.warning
      }
    >
      <Icon
        className={pending || recovering ? css.spinner : undefined}
        size={20}
        aria-hidden="true"
      />
      <div>
        <strong>{title}</strong>
        <p>{hint}</p>
      </div>
    </div>
  );
  return (
    <div className={guide.guide} data-source-discovery>
      <WorkspaceHeading>
        <header className={guide.heading}>
          <div>
            <h1>Discovery &amp; assessment</h1>
            <p>
              Inspect the source cluster and review findings before choosing
              migration scope.
            </p>
          </div>
          {p.headingAction}
        </header>
      </WorkspaceHeading>
      <aside
        className={`${guide.rail} ${css.workspaceRail}`}
        aria-label="Migration workspace"
      >
        <small>Migration workspace</small>
        <strong>{p.name}</strong>
        <p>{p.customer}</p>
        <ol aria-label="Migration workflow">
          {migrationWorkflowSteps.map((label, i) => (
            <li key={label} aria-current={i === 1 ? "step" : undefined}>
              <span className={i === 0 && p.fresh ? css.done : undefined}>
                {i === 0 && p.fresh ? (
                  <Check size={15} aria-label="Verified" />
                ) : (
                  i + 1
                )}
              </span>
              {label}
            </li>
          ))}
        </ol>
      </aside>
      <div className={guide.body}>
        <nav className={guide.tabs} aria-label="Discovery and assessment views">
          {tabs.map(([key, label, enabled]) => (
            <button
              key={key}
              type="button"
              disabled={!enabled}
              aria-current={view === key ? "page" : undefined}
              onClick={() => {
                if (key === "inventory" || key === "assessment") {
                  p.selectView(key);
                  setChoice("results");
                } else setChoice(key);
              }}
            >
              {label}
            </button>
          ))}
        </nav>
        {p.notices}
        {showOverview ? (
          <div className={guide.content}>
            <section
              className={guide.panel}
              aria-label={
                view === "summary" ? "Discovery summary" : "Discovery progress"
              }
            >
              {banner}
              {view === "summary" ? (
                <>
                  <h3>Evidence for scope selection</h3>
                  <dl className={guide.checks}>
                    {[
                      ["Namespaces", p.catalogue ?? "Not reported"],
                      ["Workload controllers", p.controllers],
                      ["Resources collected", p.inventory],
                      ["Finding observations", p.findings.length],
                      ["Issue groups", p.groups],
                    ].map(([label, count]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>{count}</dd>
                      </div>
                    ))}
                  </dl>
                  <div className={blockerCount ? guide.warning : guide.note}>
                    <ClipboardCheck size={19} />
                    <div>
                      <strong>
                        {blockerCount
                          ? blockerCount === 1
                            ? "1 blocker observation to review"
                            : blockerCount + " blocker observations to review"
                          : "Next step • Migration scope"}
                      </strong>
                      <p>
                        Confirm workload ownership and shared dependencies.
                        Target compatibility is checked separately.
                      </p>
                    </div>
                  </div>
                </>
              ) : (
                <>
                  <h3>Discovery steps</h3>
                  <ol className={css.steps}>
                    {steps.map(([Step, label, description], i) => {
                      const complete = [
                        p.catalogue !== undefined,
                        p.inventory !== undefined,
                        ready,
                      ][i];
                      const active =
                        !complete &&
                        pending &&
                        i ===
                          (assessing ? (p.inventory === undefined ? 1 : 2) : 0);
                      return (
                        <li
                          key={label}
                          data-state={
                            complete ? "done" : active ? "active" : "pending"
                          }
                        >
                          <span>
                            <Step size={19} />
                          </span>
                          <div>
                            <strong>{label}</strong>
                            <p>{description}</p>
                          </div>
                          <small>
                            {complete ? (
                              <Check size={14} />
                            ) : active ? (
                              <Activity size={14} />
                            ) : null}
                            {complete
                              ? "Complete"
                              : active
                                ? "In progress"
                                : "Pending"}
                          </small>
                        </li>
                      );
                    })}
                  </ol>
                </>
              )}
            </section>
            <div className={guide.side}>
              <section className={guide.panel} aria-label="Source details">
                <h2>
                  <Network size={18} />
                  Source details
                </h2>
                {source ? (
                  <>
                    <div className={css.cluster}>
                      <PlatformIcon
                        platform={
                          source.distribution?.includes("kubeadm")
                            ? "KUBERNETES"
                            : source.distribution || "OTHER"
                        }
                        size="summary"
                      />
                      <strong>{source.name}</strong>
                    </div>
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
                      <div>
                        <dt>Heartbeat</dt>
                        <dd className={p.fresh ? css.verified : undefined}>
                          {p.fresh ? "Verified" : "Awaiting verification"}
                        </dd>
                      </div>
                    </dl>
                  </>
                ) : (
                  <p>Source details unavailable.</p>
                )}
              </section>
              <div className={guide.hint}>
                <Eye size={18} />
                <div>
                  <strong>Read-only discovery</strong>
                  <p>
                    Only sanitized metadata is collected. Credentials, secret
                    values and application data stay at the source.
                  </p>
                </div>
              </div>
            </div>
          </div>
        ) : (
          <section className={css.results} aria-label="Discovery results">
            {(!ready || view === "inventory") && banner}
            {p.children}
          </section>
        )}
        <div className={css.controls}>{p.actions}</div>
      </div>
    </div>
  );
}
