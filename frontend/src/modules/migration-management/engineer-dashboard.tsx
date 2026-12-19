import {
  ArrowRight,
  BriefcaseBusiness,
  ChartPie,
  ChevronRight,
  CircleAlert,
  Layers,
  SquareCheck,
} from "lucide-react";
import { categoryColors, chartColors } from "@/shared/components/chart-palette";
import { SummaryDonut } from "@/shared/components/summary-donut";
import { useMigration, useSourceClusters } from "./hooks";
import type { MigrationSummary } from "./model";
import { PlatformIcon } from "./platform-icon";
import layout from "./migration-overview.module.css";
import styles from "./engineer-dashboard.module.css";

export const scopes = {
  all: "All assessments",
  mine: "My work",
  review: "Awaiting review",
  archived: "Archived",
  ready: "Ready for me",
  attention: "Needs attention",
};
export type Scope = keyof typeof scopes;
const tabs = ["all", "mine", "review", "archived"] as const;
const queues = [
  { key: "ready", icon: SquareCheck },
  { key: "review", icon: Layers },
  { key: "attention", icon: CircleAlert },
] as const;

// Keep the persisted governance status for actions, approvals and audit history.
export type DashboardItem = MigrationSummary & { displayStatus: string };
const states: Record<string, [string, string]> = {
  WORKLOADS_MIGRATED: ["Workload migration", "View verification"],
  DRAFT: ["Source connection", "Continue assessment"],
  SOURCE_ENROLLMENT_PENDING: ["Source connection", "Check connector"],
  INVENTORY_DISCOVERING: ["Discovery", "View progress"],
  INVENTORY_READY: ["Discovery", "Review inventory"],
  DISCOVERY_PENDING: ["Discovery", "View progress"],
  DISCOVERING: ["Discovery", "View progress"],
  ASSESSING: ["Assessment", "View progress"],
  ASSESSMENT_READY: ["Assessment", "View report"],
  SUBMITTED: ["Review & approval", "Track review"],
  UNDER_REVIEW: ["Review & approval", "Track review"],
  APPROVED: ["Review & approval", "View report"],
  REJECTED: ["Review & approval", "Review findings"],
  FAILED: ["Assessment", "View details"],
  CANCELLED: ["Archived", "View record"],
};
export function stageInfo(status: string) {
  return Object.hasOwn(states, status)
    ? states[status]
    : ["Other", "Open assessment"];
}
export function inScope(item: DashboardItem, scope: Scope, subject?: string) {
  const mine = Boolean(subject && item.createdBy === subject);
  switch (scope) {
    case "all":
      return true;
    case "mine":
      return mine && item.status !== "CANCELLED";
    case "review":
      return ["SUBMITTED", "UNDER_REVIEW"].includes(item.status);
    case "archived":
      return item.status === "CANCELLED";
    case "ready":
      return (
        mine &&
        item.displayStatus !== "WORKLOADS_MIGRATED" &&
        ["DRAFT", "INVENTORY_READY", "ASSESSMENT_READY"].includes(item.status)
      );
    case "attention":
      return ["REJECTED", "FAILED"].includes(item.status);
  }
}
const platforms: Record<string, string> = {
  SELF_MANAGED_KUBERNETES: "Self-managed Kubernetes",
  KUBERNETES: "Kubernetes",
  EKS: "Amazon EKS",
  AMAZON_EKS: "Amazon EKS",
  ECS: "Amazon ECS",
  AKS: "Azure AKS",
  AZURE_AKS: "Azure AKS",
  GKE: "Google GKE",
  OPENSHIFT: "OpenShift",
  RED_HAT_OPENSHIFT: "Red Hat OpenShift",
  UNSELECTED: "Not selected",
  UNASSIGNED: "Not selected",
  UNKNOWN: "Unknown",
};
export function platformName(value: string) {
  return Object.hasOwn(platforms, value)
    ? platforms[value]
    : value.replaceAll("_", " ");
}
function Endpoint({ name, platform }: { name?: string; platform: string }) {
  return (
    <div className={styles.endpoint}>
      <PlatformIcon platform={platform} size="summary" />
      <div>
        <strong>{name || platformName(platform)}</strong>
        {name && <small>{platformName(platform)}</small>}
      </div>
    </div>
  );
}
function text(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

// Only mounted for the current list page. Reuse the application's authorized
// queries and their shared cache. Never infer a cluster name from its platform.
export function ClusterPath({ item }: { item: MigrationSummary }) {
  const detail = useMigration(item.migrationId);
  const current = detail.data;
  const match =
    !detail.isError &&
    current?.customerId === item.customerId &&
    current.migrationId === item.migrationId &&
    current.version === item.version
      ? current
      : undefined;
  const source = match?.sourceConfiguration;
  const target = match?.targetConfiguration;
  const sourceId = text(source?.sourceClusterId);
  const sources = useSourceClusters(sourceId ? item.customerId : "");
  const registration =
    !sources.isError && sourceId
      ? sources.data?.items.find(
          (s) =>
            s.customerId === item.customerId && s.sourceClusterId === sourceId,
        )
      : undefined;
  const sourceName = registration?.name || text(source?.clusterName);
  const targetName = text(target?.clusterName);
  return (
    <div className={styles.path}>
      <Endpoint name={sourceName} platform={item.sourcePlatform} />
      <ArrowRight aria-hidden="true" size={16} />
      {target && !targetName && !text(target.clusterId) ? (
        <span>Not selected</span>
      ) : (
        <Endpoint name={targetName} platform={item.targetPlatform} />
      )}
    </div>
  );
}

const segments = [
  { label: "In progress", color: chartColors.running },
  { label: "Approved", color: chartColors.ready },
  { label: "In review", color: chartColors.pending },
  { label: "Blocked", color: chartColors.blocked },
  { label: "Archived", color: chartColors.draft },
  { label: "Other", color: chartColors.unknown },
  { label: "Workloads Migrated", color: chartColors.teal },
];
function segment(item: DashboardItem) {
  if (item.displayStatus === "WORKLOADS_MIGRATED") return 6;
  if (item.status === "APPROVED") return 1;
  if (inScope(item, "review")) return 2;
  if (inScope(item, "attention")) return 3;
  if (inScope(item, "archived")) return 4;
  return Object.hasOwn(states, item.status) ? 0 : 5;
}

export function EngineerSummary({
  items,
  scope,
  subject,
  selectScope,
  unavailable,
}: {
  items: DashboardItem[];
  scope: Scope;
  subject?: string;
  selectScope: (scope: Scope) => void;
  unavailable: boolean;
}) {
  const status = segments
    .map((s, i) => ({
      ...s,
      count: items.filter((m) => segment(m) === i).length,
    }))
    .filter((s) => s.count);
  const counts = new Map<string, number>();
  for (const item of items)
    counts.set(item.sourcePlatform, (counts.get(item.sourcePlatform) ?? 0) + 1);
  const sources = [...counts].sort((a, b) => b[1] - a[1]);
  return (
    <>
      <div className={styles.tabs} role="group" aria-label="Assessment views">
        {tabs.map((key) => (
          <button
            key={key}
            type="button"
            aria-pressed={scope === key}
            onClick={() => selectScope(key)}
          >
            {scopes[key]}
          </button>
        ))}
      </div>
      {!unavailable && (
        <section
          className={`${layout.summary} ${styles.summary}`}
          aria-label="Migration portfolio metrics for all assessments in the current group"
        >
          <section className={layout.summaryCard}>
            <header>
              <ChartPie size={17} aria-hidden="true" />
              <h2>Assessment status</h2>
            </header>
            <div className={`${layout.chartBody} ${styles.chart}`}>
              <SummaryDonut
                total={items.length}
                center={String(items.length)}
                caption="assessments"
                values={status.map((s) => s.count)}
                colors={status.map((s) => s.color)}
                label={`Assessment status. ${status.map((s) => s.label + ": " + s.count).join(", ")}. Total: ${items.length}`}
              />
              {items.length > 0 && (
                <ul className={layout.legend}>
                  {status.map((s) => (
                    <li key={s.label}>
                      <span
                        className={layout.swatch}
                        style={{ backgroundColor: s.color }}
                      />
                      {s.label}
                      <strong>{s.count}</strong>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>
          <section className={layout.summaryCard}>
            <header>
              <Layers size={17} aria-hidden="true" />
              <h2>Source platforms</h2>
            </header>
            {sources.length === 0 ? (
              <p>No sources yet.</p>
            ) : (
              <ul
                className={styles.sources}
                aria-label="Source platform counts"
              >
                {sources.map(([platform, count], index) => (
                  <li key={platform}>
                    <PlatformIcon size="summary" platform={platform} />
                    <span>{platformName(platform)}</span>
                    <span className={styles.track} aria-hidden="true">
                      <span
                        style={{
                          width: (100 * count) / items.length + "%",
                          backgroundColor:
                            categoryColors[index % categoryColors.length],
                        }}
                      />
                    </span>
                    <strong>{count}</strong>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section className={layout.summaryCard}>
            <header>
              <BriefcaseBusiness size={17} aria-hidden="true" />
              <h2>My work</h2>
            </header>
            <div className={styles.queues}>
              {queues.map(({ key, icon: Icon }) => {
                const count = items.filter((m) =>
                  inScope(m, key, subject),
                ).length;
                return (
                  <button
                    aria-label={`${scopes[key]} ${count}`}
                    key={key}
                    type="button"
                    aria-pressed={scope === key}
                    onClick={() => selectScope(key)}
                  >
                    <Icon size={18} aria-hidden="true" />
                    {scopes[key]}
                    <strong>{count}</strong>
                    <ChevronRight size={15} aria-hidden="true" />
                  </button>
                );
              })}
            </div>
          </section>
        </section>
      )}
    </>
  );
}
