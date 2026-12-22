"use client";

import { IntentLink as Link } from "@/shared/components/intent-link";
import { useMemo, useState } from "react";
import {
  ArrowRight,
  Boxes,
  CheckCircle2,
  CircleAlert,
  Clock3,
  Copy,
  FileText,
  FileChartColumn,
  ListChecks,
  List,
  Columns3,
  MoreVertical,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Users,
  XCircle,
  Trash2,
} from "lucide-react";

import { useAuth } from "@/shared/auth/auth-provider";
import {
  hasPermission,
  isMigrationPreviewEnabled,
} from "@/shared/auth/permissions";
import { normalizeApiError } from "@/shared/api/client";
import { Button, Modal, PageHeading, Pagination } from "@/shared/components/ui";
import {
  useCancelMigration,
  useDeleteMigrationAssessment,
  useMigrations,
} from "./hooks";
import styles from "./migration-management.module.css";
import { PlatformIcon } from "./platform-icon";
import { MigrationPortfolioSummary } from "./migration-portfolio-summary";
import overview from "./migration-overview.module.css";

import {
  ClusterPath,
  EngineerSummary,
  inScope,
  scopes,
  stageInfo,
  platformName,
  type Scope,
} from "./engineer-dashboard";
import { useDashboardRuntime } from "./dashboard-runtime";
import dashboard from "./engineer-dashboard.module.css";

const pageSize = 5;
const lifecycle = [
  {
    label: "Draft",
    statuses: ["DRAFT", "SOURCE_ENROLLMENT_PENDING"],
    icon: FileText,
    tone: "draft",
  },
  {
    label: "Discovering",
    statuses: ["INVENTORY_DISCOVERING", "INVENTORY_READY", "DISCOVERING"],
    icon: Search,
    tone: "discovery",
  },
  {
    label: "Assessing",
    statuses: ["DISCOVERY_PENDING", "ASSESSING", "ASSESSMENT_READY"],
    icon: ListChecks,
    tone: "assessment",
  },
  {
    label: "Review",
    statuses: ["SUBMITTED", "UNDER_REVIEW"],
    icon: Users,
    tone: "review",
  },
  {
    label: "Approved",
    statuses: ["APPROVED"],
    icon: CheckCircle2,
    tone: "approved",
  },
  {
    label: "Blocked",
    statuses: ["REJECTED", "CANCELLED"],
    icon: CircleAlert,
    tone: "blocked",
  },
];

function platformLabel(platform: string) {
  return platform.replaceAll("_", " ").toLowerCase();
}

function statusLabel(status: string) {
  if (status === "WORKLOADS_MIGRATED") return "Workloads Migrated";
  return status.replaceAll("_", " ").toLowerCase();
}

function statusTone(status: string) {
  if (["APPROVED", "WORKLOADS_MIGRATED"].includes(status))
    return styles.stageApproved;
  if (["REJECTED", "CANCELLED"].includes(status)) return styles.stageBlocked;
  if (["SUBMITTED", "UNDER_REVIEW"].includes(status)) return styles.stageReview;
  if (["DISCOVERY_PENDING", "ASSESSING", "ASSESSMENT_READY"].includes(status))
    return styles.stageAssessment;
  if (
    ["INVENTORY_DISCOVERING", "INVENTORY_READY", "DISCOVERING"].includes(status)
  )
    return styles.stageDiscovery;
  return styles.stageDraft;
}

function formatUpdated(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf())
    ? value
    : new Intl.DateTimeFormat(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      }).format(date);
}

export function MigrationManagementPage({
  sourceFirst = false,
}: {
  sourceFirst?: boolean;
}) {
  const { identity } = useAuth();
  const engineer = identity?.roles.includes("CLOUD_ENGINEER") ?? false;
  return (
    <MigrationDashboard
      key={`${identity?.subject}-${engineer}`}
      sourceFirst={sourceFirst}
      engineer={engineer}
      identity={identity}
    />
  );
}

