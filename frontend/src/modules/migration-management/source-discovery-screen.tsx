"use client";

import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { HelpTip } from "@/shared/components/help-tip";
import { PageHeading } from "@/shared/components/ui";
import {
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Search,
  LoaderCircle,
  Network,
  ShieldCheck,
  Info,
  AlertTriangle,
  Building2,
  FileText,
  ChevronRight,
} from "lucide-react";
import { customersService } from "@/modules/customer-management/services/customers";
import { normalizeApiError } from "@/shared/api/client";
import { migrations, sourceClusters } from "./service";
import {
  sourceDiscoveryRunning,
  sourceWorkspaceReady,
} from "./source-discovery-state";
import { deploymentDiscovery } from "./deployment-evidence-service";
import { useAuth } from "@/shared/auth/auth-provider";
import { DiscoveryGuide, SeverityOverview } from "./discovery-guide";
import guidedStyles from "./discovery-guide.module.css";
import { MigrationWorkflow } from "./migration-workflow";
import shared from "./source-connection-screen.module.css";
import styles from "./source-discovery-screen.module.css";
import journey from "./discovery-journey.module.css";
import { MigrationActions } from "./migration-actions";
import { InventoryExplorer, namespaceCategory } from "./inventory-explorer";
import { InventoryComposition } from "./inventory-composition";
import flow from "./migration-experience.module.css";

import {
  workloadKinds,
  inventorySummary,
  discoveryScope,
  groupSourceFindings,
} from "./source-discovery-summary";

export function useSourceDiscoverySnapshot(
  migrationId: string,
  pollingEnabled = true,
) {
  return useQuery({
    queryKey: ["source-discovery", migrationId],
    queryFn: async ({ signal }) => {
      const migration = await migrations.get(migrationId, signal);
      const [catalogue, inventory, assessment] = await Promise.all([
        migrations.sourceCatalogue(migrationId, signal),
        migrations.sourceInventory(migrationId, signal),
        migrations.assessment(migrationId, signal),
      ]);
      return {
        migration,
        catalogue: catalogue.catalogue,
        inventory: inventory.inventory,
        assessment: assessment.assessment,
      };
    },
    retry: false,
    refetchInterval: (query) =>
      pollingEnabled &&
      sourceDiscoveryRunning(query.state.data?.migration.status ?? "")
        ? 5000
        : false,
    refetchOnWindowFocus: false,
  });
}

export function SourceDiscoveryScreen({
  migrationId,
}: {
  migrationId: string;
}) {
  const guided = useAuth().identity?.roles.includes("CLOUD_ENGINEER") ?? false;
  const [severity, setSeverity] = useState("");
  const [findingSearch, setFindingSearch] = useState("");
  const [resourceSearch, setResourceSearch] = useState("");
  const [resourceKind, setResourceKind] = useState("");
  const [timedOut, setTimedOut] = useState(false);
  const query = useSourceDiscoverySnapshot(migrationId, !timedOut);
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [selection, setSelection] = useState<{
    view: "inventory" | "assessment";
    status?: string;
  }>();
  const reviewView =
    selection && (!guided || selection.status === query.data?.migration.status)
      ? selection.view
      : "inventory";
  const setReviewView = (view: "inventory" | "assessment") =>
    setSelection({ view, status: query.data?.migration.status });
  const [repairUntil, setRepairUntil] = useState(0);
  const [recoveryMessage, setRecoveryMessage] = useState("");
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [namespace, setNamespace] = useState("");
  const [resourcePage, setResourcePage] = useState(0);
  const [showResources, setShowResources] = useState(false);
  const [findingGroup, setFindingGroup] = useState("all");
  const resourceInventoryRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!showResources) return;
    resourceInventoryRef.current?.focus({ preventScroll: true });
    resourceInventoryRef.current?.scrollIntoView?.({ block: "start" });
  }, [showResources, namespace]);
  const migration = query.data?.migration;
  const catalogue = query.data?.catalogue;
  const inventory = query.data?.inventory;
  const assessment = query.data?.assessment;
  const sourceId = String(migration?.sourceConfiguration.sourceClusterId ?? "");
  const customerQuery = useQuery({
    queryKey: ["customer", migration?.customerId],
    queryFn: ({ signal }) =>
      customersService.detail(migration!.customerId, signal),
    enabled: Boolean(migration),
    retry: false,
  });
  const sourceQuery = useQuery({
    queryKey: ["discovery-source", sourceId],
    queryFn: () => sourceClusters.get(sourceId, true),
    enabled: Boolean(sourceId),
    retry: false,
    refetchInterval:
      repairUntil ||
      (!timedOut && sourceDiscoveryRunning(migration?.status ?? ""))
        ? 5000
        : false,
    refetchOnWindowFocus: false,
  });
  const connectionSettings = useQuery({
    queryKey: ["deployment-sources", sourceId],
    queryFn: ({ signal }) => deploymentDiscovery.settings(sourceId, signal),
    enabled: Boolean(sourceId),
    retry: false,
  });
  const seen = sourceQuery.data?.connectorLastSeenAt;
  const heartbeatAge =
    Date.now() - Date.parse(typeof seen === "string" ? seen : "");
  const sourceFresh =
    sourceQuery.data?.status === "CONNECTED" &&
    heartbeatAge >= -30000 &&
    heartbeatAge < 120000;
  const waitingForConnector = Boolean(
    sourceQuery.data &&
    !sourceFresh &&
    ["SOURCE_ENROLLMENT_PENDING", "DISCOVERY_PENDING"].includes(
      migration?.status ?? "",
    ),
  );
  const recovering = Boolean(repairUntil);
  const installationCheck = sourceQuery.data?.installationCheck;
  useEffect(() => {
    if (!repairUntil) return;
    if (sourceFresh) {
      setRepairUntil(0);
      setRecoveryMessage(
        "Source connection restored. The connector can now claim the pending discovery assignment.",
      );
      void query.refetch();
      return;
    }
    const timer = setTimeout(
      () => {
        setRepairUntil(0);
        setRecoveryMessage(
          "Recovery was requested but no recent heartbeat arrived within two minutes. Retry status check to check again; another installation has not been started.",
        );
      },
      Math.max(0, repairUntil - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [repairUntil, sourceFresh, query.refetch]);
  const running = sourceDiscoveryRunning(migration?.status ?? "");
  useEffect(() => {
    if (!running) {
      setTimedOut(false);
      return;
    }
    const timer = setTimeout(() => setTimedOut(true), 120000);
    return () => clearTimeout(timer);
  }, [running, repairUntil]);
  const ready = Boolean(
    migration &&
    sourceWorkspaceReady(migration, assessment ?? null, inventory ?? null),
  );
  const findings =
    assessment?.findings.filter((item) => !item.code.startsWith("TARGET_")) ??
    [];
  const scopedFindings = findings.filter(
    (item) =>
      findingGroup === "all" || discoveryScope(item.namespace) === findingGroup,
  );
  const visibleFindings = guided
    ? scopedFindings.filter(
        (item) =>
          (!severity || item.severity === severity) &&
          [
            item.code,
            item.category,
            item.message,
            item.resourceName,
            item.resourceKind,
            item.namespace,
            item.remediation,
          ]
            .join(" ")
            .toLowerCase()
            .includes(findingSearch.trim().toLowerCase()),
      )
    : scopedFindings;
  const groupedFindings = groupSourceFindings(visibleFindings);
  const allFindingGroups = groupSourceFindings(findings);
  const resources = inventory?.resources ?? [];
  const summary = inventorySummary(resources);
  const namespaces = catalogue?.namespaces ?? [];
  const matchedNamespaces = namespaces.filter((item) =>
    item.name.toLowerCase().includes(filter.toLowerCase()),
  );
  const namespaceResources = resources.filter(
    (item) =>
      (!namespace || item.namespace === namespace) &&
      (!guided ||
        ((!resourceKind || item.kind === resourceKind) &&
          [item.namespace, item.kind, item.name, item.apiVersion]
            .join(" ")
            .toLowerCase()
            .includes(resourceSearch.trim().toLowerCase()))),
  );
  const pageCount = Math.max(1, Math.ceil(namespaceResources.length / 100));
  const currentPage = Math.min(resourcePage, pageCount - 1);
  const sourceOwned = sourceQuery.data?.customerId === migration?.customerId;
  const canStart =
    migration?.status === "DRAFT" || migration?.status === "REJECTED";
  const canAssess = migration?.status === "INVENTORY_READY";

  async function restoreConnection() {
    if (!migration || busy || recovering || !installationCheck?.canRestore)
      return;
    setBusy(true);
    setError("");
    try {
      const current = await migrations.get(migrationId);
      if (
        current.customerId !== migration.customerId ||
        current.sourceConfiguration.sourceClusterId !== sourceId
      )
        throw new Error(
          "The assessment association changed. Refresh before restoring its connection.",
        );
      const latest = await sourceClusters.get(sourceId, true);
      if (
        latest.customerId !== current.customerId ||
        !latest.installationCheck?.canRestore
      )
        throw new Error(
          latest.installationCheck?.message ??
            "Recovery checks did not pass. Deploy the latest DEV backend and refresh status.",
        );
      const installation = await sourceClusters.install(
        sourceId,
        latest.version,
        migrationId,
      );
      setRecoveryMessage(
        `Restoring the existing source registration through AWS Systems Manager. Command: ${installation.commandId}. Waiting for a recent heartbeat…`,
      );
      setTimedOut(false);
      setRepairUntil(Date.now() + 120000);
      await sourceQuery.refetch();
    } catch (failure) {
      setError(
        failure instanceof Error && !("status" in failure)
          ? failure.message
          : normalizeApiError(failure).message,
      );
    } finally {
      setBusy(false);
    }
  }

  async function refreshStatus() {
    await Promise.all([
      query.refetch({ cancelRefetch: false }),
      sourceId
        ? sourceQuery.refetch({ cancelRefetch: false })
        : Promise.resolve(),
    ]);
  }

  async function run() {
    if (!migration || busy || !sourceOwned) return;
    setBusy(true);
    setError("");
    try {
      // Re-read the version immediately before the explicit user action.
      const current = await migrations.get(migrationId);
      if (current.status === "INVENTORY_READY")
        await migrations.assess(migrationId, current.version);
      else if (current.status === "ASSESSMENT_READY")
        await deploymentDiscovery.refresh(migrationId, current.version);
      else if (["DRAFT", "REJECTED"].includes(current.status))
        await migrations.discover(migrationId, current.version);
      else
        throw new Error(
          "The discovery state changed. Refresh the latest status before continuing.",
        );
      await query.refetch();
      await cache.invalidateQueries({ queryKey: ["migrations", migrationId] });
    } catch (failure) {
      setError(normalizeApiError(failure).message);
    } finally {
      setBusy(false);
    }
  }

  if (query.isPending) return <p role="status">Loading source discovery…</p>;
  if (!migration)
    return (
      <div role="alert">
        Unable to load source discovery.{" "}
        <button onClick={() => query.refetch()}>Retry</button>
      </div>
    );
  const phase = ready
    ? "Inventory & assessment complete"
    : recovering
      ? "Restoring source connection"
      : waitingForConnector
        ? "Waiting for source connector"
        : migration.status === "INVENTORY_READY"
          ? "Namespace catalogue ready"
          : running
            ? "Source discovery in progress"
            : "Ready to discover your source";

  const verifiedSource =
    sourceOwned &&
    sourceQuery.data?.sourceClusterId === sourceId &&
    !sourceQuery.isError;
  const startDiscoveryControl = (
    <>
      {" "}
      {(canStart || canAssess) && (
        <button
          className={guided && ready ? undefined : flow.primary}
          disabled={
            busy ||
            recovering ||
            !sourceOwned ||
            (guided && !verifiedSource) ||
            query.isError ||
            !sourceFresh ||
            !connectionSettings.data?.readyForDiscovery
          }
          data-primary={(guided && !ready) || undefined}
          onClick={run}
        >
          {busy
            ? "Starting…"
            : canAssess
              ? "Run source assessment"
              : ready
                ? "Refresh discovery"
                : "Discover source inventory"}
          {guided && !ready && !busy && (
            <ArrowRight size={16} aria-hidden="true" />
          )}
        </button>
      )}
    </>
  );
  const workspaceControls = (inventoryView = false, back?: () => void) => (
    <MigrationActions
      back={
        inventoryView ? (
          <button onClick={back}>
            <ArrowLeft size={15} />
            Back
          </button>
        ) : guided && sourceId ? (
          <Link href={`/migrations/${migrationId}/source-access`}>
            <ArrowLeft size={15} /> Back to access
          </Link>
        ) : (
          <Link href="/migrations">
            <ArrowLeft size={15} /> Back to assessments
          </Link>
        )
      }
      status={
        guided
          ? ready
            ? "Review the assessment before choosing workloads."
            : "When complete, continue to Migration scope."
          : phase
      }
    >
      {startDiscoveryControl}
      {ready && migration.status === "ASSESSMENT_READY" && (
        <button
          disabled={
            busy ||
            recovering ||
            !sourceOwned ||
            (guided && !verifiedSource) ||
            query.isError ||
            !sourceFresh ||
            !connectionSettings.data?.readyForDiscovery
          }
          onClick={run}
        >
          {busy ? "Starting…" : "Refresh discovery"}
        </button>
      )}
      {inventoryView &&
      ready &&
      !query.isError &&
      verifiedSource &&
      assessment ? (
        <button data-primary onClick={() => setReviewView("assessment")}>
          Review findings <ArrowRight size={16} />
        </button>
      ) : ready && !query.isError && (!guided || verifiedSource) ? (
        <Link
          className={flow.primary}
          href={`/migrations/${migrationId}/plan?step=scope`}
        >
          Continue to migration scope <ArrowRight size={16} />
        </Link>
      ) : guided && !ready ? null : (
        <button
          className={flow.primary}
          disabled
          title="Requires completed discovery, matching inventory and assessment evidence, and a successful status refresh."
        >
          Continue to migration scope <ArrowRight size={16} />
        </button>
      )}
    </MigrationActions>
  );
  const catalogueWorkloads = (counts: Record<string, number>) =>
    Object.entries(counts).reduce(
      (n, [kind, count]) => n + (workloadKinds.has(kind) ? count : 0),
      0,
    );
  const metrics = [
    [
      "Namespaces",
      catalogue ? namespaces.length : null,
      "Discovered namespace records",
    ],
    [
      "Workload controllers",
      inventory ? summary.controllers + summary.batch : null,
      `${summary.controllers} Deployment / StatefulSet / DaemonSet · ${summary.batch} Job / CronJob`,
    ],
    [
      "Resources collected",
      inventory?.resourceCount ?? null,
      "All supported objects, including dependencies and cluster-scoped resources",
    ],
    [
      "Finding observations",
      assessment ? findings.length : null,
      `${allFindingGroups.length} issue group${allFindingGroups.length === 1 ? "" : "s"} · one resource can have several observations`,
    ],
  ];
  function inspectNamespace(name: string) {
    setResourceSearch("");
    setResourceKind("");
    setNamespace(name);
    setResourcePage(0);
    setShowResources(true);
  }
  const sourceEvidence = (
    <section className={shared.panel} aria-labelledby="source-evidence">
      <h2 id="source-evidence">
        Source evidence{" "}
        <HelpTip label="Source evidence">
          Sanitized inventory only. Secret values and kubeconfig contents are
          not displayed.
        </HelpTip>
      </h2>
      <dl className={shared.facts}>
        <div>
          <dt>Kubernetes version</dt>
          <dd>
            {inventory?.sourceKubernetesVersion ??
              catalogue?.sourceKubernetesVersion ??
              "Not reported"}
          </dd>
        </div>
        <div>
          <dt>Nodes</dt>
          <dd>{catalogue?.nodeCount ?? "Not reported"}</dd>
        </div>
        <div>
          <dt>Architectures</dt>
          <dd>{catalogue?.architectures.join(", ") || "Not reported"}</dd>
        </div>
        <div>
          <dt>Observed at</dt>
          <dd>
            {formatObservedTime(inventory?.observedAt ?? catalogue?.observedAt)}
          </dd>
        </div>
      </dl>
      <InventoryComposition kinds={summary.kinds} />
    </section>
  );
  const inventoryBreakdown = inventory && (
    <details className={styles.countBreakdown}>
      <summary>How these totals are calculated</summary>
      <p>
        These are inventory object counts, not distinct applications. Jobs and
        CronJobs are counted separately; a CronJob can create multiple Jobs. All
        discovered evidence remains available.
      </p>
      <p>
        Workload namespace hints: {summary.workloads.application}{" "}
        application/shared · {summary.workloads.platform} known platform ·{" "}
        {summary.workloads.cluster} without namespace. Namespace names are
        hints, not confirmed application ownership or migration eligibility.
      </p>
      {(summary.repeatedIdentities > 0 ||
        inventory.resourceCount !== resources.length) && (
        <p role="status" className={styles.caution}>
          Inventory consistency review: {inventory.resourceCount} reported
          resources, {resources.length} collected records,{" "}
          {summary.repeatedIdentities} repeated resource identities. Raw counts
          are preserved for investigation.
        </p>
      )}
      <div className={styles.tableScroll}>
        <table aria-label="Collected resources by kind">
          <thead>
            <tr>
              <th>Resource kind</th>
              <th>Collected records</th>
            </tr>
          </thead>
          <tbody>
            {summary.kinds.map(([kind, count]) => (
              <tr key={kind}>
                <td>{kind}</td>
                <td>{count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
  const discoveryDiagnostics = (
    <>
      <div
        className={styles.inventoryReview}
        id="source-inventory-details"
        hidden={reviewView !== "inventory"}
      >
        {guided ? (
          <>
            <InventoryExplorer
              namespaces={namespaces}
              inventory={inventory}
              inspect={inspectNamespace}
            >
              <details>
                <summary>Source details</summary>
                {sourceEvidence}
              </details>
            </InventoryExplorer>
            {inventoryBreakdown}
          </>
        ) : (
          <>
            <div className={styles.metrics}>
              {metrics.map(([label, count, description]) => (
                <div className={shared.panel} key={String(label)}>
                  <span>
                    {label}
                    <HelpTip label={String(label)}>{description}</HelpTip>
                  </span>
                  <strong>{count ?? "—"}</strong>
                  {count === null && <small>Awaiting discovery</small>}
                </div>
              ))}
            </div>
            {inventoryBreakdown}{" "}
            <div className={styles.columns}>
              <section
                className={shared.panel}
                aria-labelledby="source-namespaces"
              >
                <div className={styles.sectionHeading}>
                  <div>
                    <h2 id="source-namespaces">
                      Discovered namespaces{" "}
                      <HelpTip label="Discovered namespaces">
                        Inspect inventory here. Select migration scope in the
                        workspace.
                      </HelpTip>
                    </h2>
                  </div>
                  <label>
                    Find namespace
                    <input
                      type="search"
                      value={filter}
                      onChange={(event) => setFilter(event.target.value)}
                      placeholder="Namespace name"
                    />
                  </label>
                </div>
                {!catalogue ? (
                  <p className={shared.empty}>
                    Namespace evidence will appear after discovery completes.
                  </p>
                ) : (
                  <div className={styles.tableScroll}>
                    <table>
                      <thead>
                        <tr>
                          <th>Namespace</th>
                          <th>Workloads</th>
                          <th>Services</th>
                          <th>PVCs</th>
                          <th>Inspect</th>
                        </tr>
                      </thead>
                      <tbody>
                        {matchedNamespaces.map((item) => (
                          <tr key={item.name}>
                            <td>
                              <strong>{item.name}</strong>
                            </td>
                            <td>{catalogueWorkloads(item.resourceCounts)}</td>
                            <td>{item.resourceCounts.Service ?? 0}</td>
                            <td>
                              {item.resourceCounts.PersistentVolumeClaim ?? 0}
                            </td>
                            <td>
                              <button
                                onClick={() => inspectNamespace(item.name)}
                                aria-controls="application-resource-inventory"
                              >
                                View resources
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {!matchedNamespaces.length && (
                      <p>No matching namespaces.</p>
                    )}
                  </div>
                )}
              </section>
              {sourceEvidence}
            </div>
          </>
        )}
        <section
          id="application-resource-inventory"
          hidden={!showResources}
          ref={resourceInventoryRef}
          tabIndex={-1}
          className={`${shared.panel} ${styles.resourceInventory}`}
          aria-labelledby="resource-evidence"
        >
          <div className={styles.sectionHeading}>
            <div>
              <h2 id="resource-evidence">Application resource inventory</h2>
              <button type="button" onClick={() => setShowResources(false)}>
                Close resource details
              </button>
              <p aria-live="polite">
                {namespace
                  ? `Showing resources in ${namespace}.`
                  : "Source namespace, workload and associated resource evidence."}
              </p>
            </div>
            <label>
              Namespace
              <select
                value={namespace}
                onChange={(event) => {
                  setNamespace(event.target.value);
                  setResourcePage(0);
                }}
              >
                <option value="">All discovered namespaces</option>
                {(guided
                  ? Array.from(
                      new Set([
                        ...namespaces.map((r) => r.name),
                        ...resources.flatMap((r) =>
                          r.namespace ? [r.namespace] : [],
                        ),
                      ]),
                    ).map((name) => ({ name }))
                  : namespaces
                ).map((item) => (
                  <option key={item.name}>{item.name}</option>
                ))}
              </select>
            </label>
          </div>
          {guided && inventory && (
            <div className={guidedStyles.filters}>
              <label>
                Find resource
                <input
                  type="search"
                  value={resourceSearch}
                  placeholder="Resource, namespace or API version"
                  onChange={(e) => {
                    setResourcePage(0);
                    setResourceSearch(e.target.value);
                  }}
                />
              </label>
              <label>
                Resource kind
                <select
                  value={resourceKind}
                  onChange={(e) => {
                    setResourcePage(0);
                    setResourceKind(e.target.value);
                  }}
                >
                  <option value="">All kinds</option>
                  {summary.kinds.map(([kind]) => (
                    <option key={kind}>{kind}</option>
                  ))}
                </select>
              </label>
            </div>
          )}
          {!inventory ? (
            <p className={shared.empty}>
              Run the source assessment to collect detailed resources.
            </p>
          ) : (
            <div className={styles.tableScroll}>
              <table>
                <thead>
                  <tr>
                    <th>Namespace</th>
                    <th>Resource</th>
                    <th>Kind</th>
                    <th>API version</th>
                  </tr>
                </thead>
                <tbody>
                  {namespaceResources
                    .slice(currentPage * 100, (currentPage + 1) * 100)
                    .map((item, index) => (
                      <tr
                        key={`${item.kind}/${item.namespace}/${item.name}/${index}`}
                      >
                        <td>{item.namespace ?? "Cluster-scoped"}</td>
                        <td>{item.name ?? "Not reported"}</td>
                        <td>{item.kind}</td>
                        <td>{item.apiVersion}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
              <p>
                Showing {namespaceResources.length ? currentPage * 100 + 1 : 0}–
                {Math.min((currentPage + 1) * 100, namespaceResources.length)}{" "}
                of {namespaceResources.length} matching resources.
              </p>
              <div className={styles.pagination}>
                <button
                  disabled={currentPage === 0}
                  onClick={() => setResourcePage(currentPage - 1)}
                >
                  Previous resources
                </button>
                <span>
                  Page {currentPage + 1} of {pageCount}
                </span>
                <button
                  disabled={currentPage + 1 >= pageCount}
                  onClick={() => setResourcePage(currentPage + 1)}
                >
                  Next resources
                </button>
              </div>
            </div>
          )}
        </section>
      </div>
      <details
        className={styles.secondaryDetails}
        id="assessment-findings-details"
        open
        hidden={reviewView !== "assessment"}
      >
        <summary>
          {guided ? "Assessment overview" : "Source assessment findings"}{" "}
          <span>
            {assessment
              ? `${allFindingGroups.length} issue group${allFindingGroups.length === 1 ? "" : "s"} · ${findings.length} observation${findings.length === 1 ? "" : "s"}`
              : "Awaiting assessment"}
          </span>
        </summary>
        <section className={shared.panel} aria-labelledby="source-findings">
          <div className={styles.sectionHeading}>
            <div>
              <h2 id="source-findings">
                {guided ? "Findings by severity" : "Source assessment findings"}
              </h2>
              <p>
                Source concerns to review during planning. These are not target
                compatibility results.
              </p>
            </div>
            <span className={shared.badge}>
              {ready
                ? "Assessment complete"
                : guided && assessment
                  ? "Previous assessment"
                  : "Awaiting assessment"}
            </span>
          </div>
          {assessment && (
            <>
              {guided && (
                <SeverityOverview
                  items={scopedFindings}
                  selected={severity}
                  select={setSeverity}
                />
              )}
              <div
                className={
                  guided ? guidedStyles.filters : styles.findingControls
                }
              >
                {guided && (
                  <label>
                    Find observations
                    <input
                      type="search"
                      placeholder="Resource, namespace or recommendation"
                      value={findingSearch}
                      onChange={(e) => setFindingSearch(e.target.value)}
                    />
                  </label>
                )}
                <label>
                  Findings view
                  <select
                    aria-label="Findings view"
                    value={findingGroup}
                    onChange={(event) => setFindingGroup(event.target.value)}
                  >
                    <option value="application">
                      Application and shared dependencies (
                      {
                        findings.filter(
                          (item) =>
                            discoveryScope(item.namespace) === "application",
                        ).length
                      }{" "}
                      observations)
                    </option>
                    <option value="platform">
                      Known platform namespaces (
                      {
                        findings.filter(
                          (item) =>
                            discoveryScope(item.namespace) === "platform",
                        ).length
                      }{" "}
                      observations)
                    </option>
                    <option value="cluster">
                      Cluster-scoped / no namespace (
                      {
                        findings.filter(
                          (item) =>
                            discoveryScope(item.namespace) === "cluster",
                        ).length
                      }{" "}
                      observations)
                    </option>
                    <option value="all">
                      All findings ({findings.length} observations)
                    </option>
                  </select>
                </label>
                {guided && (
                  <button
                    type="button"
                    className="button button-secondary"
                    onClick={() => {
                      setFindingGroup("all");
                      setSeverity("");
                      setFindingSearch("");
                    }}
                  >
                    Clear filters
                  </button>
                )}
                <p>
                  All findings are shown by default. Namespace classification is
                  a viewing hint; cluster-scoped resources are listed
                  separately. Confirm ownership and dependencies during scope
                  selection.
                </p>
              </div>
            </>
          )}
          {!assessment ? (
            <p className={shared.empty}>No assessment has completed yet.</p>
          ) : !findings.length ? (
            <p>
              No source findings were reported by the current assessment rules.
            </p>
          ) : (
            <div className={styles.findings}>
              {!visibleFindings.length && <p>No findings in this view.</p>}
              <p className={styles.findingSummary}>
                {groupedFindings.length} issue group
                {groupedFindings.length === 1 ? "" : "s"} ·{" "}
                {visibleFindings.length} observation
                {visibleFindings.length === 1 ? "" : "s"} in this view.
                Observations are review checks, not a count of failures. Expand
                a group for every original message and recommendation.
              </p>
              {groupedFindings.map((group) => (
                <details key={group.key} className={styles.findingIssue}>
                  <summary>
                    <span
                      className={guided ? guidedStyles.level : styles.severity}
                      data-level={group.severity}
                    >
                      {group.severity}
                    </span>
                    <span>
                      <strong>{group.observations[0].message}</strong>
                      <small>
                        {group.code} · {group.category}
                      </small>
                    </span>
                    <span className={styles.issueCounts}>
                      {group.observations.length} observation
                      {group.observations.length === 1 ? "" : "s"}
                      <br />
                      {group.resources.size} resource reference
                      {group.resources.size === 1 ? "" : "s"}
                      {group.unlinked > 0
                        ? ` · ${group.unlinked} without a resource name`
                        : ""}
                    </span>
                    <ChevronRight size={16} aria-hidden="true" />
                  </summary>
                  {group.observations.map((item, index) => (
                    <article key={index}>
                      <div>
                        <strong>
                          {item.resourceName
                            ? `${item.resourceKind ? item.resourceKind + " / " : ""}${item.resourceName}`
                            : "Resource not specified"}
                        </strong>
                        <p>
                          {item.namespace ??
                            "Cluster-scoped / no namespace reported"}
                        </p>
                        <p>{item.message}</p>
                        {item.remediation && (
                          <p>
                            {guided && <strong>Recommendation · </strong>}
                            {item.remediation}
                          </p>
                        )}
                        {guided && item.resolutionSteps?.length ? (
                          <>
                            <strong>Resolution steps</strong>
                            <ol>
                              {item.resolutionSteps.map((step, n) => (
                                <li key={n}>{step}</li>
                              ))}
                            </ol>
                          </>
                        ) : null}
                      </div>
                    </article>
                  ))}
                </details>
              ))}
            </div>
          )}
        </section>
      </details>
    </>
  );
  const contextAlert = (
    <>
      {" "}
      {(sourceQuery.isError ||
        customerQuery.isError ||
        (sourceQuery.data && !sourceOwned)) && (
        <p role="alert" className={shared.error}>
          Unable to confirm the customer and source registration. Discovery is
          unavailable until ownership can be verified.{" "}
          <button
            onClick={() => {
              void sourceQuery.refetch();
              void customerQuery.refetch();
            }}
          >
            Retry context
          </button>
        </p>
      )}
    </>
  );
  const connectionNotices = (
    <>
      {" "}
      {(canStart || canAssess) &&
        !connectionSettings.data?.readyForDiscovery && (
          <p role="status">
            {connectionSettings.isError
              ? "Unable to check repository and registry access."
              : connectionSettings.isPending
                ? "Checking repository and registry access…"
                : "Repository and registry discovery setup is incomplete. Verify the required source access, or explicitly choose inventory-only discovery."}{" "}
            Use Configure source access to review the settings.
          </p>
        )}
      <div className={ready ? styles.completedActions : styles.runActions}>
        {waitingForConnector && installationCheck?.canRestore && (
          <button
            className={shared.primary}
            disabled={
              busy || recovering || !sourceOwned || (guided && !verifiedSource)
            }
            onClick={restoreConnection}
          >
            {recovering
              ? "Restoring connection…"
              : busy
                ? "Checking recovery…"
                : "Restore source connection"}
          </button>
        )}
        {(query.isError || sourceQuery.isError || timedOut) && (
          <button
            disabled={busy}
            aria-busy={query.isFetching || sourceQuery.isFetching}
            onClick={refreshStatus}
          >
            Retry status check
          </button>
        )}
      </div>
      {waitingForConnector && (!guided || verifiedSource) && (
        <div className={styles.caution} role="status">
          <strong>Source registration: {sourceId}</strong>
          <p>
            Last heartbeat: {typeof seen === "string" ? seen : "Not reported"}.
          </p>
          <p>
            {installationCheck?.message ??
              "Recovery diagnostics are unavailable. Refresh status to check again."}
          </p>
          {Boolean(installationCheck?.conflicts.length) && (
            <p>
              Other live registrations on this host:{" "}
              {installationCheck!.conflicts
                .map((item) => `${item.customerName} (${item.sourceClusterId})`)
                .join(", ")}
              . Restoring replaces the connector credentials on this
              installation; those registrations will stop receiving heartbeats.
            </p>
          )}
          <p>
            The existing registration is reused. No customer ownership,
            assessment scope, target environment or application workload is
            changed.
          </p>
        </div>
      )}
      {recoveryMessage && <p role="status">{recoveryMessage}</p>}
    </>
  );
  const statusNotices = (
    <>
      {" "}
      {timedOut && !waitingForConnector && !recovering && (
        <p role="status" className={styles.caution}>
          Discovery is taking longer than expected. Check the source connector
          and API access; use Retry status check to check progress. No completed
          assessment has been inferred.
        </p>
      )}
      {query.isError && (
        <p role="alert" className={shared.error}>
          Status refresh failed. Displaying the last received evidence. Refresh
          successfully before opening the workspace.
        </p>
      )}
      {error && (
        <p role="alert" className={shared.error}>
          {error}
        </p>
      )}
    </>
  );
  const accessLink = (
    <>
      {sourceId && (
        <Link
          className="button button-secondary"
          href={`/migrations/${migrationId}/source-access`}
        >
          Configure source access
        </Link>
      )}
    </>
  );
  if (guided) {
    const current = verifiedSource && ready && !query.isError;
    return (
      <DiscoveryGuide
        key={migrationId + ":" + migration.status}
        name={migration.name}
        customer={customerQuery.data?.name ?? migration.customerId}
        source={verifiedSource ? sourceQuery.data : undefined}
        fresh={verifiedSource && sourceFresh}
        headingAction={
          <Link className="button button-secondary" href="/migrations">
            <ArrowLeft size={15} /> All migrations
          </Link>
        }
        sourceAccess={accessLink}
        access={
          !verifiedSource || connectionSettings.isError
            ? "Unavailable"
            : connectionSettings.isPending
              ? "Checking"
              : connectionSettings.data?.readyForDiscovery
                ? connectionSettings.data.configuration?.inventoryOnly
                  ? "Inventory only"
                  : "Verified"
                : "Setup required"
        }
        canAssess={Boolean(
          canAssess &&
          verifiedSource &&
          sourceFresh &&
          connectionSettings.data?.readyForDiscovery &&
          !query.isError &&
          !busy &&
          !recovering,
        )}
        rows={
          verifiedSource
            ? namespaces.map((item) => ({
                name: item.name,
                category: namespaceCategory(item.name),
                workloads: catalogueWorkloads(item.resourceCounts),
                claims: item.resourceCounts.PersistentVolumeClaim ?? 0,
              }))
            : []
        }
        notices={
          <div className={guidedStyles.notices}>
            {contextAlert}
            {sourceOwned &&
              sourceQuery.data &&
              !verifiedSource &&
              !sourceQuery.isError && (
                <p role="alert" className={shared.error}>
                  The source registration differs from this assessment. Reload
                  the page.
                </p>
              )}
            {verifiedSource &&
              !sourceFresh &&
              !waitingForConnector &&
              (canStart || canAssess) && (
                <p role="status" className={styles.caution}>
                  A recent heartbeat is required. Check the source connector,
                  then reload this page.
                </p>
              )}
            {connectionNotices}
            {statusNotices}
          </div>
        }
        actions={workspaceControls}
        status={migration.status}
        running={running}
        waiting={waitingForConnector}
        recovering={recovering}
        timedOut={timedOut}
        canDiscover={Boolean(
          canStart &&
          verifiedSource &&
          sourceFresh &&
          connectionSettings.data?.readyForDiscovery &&
          !query.isError,
        )}
        ready={current}
        catalogue={verifiedSource && catalogue ? namespaces.length : undefined}
        inventory={verifiedSource ? inventory?.resourceCount : undefined}
        controllers={summary.controllers + summary.batch}
        findings={verifiedSource ? findings : []}
        groups={allFindingGroups.length}
        hasAssessment={Boolean(verifiedSource && assessment)}
        view={reviewView}
        selectView={setReviewView}
      >
        {verifiedSource && discoveryDiagnostics}
      </DiscoveryGuide>
    );
  }
  return (
    <div
      data-source-discovery
      className={`${shared.screen} ${styles.discoveryScreen} ${journey.screen}`}
    >
      <PageHeading
        title="Source & Discover"
        description={
          ready && sourceFresh
            ? "Discovery complete. Review source inventory and assessment findings."
            : "Discover the source cluster and assess its workloads before choosing migration scope."
        }
        icon={<Network size={20} />}
        action={accessLink}
      />
      <div className={journey.workflow}>
        {" "}
        <MigrationWorkflow
          active={2}
          hideConnection
          completed={sourceFresh || ready ? [1] : []}
        />
      </div>
      <section className={styles.context} aria-label="Migration context">
        <div>
          <FileText size={18} aria-hidden="true" />
          <div>
            <small>Assessment</small>
            <strong>{migration.name}</strong>
          </div>
        </div>
        <div>
          <Building2 size={18} aria-hidden="true" />
          <div>
            <small>Customer</small>
            <strong>{customerQuery.data?.name ?? migration.customerId}</strong>
          </div>
        </div>
        <div>
          <Network size={18} aria-hidden="true" />
          <div>
            <small>Source cluster</small>
            <strong>
              {(sourceQuery.data?.name ?? sourceId) || "No source selected"}
            </strong>
            <span>
              {sourceQuery.data?.distribution ?? "Distribution not reported"} ·{" "}
              {sourceQuery.data?.region ?? "Location not reported"}
            </span>
          </div>
        </div>
      </section>

      {contextAlert}
      <section
        className={`${shared.panel} ${styles.run} ${ready ? styles.runComplete : ""}`}
        aria-label="Discovery progress"
        hidden={
          ready &&
          sourceFresh &&
          !query.isError &&
          !error &&
          !recoveryMessage &&
          !recovering
        }
      >
        <div className={styles.phase}>
          {recovering || (running && !waitingForConnector) ? (
            <LoaderCircle className={shared.spinner} size={24} />
          ) : ready ? (
            <CheckCircle2 size={24} />
          ) : (
            <Search size={24} />
          )}
          <div>
            <h2>{phase}</h2>
            <p>
              {recovering
                ? "Restoring this customer's existing registration. Discovery will resume when its connector reports a heartbeat."
                : waitingForConnector
                  ? "The connector for this assessment's source registration has no recent heartbeat. Inventory collection is waiting; it is not making progress."
                  : running
                    ? "Collecting source evidence. This panel stays visible while status updates in the background."
                    : ready
                      ? "Review the inventory and assessment below, then choose migration scope."
                      : canAssess
                        ? "The connector has discovered the namespace catalogue. Run the source assessment to collect detailed resource evidence."
                        : "Discover namespaces first, then assess application workloads and their associated resources."}
            </p>
          </div>
        </div>
        {connectionNotices}
        {!ready && (
          <ol className={styles.phases}>
            {[
              "Namespace catalogue",
              "Detailed source inventory",
              "Source assessment",
            ].map((label, index) => (
              <li key={label}>
                <CheckCircle2
                  size={16}
                  className={
                    (index === 0 ? catalogue : index === 1 ? inventory : ready)
                      ? shared.complete
                      : styles.pending
                  }
                />
                {label}
                <span>
                  {(index === 0 ? catalogue : index === 1 ? inventory : ready)
                    ? "Complete"
                    : "Pending"}
                </span>
              </li>
            ))}
          </ol>
        )}
        {statusNotices}
      </section>
      {sourceOwned && (
        <>
          <section className={shared.panel} aria-label="Discovery results">
            <div className={styles.reviewHeading}>
              <div>
                <h2>
                  Discovery &amp; assessment{" "}
                  <HelpTip label="Discovery and assessment">
                    Review what is running and the source findings. Choose what
                    to migrate in the next step.
                  </HelpTip>
                </h2>
              </div>
              <nav
                className={styles.reviewTabs}
                aria-label="Discovery results views"
              >
                <button
                  type="button"
                  aria-pressed={reviewView === "inventory"}
                  onClick={() => setReviewView("inventory")}
                >
                  Inventory
                </button>
                <button
                  type="button"
                  aria-pressed={reviewView === "assessment"}
                  onClick={() => setReviewView("assessment")}
                >
                  Assessment {assessment ? `(${findings.length})` : ""}
                </button>
              </nav>
            </div>
            {discoveryDiagnostics}
          </section>
        </>
      )}
      {workspaceControls()}
    </div>
  );
}

function formatObservedTime(value?: string) {
  if (!value) return "Not reported";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "Not reported"
    : date.toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      });
}