function MigrationDashboard({
  sourceFirst,
  engineer,
  identity,
}: {
  sourceFirst: boolean;
  engineer: boolean;
  identity: ReturnType<typeof useAuth>["identity"];
}) {
  const [batch, setBatch] = useState(0);
  const migrationsQuery = useMigrations(engineer ? batch : 0);
  const pagination = migrationsQuery.data?.pagination;
  const [page, setPage] = useState(0);
  const [scope, setScope] = useState<Scope>("all");
  const records =
    engineer && migrationsQuery.isError
      ? []
      : (migrationsQuery.data?.items ?? []);
  const { evidence, resumable } = useDashboardRuntime(
    records,
    engineer ? identity : null,
    migrationsQuery.dataUpdatedAt,
    sourceFirst,
  );
  const migrationItems = records.map((item) => ({
    ...item,
    displayStatus: evidence.has(item.migrationId)
      ? "WORKLOADS_MIGRATED"
      : item.status,
  }));
  const [selected, setSelected] = useState<string>();
  const verification = selected ? evidence.get(selected) : undefined;
  const [view, setView] = useState<"LIST" | "BOARD">("LIST");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState(engineer ? "ALL" : "ACTIVE");
  const [phase, setPhase] = useState("ALL");
  const [showPlatforms, setShowPlatforms] = useState(false);
  const [source, setSource] = useState("ALL");
  const [target, setTarget] = useState("ALL");
  const canCreate =
    hasPermission(identity, "migration.create") || isMigrationPreviewEnabled();
  const canEdit =
    hasPermission(identity, "migration.edit") || isMigrationPreviewEnabled();
  const cancelMigration = useCancelMigration();
  const deleteAssessment = useDeleteMigrationAssessment();
  const sourcePlatforms = [
    ...new Set(migrationItems.map((item) => item.sourcePlatform)),
  ];
  const targetPlatforms = [
    ...new Set(migrationItems.map((item) => item.targetPlatform)),
  ];
  function selectScope(key: Scope) {
    setScope(key);
    setSearch("");
    setSource("ALL");
    setTarget("ALL");
    setStatusFilter("ALL");
    setPhase("ALL");
    setPage(0);
  }
  const filteredMigrations = useMemo(() => {
    const term = search.trim().toLowerCase();
    return migrationItems.filter((migration) => {
      if (
        engineer &&
        (!inScope(migration, scope, identity?.subject) ||
          (phase !== "ALL" && stageInfo(migration.displayStatus)[0] !== phase))
      )
        return false;
      const isArchived = ["CANCELLED"].includes(migration.status);
      const statusMatches =
        statusFilter === "ALL" ||
        (statusFilter === "ACTIVE" && !isArchived) ||
        migration.displayStatus === statusFilter;
      const searchMatches =
        !term ||
        migration.name.toLowerCase().includes(term) ||
        migration.migrationId.toLowerCase().includes(term) ||
        migration.customerName.toLowerCase().includes(term) ||
        (engineer &&
          [migration.sourcePlatform, migration.targetPlatform].some(
            (platform) =>
              platformLabel(platform).includes(term) ||
              platformName(platform).toLowerCase().includes(term),
          ));
      return (
        statusMatches &&
        searchMatches &&
        (source === "ALL" || migration.sourcePlatform === source) &&
        (target === "ALL" || migration.targetPlatform === target)
      );
    });
  }, [
    migrationItems,
    search,
    source,
    statusFilter,
    phase,
    target,
    engineer,
    scope,
    identity?.subject,
  ]);
  const filteredStatuses = new Set(
    migrationItems
      .filter((item) => inScope(item, scope, identity?.subject))
      .map((item) => item.displayStatus),
  );
  // Preserve a selected filter if refreshed evidence removes its last match.
  if (engineer && !["ALL", "ACTIVE"].includes(statusFilter))
    filteredStatuses.add(statusFilter);
  const pageCount = Math.ceil(filteredMigrations.length / pageSize);
  const currentPage = Math.max(0, Math.min(page, pageCount - 1));
  const visible =
    engineer && view === "LIST"
      ? filteredMigrations.slice(
          currentPage * pageSize,
          (currentPage + 1) * pageSize,
        )
      : filteredMigrations;
  const boardStages = lifecycle.map((lane) =>
    engineer && lane.tone === "blocked"
      ? { ...lane, statuses: ["REJECTED", "FAILED"] }
      : lane,
  );
  if (engineer && (evidence.size || statusFilter === "WORKLOADS_MIGRATED"))
    boardStages.push({
      label: "Workload migration",
      statuses: ["WORKLOADS_MIGRATED"],
      icon: CheckCircle2,
      tone: "approved",
    });
  if (engineer && migrationItems.some((m) => m.status === "CANCELLED"))
    boardStages.push({
      label: "Archived",
      statuses: ["CANCELLED"],
      icon: FileText,
      tone: "draft",
    });
  const extra = [...new Set(migrationItems.map((m) => m.displayStatus))].filter(
    (status) => !boardStages.some((l) => l.statuses.includes(status)),
  );
  if (engineer && extra.length)
    boardStages.push({
      label: "Other",
      statuses: extra,
      icon: CircleAlert,
      tone: "draft",
    });
  const awaitingReview = migrationItems.filter((migration) =>
    ["ASSESSMENT_READY", "SUBMITTED", "UNDER_REVIEW"].includes(
      migration.status,
    ),
  );
  const blocked = migrationItems.filter((migration) =>
    ["REJECTED"].includes(migration.status),
  );

  const lifecycleCounts = lifecycle.map((item) => ({
    ...item,
    count: migrationItems.filter((migration) =>
      item.statuses.includes(migration.status),
    ).length,
  }));
  const approvedCount = migrationItems.filter(
    (item) => item.status === "APPROVED",
  ).length;
  const pathCounts = [
    ...new Set(
      migrationItems.map(
        (item) => `${item.sourcePlatform}|${item.targetPlatform}`,
      ),
    ),
  ]
    .map((path) => {
      const [sourcePlatform, targetPlatform] = path.split("|");
      return {
        path,
        sourcePlatform,
        targetPlatform,
        count: migrationItems.filter(
          (item) =>
            item.sourcePlatform === sourcePlatform &&
            item.targetPlatform === targetPlatform,
        ).length,
      };
    })
    .sort((a, b) => b.count - a.count);

  return (
    <div
      className={`${styles.migrationWorkspace} ${overview.overview} ${engineer ? dashboard.engineer : ""}`}
    >
      {verification && (
        <Modal
          title="Workload verification"
          onClose={() => setSelected(undefined)}
        >
          <div className={dashboard.evidence}>
            <strong>
              {records.find((m) => m.migrationId === selected)?.name}
            </strong>
            <p className={dashboard.confirmation}>
              <CheckCircle2 size={17} aria-hidden="true" /> Runtime verified on{" "}
              {formatUpdated(verification.observedAt)}
            </p>
            <dl className={dashboard.counts}>
              <div>
                <dt>Resources confirmed</dt>
                <dd>{verification.resources}</dd>
              </div>
              <div>
                <dt>Controller-managed claims ready</dt>
                <dd>{verification.claims}</dd>
              </div>
            </dl>
            <details>
              <summary>Technical details</summary>
              <p>
                Stage ID <code>{verification.stageId}</code>
              </p>
              {verification.jobId && (
                <p>
                  Verification ID <code>{verification.jobId}</code>
                </p>
              )}
            </details>
            <Link
              className={dashboard.next}
              href={`/migrations/${selected}/plan`}
            >
              Open target &amp; compatibility
            </Link>
          </div>
        </Modal>
      )}
      <PageHeading
        title={engineer ? "Migration dashboard" : "Migration Overview"}
        description={
          "Discover workloads, assess compatibility, and govern migration " +
          "approval across Kubernetes and cloud platforms."
        }
        action={
          <>
            <Button
              variant="secondary"
              type="button"
              disabled={migrationsQuery.isFetching}
              onClick={() => void migrationsQuery.refetch()}
              aria-label="Refresh migration assessments"
            >
              <RefreshCw size={15} />
              Refresh
            </Button>
            {canCreate && (
              <Link href="/migrations/new" className="button button-primary">
                <Plus size={16} />
                New migration assessment
              </Link>
            )}
          </>
        }
      />

      {deleteAssessment.isError && (
        <p role="alert">
          Unable to delete assessment:{" "}
          {normalizeApiError(deleteAssessment.error).message}
        </p>
      )}
      {deleteAssessment.isSuccess && (
        <p role="status">
          Assessment deleted. Audit history and source connectors were retained.
        </p>
      )}
      {engineer ? (
        <>
          {(batch > 0 || (pagination?.totalPages ?? 0) > 1) && (
            <div className={dashboard.batch}>
              <span>
                Metrics and filters apply to this group of up to 100 assessments
                {pagination
                  ? ` · Group ${batch + 1} of ${pagination.totalPages}`
                  : ""}
                .
              </span>
              <button
                type="button"
                disabled={batch === 0}
                onClick={() => {
                  selectScope(scope);
                  setBatch(batch - 1);
                }}
              >
                Previous group
              </button>
              <button
                type="button"
                disabled={!pagination || batch + 1 >= pagination.totalPages}
                onClick={() => {
                  selectScope(scope);
                  setBatch(batch + 1);
                }}
              >
                Next group
              </button>
            </div>
          )}
          <EngineerSummary
            items={migrationItems}
            scope={scope}
            selectScope={selectScope}
            subject={identity?.subject}
            unavailable={migrationsQuery.isPending || migrationsQuery.isError}
          />
        </>
      ) : (
        <MigrationPortfolioSummary
          total={migrationItems.length}
          lifecycle={lifecycleCounts}
          approved={approvedCount}
          paths={pathCounts}
          pending={migrationsQuery.isPending}
          error={migrationsQuery.isError}
        />
      )}

      {!engineer && !migrationsQuery.isPending && !migrationsQuery.isError && (
        <details
          id="migration-attention"
          className={overview.attentionDisclosure}
        >
          <summary>
            <CircleAlert size={16} aria-hidden="true" />
            <strong>Attention required</strong>
            <span>
              {awaitingReview.length} awaiting review · {blocked.length}{" "}
              rejected
            </span>
          </summary>
          <div className={`${styles.attentionPanel} ${overview.attention}`}>
            <section
              className={`${styles.attentionCard} ${overview.attentionItem}`}
            >
              <header className={styles.attentionReview}>
                <Users size={18} aria-hidden="true" />
                <div>
                  <strong>Reports awaiting review</strong>
                  <span>{awaitingReview.length}</span>
                </div>
              </header>
              {awaitingReview.length === 0 ? (
                <p className={styles.attentionEmpty}>No reports waiting.</p>
              ) : (
                awaitingReview.slice(0, 4).map((migration) => (
                  <Link
                    href={`/migrations/${migration.migrationId}`}
                    key={migration.migrationId}
                  >
                    <strong>{migration.name}</strong>
                    <span>{statusLabel(migration.status)}</span>
                  </Link>
                ))
              )}
            </section>

            <section
              className={`${styles.attentionCard} ${overview.attentionItem}`}
            >
              <header className={styles.attentionBlocked}>
                <CircleAlert size={18} aria-hidden="true" />
                <div>
                  <strong>Rejected assessments</strong>
                  <span>{blocked.length}</span>
                </div>
              </header>
              {blocked.length === 0 ? (
                <p className={styles.attentionEmpty}>
                  No rejected assessments.
                </p>
              ) : (
                blocked.slice(0, 4).map((migration) => (
                  <Link
                    href={`/migrations/${migration.migrationId}`}
                    key={migration.migrationId}
                  >
                    <strong>{migration.name}</strong>
                    <span>Needs remediation</span>
                  </Link>
                ))
              )}
            </section>
          </div>
        </details>
      )}

      <div className={styles.portfolioLayout}>
        <section className={`panel ${styles.portfolioPanel}`}>
          <div
            className={`${styles.portfolioHeading} ${overview.assessmentHeading}`}
          >
            <div>
              {engineer ? (
                <>
                  <h2 className={dashboard.rowTitle}>
                    <ListChecks size={18} aria-hidden="true" />
                    {scope === "all"
                      ? view === "LIST"
                        ? "Assessment list"
                        : "Assessment board"
                      : scopes[scope]}
                  </h2>
                  {scope === "mine" && <p>Active assessments you created.</p>}
                  {scope === "ready" && (
                    <p>
                      Your drafts, available inventories and completed
                      assessments to review.
                    </p>
                  )}
                  {scope === "attention" && (
                    <p>Rejected or failed assessments.</p>
                  )}
                </>
              ) : (
                <>
                  <h2>Migration assessments</h2>
                  <p>
                    Track source discovery, compatibility analysis and approval.
                  </p>
                </>
              )}
            </div>
            {!evidence.size && (
              <span className={styles.assessmentOnly}>Assessment only</span>
            )}
            {!migrationsQuery.isPending && !migrationsQuery.isError && (
              <span className={overview.resultCount} aria-live="polite">
                {engineer
                  ? filteredMigrations.length !== migrationItems.length &&
                    `${filteredMigrations.length} of ${migrationItems.length} match · Charts show all`
                  : `${filteredMigrations.length} of ${migrationItems.length} shown`}
              </span>
            )}
            <div
              className={`${styles.viewToggle} ${engineer ? dashboard.toggle : ""}`}
              role="group"
              aria-label="Assessment display"
            >
              <button
                type="button"
                aria-pressed={view === "LIST"}
                onClick={() => setView("LIST")}
              >
                <List size={16} />
                List
              </button>
              <button
                type="button"
                aria-pressed={view === "BOARD"}
                onClick={() => setView("BOARD")}
              >
                <Columns3 size={16} />
                Board
              </button>
            </div>
          </div>

          <div
            className={`${styles.filters} ${engineer ? dashboard.filters : ""}`}
          >
            <label className={styles.search}>
              <span>Search migrations</span>
              <div>
                <Search size={17} aria-hidden="true" />
                <input
                  value={search}
                  onChange={(event) => {
                    setPage(0);
                    setSearch(event.target.value);
                  }}
                  placeholder={
                    engineer
                      ? "Assessment, customer, ID or platform"
                      : "Migration, customer or ID"
                  }
                />
              </div>
            </label>
            {engineer && (
              <label>
                <span>Stage</span>
                <select
                  value={phase}
                  onChange={(event) => {
                    setPage(0);
                    setPhase(event.target.value);
                    setStatusFilter("ALL");
                  }}
                >
                  <option value="ALL">All stages</option>
                  {[
                    ...new Set(
                      [...filteredStatuses]
                        .map((status) => stageInfo(status)[0])
                        .concat(phase === "ALL" ? [] : [phase]),
                    ),
                  ].map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              <span>{engineer ? "Status" : "Stage"}</span>
              <select
                value={statusFilter}
                onChange={(event) => {
                  setPage(0);
                  setStatusFilter(event.target.value);
                }}
              >
                {(!engineer || (scope === "all" && phase === "ALL")) && (
                  <option value="ACTIVE">Active assessments</option>
                )}
                <option value="ALL">
                  {engineer ? "All statuses" : "All stages"}
                </option>
                {boardStages.flatMap((item) =>
                  item.statuses
                    .filter(
                      (status) =>
                        !engineer ||
                        (filteredStatuses.has(status) &&
                          (phase === "ALL" || stageInfo(status)[0] === phase)),
                    )
                    .map((status) => (
                      <option value={status} key={status}>
                        {statusLabel(status)}
                      </option>
                    )),
                )}
              </select>
            </label>
            {engineer && (
              <button
                type="button"
                className={dashboard.filterButton}
                aria-expanded={showPlatforms}
                onClick={() => setShowPlatforms(!showPlatforms)}
                aria-label="Filter platforms"
                title="Filter platforms"
              >
                <SlidersHorizontal size={16} aria-hidden="true" />
                {(source !== "ALL" || target !== "ALL") && (
                  <span>
                    {Number(source !== "ALL") + Number(target !== "ALL")}
                  </span>
                )}
              </button>
            )}
            {(!engineer || showPlatforms) && (
              <>
                <label>
                  <span>Source platform</span>
                  <select
                    value={source}
                    onChange={(event) => {
                      setPage(0);
                      setSource(event.target.value);
                    }}
                  >
                    <option value="ALL">All sources</option>
                    {sourcePlatforms.map((platform) => (
                      <option value={platform} key={platform}>
                        {platformLabel(platform)}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <span>Target platform</span>
                  <select
                    value={target}
                    onChange={(event) => {
                      setPage(0);
                      setTarget(event.target.value);
                    }}
                  >
                    <option value="ALL">All targets</option>
                    {targetPlatforms.map((platform) => (
                      <option value={platform} key={platform}>
                        {platformLabel(platform)}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
          </div>

          {migrationsQuery.isPending && (
            <div className="empty-state">Loading migration assessments…</div>
          )}
          {migrationsQuery.isError && (
            <div className="empty-state" role="alert">
              Unable to load migration assessments.
            </div>
          )}
          {!migrationsQuery.isPending &&
            !migrationsQuery.isError &&
            migrationItems.length === 0 && (
              <div className="empty-state">
                <Boxes size={32} aria-hidden="true" />
                <h3>No migration assessments yet</h3>
                <p>
                  Create an assessment to connect a source cluster, discover
                  workloads and evaluate target compatibility.
                </p>
              </div>
            )}
          {migrationItems.length > 0 && filteredMigrations.length === 0 && (
            <div className="empty-state">
              <Search size={28} aria-hidden="true" />
              <h3>No matching migrations</h3>
              <p>Clear or change the filters to see other assessments.</p>
              {engineer && (
                <Button variant="secondary" onClick={() => selectScope("all")}>
                  Reset filters
                </Button>
              )}
            </div>
          )}
          {filteredMigrations.length > 0 && view === "LIST" && (
            <div
              className={`${styles.tableScroller} ${engineer ? dashboard.scroll : ""}`}
            >
              <table
                className={`${styles.portfolioTable} ${engineer ? dashboard.table : ""}`}
              >
                <thead>
                  <tr>
                    {engineer ? (
                      <>
                        <th>Assessment</th>
                        <th>Cluster path (Source → Target)</th>
                      </>
                    ) : (
                      <>
                        <th>Migration</th>
                        <th>Customer</th>
                        <th>Migration path</th>
                      </>
                    )}
                    <th>Stage</th>
                    {engineer && <th>Status</th>}
                    <th>Updated</th>
                    {engineer && <th>Next action</th>}
                    <th aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {visible.map((migration) => (
                    <tr key={migration.migrationId}>
                      {engineer ? (
                        <>
                          <td>
                            <Link
                              href={`/migrations/${migration.migrationId}`}
                              title={migration.migrationId}
                              className={dashboard.rowTitle}
                              data-platform={migration.sourcePlatform}
                            >
                              <Boxes aria-hidden="true" size={18} />
                              <div>
                                <strong>{migration.name}</strong>
                                <span>{migration.customerName}</span>
                              </div>
                            </Link>
                          </td>
                          <td>
                            <ClusterPath item={migration} />
                          </td>
                          <td>{stageInfo(migration.displayStatus)[0]}</td>
                        </>
                      ) : (
                        <>
                          <td>
                            <Link href={`/migrations/${migration.migrationId}`}>
                              <strong>{migration.name}</strong>
                              <span>{migration.migrationId}</span>
                            </Link>
                          </td>
                          <td>{migration.customerName}</td>
                          <td>
                            <div className={styles.platformPath}>
                              <span className={styles.sourcePlatform}>
                                <PlatformIcon
                                  size="compact"
                                  platform={migration.sourcePlatform}
                                />
                                {platformLabel(migration.sourcePlatform)}
                              </span>
                              <ArrowRight size={14} aria-hidden="true" />
                              <span className={styles.targetPlatform}>
                                <PlatformIcon
                                  size="compact"
                                  platform={migration.targetPlatform}
                                />
                                {platformLabel(migration.targetPlatform)}
                              </span>
                            </div>
                          </td>
                        </>
                      )}
                      <td>
                        <span
                          data-tone={
                            engineer
                              ? boardStages.find((lane) =>
                                  lane.statuses.includes(
                                    migration.displayStatus,
                                  ),
                                )?.tone
                              : undefined
                          }
                          className={`${engineer ? dashboard.pill : ""} ${styles.stageBadge} ${statusTone(
                            migration.displayStatus,
                          )}`}
                        >
                          {statusLabel(migration.displayStatus)}
                        </span>
                        {evidence.has(migration.migrationId) && (
                          <RuntimeVerified assessment={migration.status} />
                        )}
                      </td>
                      <td>
                        <span
                          className={`${styles.updated} ${engineer ? dashboard.time : ""}`}
                        >
                          <Clock3 size={14} aria-hidden="true" />
                          {formatUpdated(migration.updatedAt)}
                        </span>
                        <VerifiedDate
                          value={
                            evidence.get(migration.migrationId)?.observedAt
                          }
                        />
                      </td>
                      {engineer && (
                        <td>
                          {evidence.has(migration.migrationId) ? (
                            <button
                              type="button"
                              className={dashboard.next}
                              onClick={() => setSelected(migration.migrationId)}
                            >
                              View verification
                            </button>
                          ) : resumable.has(migration.migrationId) ? (
                            <Link
                              className={dashboard.next}
                              href={`/migrations/${migration.migrationId}/plan?step=resume`}
                            >
                              Resume migration
                            </Link>
                          ) : (
                            <Link
                              className={dashboard.next}
                              href={`/migrations/${migration.migrationId}${migration.status === "ASSESSMENT_READY" || migration.status === "APPROVED" ? "#assessment-report-title" : ""}`}
                            >
                              {stageInfo(migration.displayStatus)[1]}
                            </Link>
                          )}
                        </td>
                      )}
                      <td>
                        <details
                          className={styles.rowMenu}
                          name={
                            engineer ? "engineer-assessment-actions" : undefined
                          }
                        >
                          <summary aria-label={`Actions for ${migration.name}`}>
                            <MoreVertical size={18} />
                          </summary>
                          <div>
                            <Link href={`/migrations/${migration.migrationId}`}>
                              <ArrowRight size={15} />
                              {[
                                "DRAFT",
                                "SOURCE_ENROLLMENT_PENDING",
                                "INVENTORY_DISCOVERING",
                                "INVENTORY_READY",
                                "DISCOVERY_PENDING",
                                "DISCOVERING",
                                "ASSESSING",
                              ].includes(migration.status)
                                ? "Continue assessment"
                                : "Open assessment"}
                            </Link>
                            {[
                              "ASSESSMENT_READY",
                              "SUBMITTED",
                              "UNDER_REVIEW",
                              "APPROVED",
                              "REJECTED",
                            ].includes(migration.status) && (
                              <Link
                                href={`/migrations/${migration.migrationId}#assessment-report-title`}
                              >
                                <FileChartColumn size={15} />
                                View feasibility report
                              </Link>
                            )}
                            <button
                              type="button"
                              onClick={() =>
                                navigator.clipboard.writeText(
                                  migration.migrationId,
                                )
                              }
                            >
                              <Copy size={15} />
                              Copy migration ID
                            </button>
                            {canEdit && (
                              <button
                                type="button"
                                className={styles.cancelAction}
                                disabled={
                                  deleteAssessment.isPending ||
                                  cancelMigration.isPending
                                }
                                onClick={() => {
                                  if (
                                    window.confirm(
                                      `Delete assessment "${migration.name}" for ${migration.customerName}? It will be removed from the assessment list. Audit history and source connectors will be retained.`,
                                    )
                                  ) {
                                    deleteAssessment.mutate({
                                      migrationId: migration.migrationId,
                                      version: migration.version,
                                    });
                                  }
                                }}
                              >
                                <Trash2 size={15} /> Delete assessment
                              </button>
                            )}
                            {canEdit &&
                              [
                                "DRAFT",
                                "REJECTED",
                                "DISCOVERY_PENDING",
                                "DISCOVERING",
                                "ASSESSMENT_READY",
                                "SUBMITTED",
                              ].includes(migration.status) && (
                                <button
                                  type="button"
                                  className={styles.cancelAction}
                                  disabled={
                                    cancelMigration.isPending ||
                                    deleteAssessment.isPending
                                  }
                                  onClick={() => {
                                    if (
                                      window.confirm(
                                        `Cancel and remove "${migration.name}" from the active list? Its audit evidence will be retained.`,
                                      )
                                    ) {
                                      cancelMigration.mutate({
                                        migrationId: migration.migrationId,
                                        version: migration.version,
                                      });
                                    }
                                  }}
                                >
                                  <XCircle size={15} />
                                  Cancel and archive
                                </button>
                              )}
                          </div>
                        </details>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {filteredMigrations.length > 0 && view === "BOARD" && (
            <div
              className={`${styles.assessmentBoard} ${engineer ? dashboard.board : ""}`}
              aria-label="Assessment workflow board"
            >
              {boardStages.map((item) => {
                const items = filteredMigrations.filter((migration) =>
                  item.statuses.includes(migration.displayStatus),
                );
                return (
                  <section
                    className={styles.boardColumn}
                    key={item.label}
                    aria-label={`${item.label} assessments`}
                  >
                    <header className={styles[item.tone]}>
                      <strong>{item.label}</strong>
                      <span>{items.length}</span>
                    </header>
                    {items.length ? (
                      items.map((migration) => (
                        <article
                          className={styles.boardCard}
                          key={migration.migrationId}
                        >
                          <h3>{migration.name}</h3>
                          <p>{migration.customerName}</p>
                          <div className={styles.platformPath}>
                            <PlatformIcon
                              size="compact"
                              platform={migration.sourcePlatform}
                            />
                            <span>
                              {platformLabel(migration.sourcePlatform)}
                            </span>
                            <ArrowRight size={14} />
                            <PlatformIcon
                              size="compact"
                              platform={migration.targetPlatform}
                            />
                            <span>
                              {platformLabel(migration.targetPlatform)}
                            </span>
                          </div>
                          <span
                            data-tone={engineer ? item.tone : undefined}
                            className={`${engineer ? dashboard.pill : ""} ${styles.stageBadge} ${statusTone(migration.displayStatus)}`}
                          >
                            {statusLabel(migration.displayStatus)}
                          </span>
                          {evidence.has(migration.migrationId) && (
                            <>
                              <RuntimeVerified assessment={migration.status} />
                              <button
                                type="button"
                                className={dashboard.next}
                                onClick={() =>
                                  setSelected(migration.migrationId)
                                }
                              >
                                View verification
                              </button>
                            </>
                          )}
                          <small>{formatUpdated(migration.updatedAt)}</small>
                          <VerifiedDate
                            value={
                              evidence.get(migration.migrationId)?.observedAt
                            }
                          />
                          {resumable.has(migration.migrationId) && (
                            <Link
                              className={dashboard.next}
                              href={`/migrations/${migration.migrationId}/plan?step=resume`}
                            >
                              Resume migration
                            </Link>
                          )}
                          <Link href={`/migrations/${migration.migrationId}`}>
                            View assessment <ArrowRight size={14} />
                          </Link>
                        </article>
                      ))
                    ) : (
                      <p className={styles.boardEmpty}>No assessments</p>
                    )}
                  </section>
                );
              })}
            </div>
          )}
          {engineer && view === "LIST" && filteredMigrations.length > 0 && (
            <div className={dashboard.pager}>
              <Pagination
                page={currentPage}
                pageSize={pageSize}
                totalElements={filteredMigrations.length}
                totalPages={pageCount}
                onChange={setPage}
              />
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function RuntimeVerified({ assessment }: { assessment: string }) {
  const review = ["SUBMITTED", "UNDER_REVIEW", "REJECTED"].includes(assessment);
  return (
    <>
      <small className={dashboard.verified}>
        <CheckCircle2 size={13} aria-hidden="true" />
        Runtime verified
      </small>
      {review && (
        <small className={dashboard.review}>
          Assessment {statusLabel(assessment)}
        </small>
      )}
    </>
  );
}

function VerifiedDate({ value }: { value?: string }) {
  return value ? (
    <small className={dashboard.observed}>
      Verified <time dateTime={value}>{formatUpdated(value)}</time>
    </small>
  ) : null;
}
