"use client";

import {
  ArrowLeft,
  ArrowRight,
  Boxes,
  CheckCircle2,
  ClipboardCheck,
  Database,
  Files,
  FileArchive,
  Link2,
  PackageOpen,
  GitBranch,
  HardDrive,
  Info,
  Layers,
  LockKeyhole,
  Network,
  Pencil,
  Save,
  Search,
  Server,
  ShieldCheck,
  Workflow,
} from "lucide-react";
import ui from "./migration-evidence.module.css";
import { Guidance, RecordFields, State } from "./migration-evidence";
import Link from "next/link";
import { HelpTip } from "@/shared/components/help-tip";
import { WorkspaceHeading } from "@/shared/components/workspace-heading";
import { WorkloadDependencies } from "./workload-dependencies";
import guide from "./source-guide.module.css";
import { PageHeading } from "@/shared/components/ui";
import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { useAuth } from "@/shared/auth/auth-provider";
import { hasPermission } from "@/shared/auth/permissions";
import { runtimeConfig } from "@/shared/config/runtime-config";
import { ApiError, normalizeApiError } from "@/shared/api/client";
import { useCluster } from "@/modules/cluster-management/hooks/queries";
import { clusters } from "@/modules/cluster-management/service";
import type { Cluster } from "@/modules/cluster-management/model";
import type {
  Assessment,
  Migration,
  MigrationDeploymentSource,
  MigrationPlanningDraft,
  MigrationStorageMapping,
  SourceInventory,
} from "./model";
import {
  migrations,
  sourceClusters,
  type TargetCompatibilityResponse,
} from "./service";
import { ArtifactWorkspacePanel } from "./artifact-workspace-panel";
import { RuntimeValidationPanel } from "./runtime-validation-panel";
import { TargetCompatibilityEvidence } from "./target-compatibility-evidence";
import targetView from "./target-compatibility-workspace.module.css";
import { MigrationActions } from "./migration-actions";
import { AssociatedResourcesTable } from "./associated-resources-table";
import flow from "./migration-experience.module.css";
import { DeploymentEvidencePanel } from "./deployment-evidence-panel";
import {
  MigrationNavigation,
  reviewSteps,
  ViewTabs,
} from "./migration-navigation";
import {
  MigrationViews,
  ReviewScope,
  stageFor,
  viewTitle,
  type MigrationView,
} from "./migration-views";
import {
  applicationKinds,
  namedResources,
  restoredWorkloadKeys,
  scopeKey,
  selectedApplicationScope,
} from "./source-migration-scope";
import styles from "./source-migration-workspace.module.css";

const SCOPE_SAVED_NOTICE =
  "Migration scope saved. Only selected application workloads and observed dependencies are included.";

function statusLabel(value: string) {
  const text = value.replaceAll("_", " ").toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function SourceMigrationWorkspace({
  migration: initial,
  enterScope = false,
  resume = false,
  assessment,
  inventory,
}: {
  migration: Migration;
  enterScope?: boolean;
  resume?: boolean;
  assessment: Assessment;
  inventory: SourceInventory;
}) {
  const { identity } = useAuth();
  const cache = useQueryClient();
  const [migration, setMigration] = useState(initial);
  const [sessionExport, setSessionExport] = useState<{
    scope: string;
    workspaceId: string;
    exportId: string;
  } | null>(null);
  const exportScope = JSON.stringify([
    identity?.subject,
    identity?.authorizationRevision,
    migration.migrationId,
    migration.version,
    migration.targetConfiguration.clusterId,
    inventory.inventoryDigest,
  ]);
  const saved = (
    migration.planningDraft?.schemaVersion === 1
      ? migration.planningDraft
      : undefined
  ) as MigrationPlanningDraft | undefined;
  const [scopeView, setScopeView] = useState<
    "selection" | "dependencies" | "artifacts"
  >("selection");
  const [filesStage, setFilesStage] = useState(1);
  const [editMatches, setEditMatches] = useState(false);
  const [selected, setSelected] = useState(() =>
    restoredWorkloadKeys(inventory.resources, saved),
  );
  const [browsingNamespaces, setBrowsingNamespaces] = useState<string[]>(
    saved?.selectedNamespaces ?? [],
  );
  const [search, setSearch] = useState("");
  const [deploymentSources] = useState<MigrationDeploymentSource[]>(
    saved?.deploymentSources ?? [],
  );
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [targetId, setTargetId] = useState(
    String(migration.targetConfiguration.clusterId ?? ""),
  );
  const [mappingEditsByTarget, setMappingEditsByTarget] = useState<
    Partial<Record<string, MigrationStorageMapping[]>>
  >({});
  const [compatibility, setCompatibility] =
    useState<TargetCompatibilityResponse | null>(null);
  const canEdit =
    hasPermission(identity, "migration.edit") &&
    ["ASSESSMENT_READY", "REJECTED"].includes(migration.status);
  const canApprove = hasPermission(identity, "migration.approve");
  const reviewerView = canApprove && !canEdit;
  const scope = useMemo(
    () => selectedApplicationScope(inventory.resources, selected),
    [inventory.resources, selected],
  );
  const resources = namedResources(inventory.resources);
  const namespaces = [
    ...new Set(
      resources.flatMap((r) =>
        r.kind === "Namespace" ? [r.name] : r.namespace ? [r.namespace] : [],
      ),
    ),
  ].sort();
  const workloads = resources.filter(
    (r) =>
      applicationKinds.has(r.kind) &&
      browsingNamespaces.includes(r.namespace ?? "") &&
      `${r.name} ${r.kind}`.toLowerCase().includes(search.toLowerCase()),
  );
  const visibleSelectedCount = workloads.filter((r) =>
    selected.has(scopeKey(r)),
  ).length;
  function selectVisibleWorkloads(include: boolean) {
    if (busy || !canEdit || !workloads.length) return;
    setSelected((current) => {
      const next = new Set(current);
      for (const resource of workloads) {
        if (include) next.add(scopeKey(resource));
        else next.delete(scopeKey(resource));
      }
      return next;
    });
    markDirty();
  }
  const pvcs = scope.dependencies.filter(
    (r) => r.kind === "PersistentVolumeClaim",
  );
  const mappableClaims = pvcs.filter(
    (claim): claim is typeof claim & { namespace: string } =>
      Boolean(claim.namespace),
  );
  const mappingEdits = mappingEditsByTarget[targetId];
  const savedMappings = saved?.storageMappings ?? [];
  const savedScope =
    saved?.workflow === "SOURCE_FIRST" &&
    saved.inventoryDigest === inventory.inventoryDigest &&
    saved.assessmentVersion === assessment.assessmentVersion &&
    saved.resources.some((r) => !r.dependency && applicationKinds.has(r.kind));
  const [step, setStep] = useState(() =>
    !enterScope && !reviewerView && savedScope && targetId ? 4 : 3,
  );
  const [packageStep, setPackageStep] = useState(0);
  const [targetPane, setTargetPane] = useState<
    "target" | "destination" | "storage"
  >(targetId ? "target" : "destination");
  const preparationEnabled =
    canEdit &&
    !!identity?.subject &&
    !!savedScope &&
    !!targetId &&
    runtimeConfig().migrationTargetPreparation === true;
  const [view, setView] = useState<MigrationView>(() =>
    resume && !enterScope && preparationEnabled ? "plan" : "target",
  );
  const [runtimeBusy, setRuntimeBusy] = useState(false);
  const locked = busy || runtimeBusy;
  const hasTarget = Boolean(
    savedScope &&
    !dirty &&
    targetId &&
    targetId === migration.targetConfiguration?.clusterId,
  );
  const active =
    step === 3
      ? reviewerView
        ? 1
        : 3
      : step === 5
        ? 5
        : stageFor(view, reviewerView);
  function go(next: MigrationView) {
    if (locked) return;
    setStep(4);
    if (next === "target")
      setTargetPane(
        canEdit && (step === 3 || !targetId) ? "destination" : "target",
      );
    if (step === 4) setNotice("");
    setView(next);
  }
  function openTargetPane(next: typeof targetPane) {
    if (locked) return;
    setNotice("");
    setView("target");
    setTargetPane(next);
  }
  function selectStage(i: number) {
    if (reviewerView) {
      if (i === 1) setStep(3);
      else go(i === 2 ? "plan" : i === 3 ? "staging" : "receipts");
    } else if (i === 3) {
      setStep(3);
      setScopeView("selection");
    } else go(i === 4 ? "target" : i === 5 ? "plan" : "staging");
  }
  const scopeAlreadySaved = savedScope && !dirty;
  const source = useQuery({
    queryKey: [
      "workspace-source",
      migration.sourceConfiguration.sourceClusterId,
    ],
    queryFn: () =>
      sourceClusters.get(String(migration.sourceConfiguration.sourceClusterId)),
    enabled: Boolean(migration.sourceConfiguration.sourceClusterId),
    retry: false,
  });
  const targets = useQuery({
    queryKey: ["migration-targets", migration.customerId],
    enabled: step >= 4 && canEdit,
    retry: false,
    queryFn: async () => {
      const first = await clusters.list({
        page: 0,
        pageSize: 100,
        status: "ACTIVE",
      });
      const items: Cluster[] = [...first.items];
      for (let page = 1; page < first.pagination.totalPages; page++)
        items.push(
          ...(await clusters.list({ page, pageSize: 100, status: "ACTIVE" }))
            .items,
        );
      return items.filter(
        (c) =>
          c.customerId === migration.customerId &&
          c.status === "ACTIVE" &&
          c.platform === "EKS" &&
          c.workflow?.ownershipStatus !== "ARCHIVED",
      );
    },
  });
  const storedCompatibility = useQuery({
    queryKey: [
      "source-first-compatibility",
      migration.migrationId,
      migration.version,
      targetId,
    ],
    queryFn: () => migrations.targetCompatibility(migration.migrationId),
    enabled:
      step >= 4 &&
      Boolean(savedScope) &&
      !dirty &&
      Boolean(targetId) &&
      targetId === migration.targetConfiguration.clusterId,
    retry: false,
  });
  const targetCompatibility =
    !dirty && targetId === migration.targetConfiguration.clusterId
      ? (compatibility ?? storedCompatibility.data ?? null)
      : null;
  const currentCompatibility =
    busy || mappingEdits ? null : targetCompatibility;
  const observedStorageClasses =
    targetCompatibility?.storageEvidence?.targetStorageClasses ?? [];
  const destination = targets.data?.find((c) => c.clusterId === targetId);
  // The directory is a summary. Resolve metadata only for a visible, eligible target.
  const detailId =
    step === 4 && view === "target" && canEdit && targetPane !== "storage"
      ? (destination?.clusterId ?? "")
      : "";
  const detail = useCluster(detailId);
  const matchingDetail =
    detailId &&
    detail.data?.clusterId === detailId &&
    detail.data.customerId === migration.customerId &&
    detail.data.environmentId === destination?.environmentId &&
    detail.data.platform === destination?.platform;
  const configuration = matchingDetail ? detail.data?.configuration : undefined;
  const configuredVersion = configuration?.kubernetesVersion;
  const region = configuration?.region;
  const versionLabel = detail.isPending
    ? "Loading cluster details…"
    : detail.isError || !matchingDetail
      ? "Could not load cluster details"
      : typeof configuredVersion === "string" && configuredVersion.trim()
        ? configuredVersion.trim()
        : "Not recorded in Cluster Management";
  const pendingClaims = mappableClaims.filter(
    (claim) =>
      (mappingEdits ?? []).some(
        (m) => m.namespace === claim.namespace && m.sourceClaim === claim.name,
      ) ||
      !savedMappings.some(
        (m) =>
          m.namespace === claim.namespace &&
          m.sourceClaim === claim.name &&
          m.status === "REVIEWED",
      ),
  );
  const reviewedClaims = mappableClaims.length - pendingClaims.length;
  const nextClaimField = useRef<HTMLInputElement>(null);
  const [focusClaim, setFocusClaim] = useState("");
  const claimEvidence = currentCompatibility?.storageEvidence?.claims.find(
    (c) => JSON.stringify([c.namespace, c.name]) === focusClaim,
  );
  const targetHint = busy
    ? "Checking the selected scope…"
    : dirty || !savedScope
      ? "Save the migration scope before assessment."
      : !targetId
        ? "Select a destination to enable assessment."
        : !destination
          ? "Wait for an active destination."
          : mappingEdits
            ? "Assess edited mappings before confirming them."
            : !currentCompatibility
              ? "Assess the target to refresh evidence."
              : reviewedClaims < mappableClaims.length
                ? "Review each claim and reassess after each confirmation."
                : "Review the package before requesting admission.";
  const hasClaims = mappableClaims.length > 0;
  const showChecks = !canEdit || targetPane === "target";
  const showStorage = canEdit && targetPane === "storage";
  const showDestination = !canEdit || targetPane === "destination";
  function preparationTabs(
    packageIndex = -1,
    back?: (n: number) => void,
    loading = false,
  ) {
    const packageIds = ["export", "images", "bindings", "preview"] as const;
    const available = Boolean(currentCompatibility && hasTarget && identity);
    return (
      <ViewTabs<typeof targetPane | (typeof packageIds)[number]>
        label="Migration detail views"
        active={packageIndex < 0 ? targetPane : packageIds[packageIndex]}
        locked={locked || loading}
        items={[
          [
            "destination",
            <>
              <Server size={16} aria-hidden />
              Destination
            </>,
          ],
          [
            "target",
            <>
              <ShieldCheck size={16} aria-hidden />
              Target Compatibility
            </>,
            !targetId,
          ],
          [
            "storage",
            <>
              <Database size={16} aria-hidden />
              Storage
            </>,
            !hasTarget || !hasClaims,
          ],
          [
            "export",
            <>
              <FileArchive size={16} aria-hidden />
              Source export
            </>,
            !available,
          ],
          [
            "images",
            <>
              <Boxes size={16} aria-hidden />
              Image mappings
            </>,
            !available || packageIndex < 1,
          ],
          [
            "bindings",
            <>
              <Link2 size={16} aria-hidden />
              Claim bindings
            </>,
            !available || packageIndex < 2,
          ],
          [
            "preview",
            <>
              <PackageOpen size={16} aria-hidden />
              Preview
            </>,
            !available || packageIndex < 3,
          ],
        ]}
        onChange={(next) => {
          if (next === "destination" || next === "target" || next === "storage")
            openTargetPane(next);
          else if (back) back(packageIds.indexOf(next));
          else if (next === "export" && available) go("package");
        }}
      />
    );
  }
  const markDirty = () => {
    setDirty(true);
    setCompatibility(null);
    setNotice("");
  };
  function browseNamespace(ns: string, included: boolean) {
    setBrowsingNamespaces((current) =>
      included ? [...current, ns] : current.filter((n) => n !== ns),
    );
    if (!included) {
      setSelected(
        (current) =>
          new Set(
            [...current].filter(
              (key) =>
                !resources.some(
                  (r) => r.namespace === ns && scopeKey(r) === key,
                ),
            ),
          ),
      );
      markDirty();
    }
  }
  function openSourceChecks() {
    setEditMatches(false);
    setScopeView("artifacts");
    setFilesStage(1);
  }

  async function saveScope(continueToFiles = false) {
    if (scopeAlreadySaved) {
      if (continueToFiles) openSourceChecks();
      return;
    }
    if (!scope.workloads.length) {
      setError(
        "Select at least one application workload. Selecting a namespace does not select its workloads.",
      );
      return;
    }
    setBusy(true);
    setError("");
    try {
      const draft: MigrationPlanningDraft = {
        schemaVersion: 1,
        workflow: "SOURCE_FIRST",
        mode: "SELECTED_WORKLOADS",
        assessmentVersion: assessment.assessmentVersion,
        inventoryDigest: inventory.inventoryDigest,
        selectedNamespaces: scope.namespaces,
        resources: scope.resources,
        deploymentSources: deploymentSources.filter((s) =>
          selected.has(scopeKey(s.workload)),
        ),
        remediations: saved?.remediations ?? [],
        storageMappings:
          saved?.storageMappings?.filter((m) =>
            pvcs.some(
              (p) => p.namespace === m.namespace && p.name === m.sourceClaim,
            ),
          ) ?? [],
        dataStrategy: "DATA_MIGRATION_HANDLED_SEPARATELY",
        notes: saved?.notes ?? "",
      };
      const result = await migrations.update(migration.migrationId, {
        version: migration.version,
        planningDraft: draft,
        changeReason:
          "Save selected application scope and deployment source metadata",
      });
      setMigration(result);
      setDirty(false);
      setCompatibility(null);
      setNotice(SCOPE_SAVED_NOTICE);
      void cache.invalidateQueries({ queryKey: ["migrations"] });
      if (continueToFiles) openSourceChecks();
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setBusy(false);
    }
  }
  // A saved export only needs fresh evidence. Do not rewrite the destination
  // or the reviewed storage mappings as part of this recovery.
  async function reassessSavedTarget() {
    if (
      !canEdit ||
      !hasTarget ||
      !destination ||
      !currentCompatibility ||
      locked
    ) {
      throw new ApiError(
        "Open Destination and check that the saved cluster is active and available.",
        409,
        "TARGET_NOT_READY",
      );
    }
    await migrations.analyzeTarget(migration.migrationId);
    const { data } = await storedCompatibility.refetch({ throwOnError: true });
    if (
      data?.migrationId !== migration.migrationId ||
      data.targetClusterId !== targetId ||
      data.assessmentVersion !== assessment.assessmentVersion
    ) {
      throw new ApiError(
        "The migration changed. Reopen the saved scope and review its destination.",
        409,
        "TARGET_CONTEXT_CHANGED",
      );
    }
    setCompatibility(data);
  }

  async function assessTarget() {
    if (!saved || !savedScope || dirty || !targetId) return;
    const target = targets.data?.find((c) => c.clusterId === targetId);
    if (!target) {
      setError(
        "Select an available target cluster belonging to this customer.",
      );
      return;
    }
    setBusy(true);
    setError("");
    setCompatibility(null);
    try {
      const result = await migrations.update(migration.migrationId, {
        version: migration.version,
        changeReason: "Select target for the saved application migration scope",
        target: {
          platform: "EKS",
          targetType: "EXISTING_CLUSTER",
          clusterId: target.clusterId,
          clusterName: target.clusterName,
          environmentId: target.environmentId,
          environmentApprovedVersion: target.environmentApprovedVersion,
          endpointAccess: "PRIVATE",
        },
      });
      setMigration(result);
      if (mappingEdits) {
        const mappings = [...mappingEdits, ...savedMappings];
        const updatedDraft = await migrations.update(migration.migrationId, {
          version: result.version,
          changeReason: "Save target storage mappings for the selected PVCs",
          planningDraft: {
            ...saved,
            storageMappings: mappableClaims.flatMap((claim) => {
              const mapping = mappings.find(
                (item) =>
                  item.namespace === claim.namespace &&
                  item.sourceClaim === claim.name,
              );
              return mapping ? [mapping] : [];
            }),
          },
        });
        setMigration(updatedDraft);
        setMappingEditsByTarget((current) => ({
          ...current,
          [targetId]: undefined,
        }));
      }
      await migrations.analyzeTarget(migration.migrationId);
      setCompatibility(
        await migrations.targetCompatibility(migration.migrationId),
      );
      if (targetPane !== "storage") setTargetPane("target");
      setNotice("");
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setBusy(false);
    }
  }
  async function reviewStorageMapping(mapping: MigrationStorageMapping) {
    if (
      !saved ||
      !savedScope ||
      !canEdit ||
      busy ||
      dirty ||
      mappingEdits ||
      !currentCompatibility
    )
      return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await migrations.update(migration.migrationId, {
        version: migration.version,
        changeReason: `Review target storage mapping for ${mapping.namespace}/${mapping.sourceClaim}`,
        planningDraft: {
          ...saved,
          storageMappings: savedMappings.map((item) =>
            item === mapping ? { ...item, status: "REVIEWED" } : item,
          ),
        },
      });
      setMigration(result);
      setCompatibility(null);
      setNotice(
        `Storage mapping reviewed for ${mapping.namespace}/${mapping.sourceClaim}.`,
      );
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setBusy(false);
    }
  }

  const matchingRepository =
    step === 3 &&
    !reviewerView &&
    scopeView === "artifacts" &&
    filesStage === 1;
  const collecting =
    step === 3 &&
    !reviewerView &&
    scopeView === "artifacts" &&
    filesStage === 2 &&
    scopeAlreadySaved;
  const inspecting =
    step === 3 && !reviewerView && scopeView === "dependencies";
  const inspectionPage = matchingRepository || collecting || inspecting;
  // The workspace changes panels without changing routes. Keep refreshes and
  // field edits in place, but start a newly selected panel at its heading.
  const panel =
    step === 3
      ? scopeView + "/" + filesStage
      : step === 4
        ? view === "package"
          ? "package/" + packageStep
          : view === "target"
            ? targetPane
            : view
        : "review";
  const previousPanel = useRef(panel);
  const workspace = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (previousPanel.current === panel) return;
    previousPanel.current = panel;
    const main = workspace.current?.closest("main");
    if (!main) return;
    main.scrollTop = 0;
    if (document.scrollingElement) document.scrollingElement.scrollTop = 0;
    main.focus({ preventScroll: true });
  }, [panel]);
  // A direct resume link skips the report screen. Require the same source ownership.
  if (resume && preparationEnabled) {
    if (source.isLoading)
      return <p role="status">Checking the saved source…</p>;
    if (
      !source.isSuccess ||
      source.data.customerId !== migration.customerId ||
      source.data.sourceClusterId !==
        migration.sourceConfiguration.sourceClusterId
    ) {
      return (
        <section className={styles.panel}>
          <p role="alert">
            The source for this assessment could not be verified.
          </p>
          <Link href={`/migrations/${migration.migrationId}/discovery`}>
            Review source discovery
          </Link>
        </section>
      );
    }
  }
  return (
    <div
      ref={workspace}
      className={styles.workspace}
      data-inspection={inspectionPage || undefined}
    >
      {collecting ? null : matchingRepository || inspecting ? (
        <WorkspaceHeading>
          <header className={guide.heading}>
            <div>
              <h1>
                {inspecting
                  ? "Inspect workload dependencies"
                  : "Match repository files to workloads"}
              </h1>
              <p>
                {inspecting
                  ? "Follow the references for a selected workload. Review shared resources before saving."
                  : "Confirm the repository revision and dependency namespaces for the saved workload selection."}
              </p>
            </div>
            <div className={guide.headingActions}>
              <Link href="/migrations" className="button button-secondary">
                <ArrowLeft size={15} /> All migrations
              </Link>
              <strong>
                <Boxes size={15} aria-hidden />
                {scope.workloads.length}{" "}
                {scope.workloads.length === 1 ? "workload" : "workloads"}
                {dirty ? " · Unsaved" : ""}
              </strong>
            </div>
          </header>
        </WorkspaceHeading>
      ) : (
        <PageHeading
          title={
            step === 3
              ? reviewerView
                ? "Review submitted workloads"
                : "Migration scope"
              : step === 5
                ? "Review scope & readiness"
                : view === "target" && canEdit && targetPane === "storage"
                  ? "Map target storage"
                  : view === "target" && canEdit && targetPane === "destination"
                    ? "Choose a destination"
                    : view === "package"
                      ? [
                          "Select a source export",
                          "Map container images",
                          "Review claim bindings",
                          "Preview the deployment package",
                        ][packageStep]
                      : viewTitle(view, reviewerView)
          }
          description={
            step === 3
              ? reviewerView
                ? "Check the saved selection and its dependencies."
                : "Choose workloads, match repository files and collect the source package."
              : step === 5
                ? "Inspect the saved migration evidence."
                : view === "target" && canEdit && targetPane === "storage"
                  ? "Set a target StorageClass for each claim. Assess changes before confirming the mappings."
                  : reviewerView
                    ? "Review the submitted evidence. Admission and staging require separate decisions."
                    : {
                        target:
                          targetPane === "destination"
                            ? "Select an active managed cluster for the saved migration scope."
                            : "Review target evidence and inspect resource checks before preparing the package.",
                        package: [
                          "Select an eligible export for the saved scope.",
                          "Map each collected image to an authorized destination repository.",
                          "Match source claims to StatefulSet templates and ordinals.",
                          "Check the package inputs before creating a validation draft.",
                        ][packageStep],
                        plan: "Submit a prepared plan for Platform Architect approval before running the admission dry-run.",
                        results:
                          "Inspect admission findings and address any blockers before staging.",
                        history:
                          "Inspect earlier plans and their recorded evidence separately from the current plan.",
                        staging:
                          "Run staging preflight, submit the staging request and wait for Platform Architect approval before deployment.",
                        receipts:
                          "Compare creation receipts with the original staging report.",
                        verification:
                          "Review controller readiness and claim binding from a read-only observation.",
                      }[view]
          }
          icon={<Boxes size={20} />}
          action={
            <Link href="/migrations" className="button button-secondary">
              <ArrowLeft size={15} /> All migrations
            </Link>
          }
        />
      )}
      <MigrationNavigation
        active={active}
        name={migration.name}
        customer={String(
          migration.customerName ??
            source.data?.customerName ??
            migration.customerId,
        )}
        labels={reviewerView ? reviewSteps : undefined}
        completed={
          reviewerView ? [] : [1, 2, ...(scopeAlreadySaved ? [3] : [])]
        }
        available={
          locked
            ? []
            : reviewerView
              ? [1, ...(hasTarget ? [2, 3, 4] : [])]
              : [
                  3,
                  ...(scopeAlreadySaved ? [4] : []),
                  ...(hasTarget ? [5, 6] : []),
                ]
        }
        select={selectStage}
      />
      {step === 3 && !reviewerView && !inspectionPage && (
        <section className={styles.context} aria-label="Migration context">
          <div>
            <small>ASSESSMENT</small>
            <strong>{migration.name}</strong>
          </div>
          <div>
            <small>CUSTOMER</small>
            <strong>
              {String(
                migration.customerName ??
                  source.data?.customerName ??
                  migration.customerId,
              )}
            </strong>
          </div>
          <div>
            <small>SOURCE CLUSTER</small>
            <strong>
              {source.data?.name ??
                String(
                  migration.sourceConfiguration.sourceClusterId ??
                    "Source cluster",
                )}
            </strong>
            <span>
              {source.data?.distribution ?? "Kubernetes"} ·{" "}
              {inventory.sourceKubernetesVersion}
            </span>
          </div>
          <div>
            <small>MIGRATION SCOPE</small>
            <strong>
              {scope.workloads.length}{" "}
              {scope.workloads.length === 1 ? "workload" : "workloads"} ·{" "}
              {scope.namespaces.length}{" "}
              {scope.namespaces.length === 1 ? "namespace" : "namespaces"}
            </strong>
            <span>{scope.dependencies.length} associated resources</span>
          </div>
        </section>
      )}
      {error && (
        <p className={styles.error} role="alert">
          {error}
        </p>
      )}
      {source.isError && (
        <p className={styles.error} role="alert">
          Unable to load source cluster details.{" "}
          <button onClick={() => void source.refetch()}>
            Retry source details
          </button>
        </p>
      )}
      {notice && (step !== 4 || notice !== SCOPE_SAVED_NOTICE) && (
        <p className={styles.notice} role="status">
          {notice}
        </p>
      )}
      {step !== 4 && !canEdit && !reviewerView && (
        <p className={styles.info}>
          This assessment is read-only for your account or workflow status.
        </p>
      )}
      {step === 3 && reviewerView && (
        <>
          <ViewTabs<"scope" | "target">
            label="Review submitted scope"
            active="scope"
            items={[
              ["scope", "Submitted scope"],
              ["target", "Target & storage", !savedScope],
            ]}
            onChange={(next) => {
              if (next === "target") go("target");
            }}
          />
          <ReviewScope
            draft={savedScope ? saved : undefined}
            source={
              source.data?.name ??
              String(migration.sourceConfiguration.sourceClusterId ?? "Pending")
            }
            target={String(
              migration.targetConfiguration.clusterName ??
                (targetId || "Pending"),
            )}
          />
          <MigrationActions
            back={<Link href="/migrations">All migrations</Link>}
            status="Read-only scope"
          >
            <button
              type="button"
              disabled={!hasTarget}
              onClick={() => go("plan")}
            >
              Open admission plan
            </button>
            <button
              type="button"
              className={flow.primary}
              disabled={!savedScope}
              onClick={() => go("target")}
            >
              Review target &amp; storage <ArrowRight size={16} />
            </button>
          </MigrationActions>
        </>
      )}
      {step === 3 && !reviewerView && (
        <>
          <nav className={styles.scopeTabs} aria-label="Migration scope views">
            <button
              aria-pressed={scopeView === "selection"}
              onClick={() => setScopeView("selection")}
            >
              <Boxes size={15} aria-hidden />
              Workloads &amp; dependencies
            </button>
            <button
              aria-pressed={inspecting}
              disabled={!scope.workloads.length}
              title="Select workloads to inspect their references"
              onClick={() => setScopeView("dependencies")}
            >
              <Workflow size={15} aria-hidden />
              Dependencies
            </button>
            <button
              aria-pressed={scopeView === "artifacts" && filesStage === 1}
              onClick={openSourceChecks}
            >
              <GitBranch size={15} aria-hidden /> Match repository
            </button>
            <button
              aria-pressed={scopeView === "artifacts" && filesStage === 2}
              onClick={() => {
                setScopeView("artifacts");
                setFilesStage(2);
              }}
            >
              <Files size={15} aria-hidden />
              Files &amp; images
            </button>
          </nav>
          {inspecting && (
            <WorkloadDependencies
              scope={scope}
              resources={inventory.resources}
              back={() => setScopeView("selection")}
            />
          )}
          <div hidden={scopeView !== "selection"}>
            <section className={styles.panel}>
              <div className={styles.sectionHeading}>
                <div>
                  <span className={styles.eyebrow}>MIGRATION SCOPE</span>
                  <h2>
                    Select application workloads{" "}
                    <HelpTip label="Selecting application workloads">
                      Choose namespaces to browse, then select individual
                      workloads. No application is selected automatically.
                    </HelpTip>
                  </h2>
                </div>
                <span className={styles.badge}>Selected applications only</span>
              </div>
              <div className={styles.scopeGrid}>
                <aside
                  className={styles.namespaces}
                  aria-label="Source namespaces"
                >
                  <h3>
                    1. Namespaces{" "}
                    <HelpTip label="Namespace selection">
                      Browse applications by namespace. Selecting a namespace
                      does not select its workloads.
                    </HelpTip>
                  </h3>
                  {namespaces.map((ns) => (
                    <label key={ns}>
                      <input
                        type="checkbox"
                        checked={browsingNamespaces.includes(ns)}
                        disabled={busy || !canEdit}
                        onChange={(e) => browseNamespace(ns, e.target.checked)}
                      />
                      <span>
                        <strong>{ns}</strong>
                        <small>
                          {
                            resources.filter(
                              (r) =>
                                r.namespace === ns &&
                                applicationKinds.has(r.kind),
                            ).length
                          }{" "}
                          workloads
                        </small>
                      </span>
                    </label>
                  ))}
                </aside>
                <div className={styles.workloads}>
                  <div className={styles.sectionHeading}>
                    <h3>
                      2. Application workloads{" "}
                      <HelpTip label="Application workloads">
                        Application controllers are available in the current
                        inventory. Standalone Pod selection requires Pod
                        discovery evidence, which this connector has not
                        collected.
                      </HelpTip>
                    </h3>
                    <label className={styles.search}>
                      <Search size={16} />
                      <input
                        aria-label="Find workload"
                        value={search}
                        placeholder="Find a workload"
                        onChange={(e) => setSearch(e.target.value)}
                      />
                    </label>
                  </div>
                  <div
                    className={styles.bulkActions}
                    aria-label="Bulk workload selection"
                  >
                    <button
                      type="button"
                      disabled={
                        busy ||
                        !canEdit ||
                        !workloads.length ||
                        visibleSelectedCount === workloads.length
                      }
                      onClick={() => selectVisibleWorkloads(true)}
                    >
                      Select all
                    </button>
                    <button
                      type="button"
                      disabled={busy || !canEdit || !visibleSelectedCount}
                      onClick={() => selectVisibleWorkloads(false)}
                    >
                      Deselect all
                    </button>
                    <small aria-live="polite">
                      {visibleSelectedCount} of {workloads.length} shown
                      selected · Applies to current namespace and search filters
                    </small>
                  </div>
                  {!browsingNamespaces.length ? (
                    <div className={styles.empty}>
                      <Boxes size={30} />
                      <strong>
                        Choose a namespace to see its applications
                      </strong>
                      <p>
                        Selecting a namespace does not add its workloads to
                        migration scope.
                      </p>
                    </div>
                  ) : (
                    <div className={styles.tableScroll}>
                      <table>
                        <thead>
                          <tr>
                            <th>Select</th>
                            <th>Workload</th>
                            <th>Namespace</th>
                            <th>Kind</th>
                          </tr>
                        </thead>
                        <tbody>
                          {workloads.map((r) => (
                            <tr key={scopeKey(r)}>
                              <td>
                                <input
                                  type="checkbox"
                                  aria-label={`Migrate ${r.namespace}/${r.name}`}
                                  title="Include this application workload and its observed resource dependencies."
                                  checked={selected.has(scopeKey(r))}
                                  disabled={busy || !canEdit}
                                  onChange={(e) => {
                                    const checked = e.target.checked;
                                    setSelected((current) => {
                                      const next = new Set(current);
                                      if (checked) next.add(scopeKey(r));
                                      else next.delete(scopeKey(r));
                                      return next;
                                    });
                                    markDirty();
                                  }}
                                />
                              </td>
                              <td>
                                <strong>{r.name}</strong>
                              </td>
                              <td>{r.namespace}</td>
                              <td>{r.kind}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {!workloads.length && (
                        <p>No matching application workloads.</p>
                      )}
                    </div>
                  )}
                </div>
                <aside
                  className={styles.summary}
                  aria-label="Selected application scope"
                >
                  <h3>Selected for migration</h3>
                  <strong className={styles.metric}>
                    {scope.workloads.length}
                  </strong>
                  <span>application workloads</span>
                  <dl>
                    <div>
                      <dt>Namespaces</dt>
                      <dd>{scope.namespaces.length}</dd>
                    </div>
                    <div>
                      <dt>
                        <Layers size={16} aria-hidden /> Associated resources
                      </dt>
                      <dd>{scope.dependencies.length}</dd>
                    </div>
                    <div>
                      <dt>Persistent volume claims</dt>
                      <dd>{pvcs.length}</dd>
                    </div>
                  </dl>
                  <details>
                    <summary>
                      View selected workloads ({scope.workloads.length})
                    </summary>{" "}
                    {scope.workloads.map((r) => (
                      <p key={scopeKey(r)}>
                        <CheckCircle2 size={14} />
                        <span>
                          {r.name}
                          <small>{r.namespace}</small>
                        </span>
                      </p>
                    ))}
                  </details>
                </aside>
              </div>
            </section>
            <section
              className={styles.panel}
              aria-label="Observed dependencies"
              hidden={!scope.workloads.length}
            >
              <div className={styles.sectionHeading}>
                <div>
                  <h2>
                    <Network size={20} />
                    3. Review associated resources
                    <HelpTip label="Associated resources">
                      Included from observed workload references, ingress
                      backends and StatefulSet claim ownership. Unrelated
                      workloads are excluded. Observed references are not proof
                      of complete dependencies; network policies, operators,
                      external services and controller-specific relationships
                      require review.
                    </HelpTip>
                  </h2>
                </div>
                <button
                  className={styles.secondary}
                  onClick={() => setScopeView("dependencies")}
                >
                  <Workflow size={15} aria-hidden />
                  Dependency map
                </button>
                <span className={styles.badge}>
                  {scope.dependencies.length} resources
                </span>
              </div>
              <AssociatedResourcesTable resources={scope.dependencies} />
              {scope.missing.length > 0 && (
                <p role="status" className={styles.warning}>
                  Referenced resources missing from inventory:{" "}
                  {scope.missing.map((r) => `${r.kind}/${r.name}`).join(", ")}.
                  Review before migration approval.
                </p>
              )}

              {pvcs.length > 0 && (
                <p>
                  Persistent data migration is handled outside Navigan. Review
                  PVC mappings for target storage compatibility.
                </p>
              )}
            </section>
          </div>
          {scopeView === "artifacts" &&
            (!savedScope || dirty ? (
              <section
                className={styles.panel}
                aria-label="Save scope before collection"
              >
                <h2>Save your scope before collecting artifacts</h2>
                <p>
                  Files and images use the namespaces from your saved workload
                  selection. Save the current selection to continue.
                </p>
              </section>
            ) : (
              <div className={styles.artifacts}>
                <div hidden={filesStage !== 1} className={styles.artifacts}>
                  <DeploymentEvidencePanel
                    migration={migration}
                    selectedKeys={selected}
                    inventoryDigest={inventory.inventoryDigest}
                    scopeWorkloads={scope.workloads}
                    allowEdit={canEdit}
                    editMatches={editMatches}
                  />
                </div>
                <div hidden={filesStage === 1}>
                  <ArtifactWorkspacePanel
                    key={JSON.stringify([
                      exportScope,
                      scope.namespaces.slice().sort(),
                    ])}
                    onReuseWorkspace={
                      preparationEnabled && hasTarget
                        ? (workspaceId) => {
                            setSessionExport({
                              scope: exportScope,
                              workspaceId,
                              exportId: "",
                            });
                            go("target");
                            setTargetPane("target");
                          }
                        : undefined
                    }
                    migrationId={migration.migrationId}
                    version={migration.version}
                    inventoryDigest={inventory.inventoryDigest}
                    namespaces={scope.namespaces}
                    canEdit={canEdit}
                    guided
                    active={filesStage === 2}
                    fixedScope
                    stage="collect"
                    onExportCreated={(workspaceId, exportId) => {
                      if (identity) {
                        setSessionExport({
                          scope: exportScope,
                          workspaceId,
                          exportId,
                        });
                      }
                    }}
                    sourceAccessHref={`/migrations/${migration.migrationId}/source-access`}
                    navigation={{
                      back: (
                        <button onClick={() => setFilesStage(1)}>
                          <ArrowLeft size={16} /> Back to matches
                        </button>
                      ),
                      next: (
                        <button disabled={busy} onClick={() => go("target")}>
                          Continue to destination <ArrowRight size={16} />
                        </button>
                      ),
                    }}
                  />
                </div>
              </div>
            ))}
          {!inspecting &&
            (scopeView === "selection" || !savedScope || dirty) && (
              <MigrationActions
                back={
                  <Link href={`/migrations/${migration.migrationId}/discovery`}>
                    <ArrowLeft size={16} /> Source assessment
                  </Link>
                }
              >
                <span>
                  {scope.workloads.length} workloads selected ·{" "}
                  {dirty
                    ? "Unsaved changes"
                    : savedScope
                      ? "Scope saved"
                      : "Save scope to continue"}
                </span>
                <button
                  className={styles.secondary}
                  disabled={
                    busy ||
                    !canEdit ||
                    !scope.workloads.length ||
                    scopeAlreadySaved
                  }
                  onClick={() => void saveScope()}
                >
                  <Save size={16} />
                  Save scope draft
                </button>

                <button
                  className={flow.primary}
                  disabled={
                    busy ||
                    (!scopeAlreadySaved &&
                      (!canEdit || !scope.workloads.length))
                  }
                  onClick={() => void saveScope(true)}
                >
                  {busy
                    ? "Saving…"
                    : scopeAlreadySaved
                      ? "Match repository files"
                      : "Save & match repository"}
                  <ArrowRight size={16} />
                </button>
              </MigrationActions>
            )}
          {scopeView === "artifacts" &&
            savedScope &&
            !dirty &&
            filesStage === 1 && (
              <MigrationActions
                back={
                  <button onClick={() => setScopeView("selection")}>
                    <ArrowLeft size={16} /> Back to scope
                  </button>
                }
                status="Recheck matches if the revision changes."
              >
                {canEdit && (
                  <button
                    type="button"
                    aria-pressed={editMatches}
                    onClick={() => setEditMatches(!editMatches)}
                  >
                    <Pencil size={15} aria-hidden />
                    {editMatches ? "Done editing" : "Edit matches"}
                  </button>
                )}
                <button
                  className={flow.primary}
                  onClick={() => setFilesStage(2)}
                >
                  Continue to files &amp; images <ArrowRight size={16} />
                </button>
              </MigrationActions>
            )}
        </>
      )}
      {step === 4 && (
        <section
          className={targetView.stage}
          data-view={view}
          data-pane={targetPane}
          aria-label={
            reviewerView
              ? "Platform Architect review"
              : canEdit
                ? "Cloud Engineer target workspace"
                : "Target compatibility evidence"
          }
          data-reviewer={reviewerView}
        >
          {reviewerView && view === "target" ? (
            <ViewTabs<"scope" | "target">
              label="Review submitted scope"
              active="target"
              items={[
                ["scope", "Submitted scope"],
                ["target", "Target & storage"],
              ]}
              onChange={(next) => {
                if (next === "scope") setStep(3);
              }}
            />
          ) : view === "target" && canEdit ? (
            preparationTabs()
          ) : view === "package" ? null : (
            <MigrationViews
              view={view}
              change={go}
              review={reviewerView}
              locked={locked}
              ready={Boolean(currentCompatibility)}
              hasTarget={hasTarget}
              canEdit={canEdit}
            />
          )}
          <header
            className={targetView.hero}
            hidden={view !== "target" || !showChecks}
          >
            <div>
              <p className={targetView.role}>
                {reviewerView
                  ? "Platform Architect"
                  : canEdit
                    ? "Cloud Engineer"
                    : "Target review"}
              </p>
              <h2>{migration.name}</h2>
            </div>
            <dl className={targetView.metrics} aria-label="Target scope">
              <div>
                <dt>
                  <Boxes size={16} aria-hidden /> Workloads
                </dt>
                <dd>{scope.workloads.length}</dd>
              </div>
              <div>
                <dt>
                  <Layers size={16} aria-hidden /> Associated resources
                </dt>
                <dd>{scope.dependencies.length}</dd>
              </div>
              <div>
                <dt>
                  <Database size={16} aria-hidden /> Storage claims
                </dt>
                <dd>{pvcs.length}</dd>
              </div>
              <div>
                <dt>
                  <Network size={16} aria-hidden />
                  Total resources
                </dt>
                <dd>{scope.workloads.length + scope.dependencies.length}</dd>
              </div>
            </dl>
          </header>
          <div
            className={targetView.board}
            data-destination={view === "target"}
          >
            <aside
              className={targetView.sidebar}
              hidden={view !== "target"}
              aria-label="Migration and destination"
            >
              {showStorage && claimEvidence && (
                <section className={targetView.card}>
                  <h3>
                    <Database size={18} aria-hidden /> Claim evidence
                  </h3>
                  <RecordFields
                    items={[
                      ["Source claim", claimEvidence.name],
                      ["Namespace", claimEvidence.namespace],
                      ["Target StorageClass", claimEvidence.targetStorageClass],
                      ["Storage driver", claimEvidence.targetProvisioner],
                      [
                        "Driver observed",
                        claimEvidence.csiDriverObserved === undefined
                          ? "Unavailable"
                          : claimEvidence.csiDriverObserved
                            ? "Yes"
                            : "No",
                      ],
                      ["Binding mode", claimEvidence.targetVolumeBindingMode],
                      ["Volume mode", claimEvidence.volumeMode],
                      ["Evidence", <State value={claimEvidence.status} />],
                    ]}
                  />
                  <p>{claimEvidence.reason}</p>
                </section>
              )}
              {showStorage && !claimEvidence && (
                <section className={targetView.card}>
                  <h3>
                    <Database size={18} aria-hidden />
                    Claim evidence
                  </h3>
                  <p>
                    Select a claim to inspect its target class, driver and
                    binding mode.
                  </p>
                </section>
              )}
              {canEdit && showChecks && hasClaims && (
                <section className={targetView.card}>
                  <h3>
                    <Database size={18} aria-hidden />
                    Storage review
                  </h3>
                  <strong>
                    {reviewedClaims} of {mappableClaims.length} confirmed
                  </strong>
                  <p>
                    Review each target storage class against current evidence.
                    Reassess after each confirmation.
                  </p>
                </section>
              )}
              {showDestination && (
                <section className={targetView.card}>
                  <h3>
                    <Network size={18} aria-hidden /> Migration scope
                  </h3>
                  <dl className={targetView.metadata}>
                    <div>
                      <dt>Customer</dt>
                      <dd>
                        {String(
                          migration.customerName ??
                            source.data?.customerName ??
                            migration.customerId,
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt>Source cluster</dt>
                      <dd>
                        {source.data?.name ??
                          String(
                            migration.sourceConfiguration.sourceClusterId ??
                              "Unavailable",
                          )}
                      </dd>
                    </div>
                    <div>
                      <dt>Namespaces</dt>
                      <dd>{scope.namespaces.join(", ") || "None selected"}</dd>
                    </div>
                  </dl>
                </section>
              )}
              {!showStorage && destination && (
                <section className={targetView.card}>
                  <h3>
                    <Server size={18} aria-hidden /> Destination
                  </h3>
                  <RecordFields
                    items={[
                      ["Cluster", destination.clusterName],
                      [
                        "Environment",
                        destination.environmentName ??
                          destination.environmentId,
                      ],
                      ["Platform", destination.platform],
                      [
                        "Region",
                        typeof region === "string" && region.trim()
                          ? region
                          : detail.isPending
                            ? "Loading…"
                            : "Not reported",
                      ],
                      ...(showChecks
                        ? [
                            ["Kubernetes version", versionLabel] as [
                              string,
                              string,
                            ],
                          ]
                        : []),
                      ["Status", destination.status],
                    ]}
                  />
                </section>
              )}
              {showChecks &&
                ((canEdit && hasTarget) ||
                  (!canEdit && !reviewerView && currentCompatibility)) && (
                  <section className={targetView.card}>
                    <h3>
                      <ClipboardCheck size={18} aria-hidden /> Review &amp;
                      approval
                    </h3>{" "}
                    {!reviewerView && currentCompatibility && (
                      <button disabled={locked} onClick={() => setStep(5)}>
                        Review scope &amp; readiness
                      </button>
                    )}
                    {canEdit && hasTarget && (
                      <button disabled={locked} onClick={() => go("plan")}>
                        Review admission plan
                      </button>
                    )}
                  </section>
                )}
              {canEdit && showDestination ? (
                <Guidance title="Assessment only">
                  Assessing this target collects evidence for the selected
                  scope. It creates no workloads.
                </Guidance>
              ) : canEdit && showChecks ? null : (
                <Guidance
                  title={
                    canEdit ? "Storage mapping sequence" : "Review boundary"
                  }
                >
                  {canEdit
                    ? "Assess the proposed classes. Confirm each claim against current evidence, then reassess. Mapping storage does not copy volume data."
                    : "Check the submitted scope and storage evidence. Admission and staging require independent decisions."}
                </Guidance>
              )}
            </aside>
            <div className={targetView.main}>
              {view === "target" && (
                <>
                  {canEdit && showDestination && (
                    <section className={targetView.card}>
                      <div className={targetView.route}>
                        <div>
                          Source cluster
                          <strong>
                            {source.data?.name ??
                              String(
                                migration.sourceConfiguration.sourceClusterId ??
                                  "Unavailable",
                              )}
                          </strong>
                        </div>
                        <ArrowRight size={22} aria-hidden />
                        <div>
                          Target cluster
                          <strong>
                            {destination?.clusterName ?? "Select a cluster"}
                          </strong>
                        </div>
                      </div>
                      <p>
                        {scope.workloads.length} workloads ·{" "}
                        {scope.dependencies.length} associated resources ·{" "}
                        {pvcs.length} storage claims
                      </p>
                    </section>
                  )}
                  {showDestination && (
                    <section className={targetView.card}>
                      <h3>
                        <Server size={18} aria-hidden />
                        {canEdit
                          ? "Choose a Navigan-managed destination"
                          : "Registered destination"}
                      </h3>
                      {canEdit ? (
                        <>
                          <label className={styles.field}>
                            Target cluster *
                            <select
                              value={targetId}
                              disabled={
                                busy ||
                                !canEdit ||
                                targets.isPending ||
                                targets.isError
                              }
                              onChange={(e) => {
                                setFocusClaim("");
                                setTargetId(e.target.value);
                                setCompatibility(null);
                                setNotice("");
                              }}
                            >
                              <option value="">
                                Select an active cluster for this customer
                              </option>
                              {targets.data?.map((c) => (
                                <option key={c.clusterId} value={c.clusterId}>
                                  {c.clusterName} ·{" "}
                                  {c.environmentName ?? c.environmentId}
                                </option>
                              ))}
                            </select>
                          </label>
                          {destination && (
                            <details open>
                              <summary>View target details</summary>
                              <RecordFields
                                items={[
                                  ["Cluster ID", destination.clusterId],
                                  ["Environment ID", destination.environmentId],
                                  [
                                    "Approved environment version",
                                    destination.environmentApprovedVersion,
                                  ],
                                  ["Kubernetes version", versionLabel],
                                ]}
                              />
                              {detail.isError && (
                                <button
                                  type="button"
                                  disabled={detail.isFetching}
                                  onClick={() => void detail.refetch()}
                                >
                                  Retry cluster details
                                </button>
                              )}
                            </details>
                          )}
                          {targets.isPending && (
                            <p role="status">
                              Loading active customer clusters…
                            </p>
                          )}
                          {targets.isError && (
                            <p role="alert">
                              Unable to load target clusters.{" "}
                              <button onClick={() => void targets.refetch()}>
                                Retry targets
                              </button>
                            </p>
                          )}
                          {targets.data?.length === 0 && (
                            <p>
                              No active EKS targets are registered for this
                              customer.{" "}
                              <button
                                type="button"
                                disabled={targets.isFetching}
                                onClick={() => void targets.refetch()}
                              >
                                Retry targets
                              </button>
                            </p>
                          )}

                          <p className={targetView.hint}>
                            Assess before creating a draft. Reassessment after
                            submission can require a new approval.
                          </p>
                        </>
                      ) : (
                        <dl className={targetView.metadata}>
                          <div>
                            <dt>Target cluster</dt>
                            <dd>
                              {String(
                                migration.targetConfiguration.clusterName ??
                                  (targetId || "Awaiting selection"),
                              )}
                            </dd>
                          </div>
                          {targetId && (
                            <div>
                              <dt>Platform</dt>
                              <dd>
                                {String(migration.targetPlatform ?? "EKS")}
                              </dd>
                            </div>
                          )}
                        </dl>
                      )}
                    </section>
                  )}

                  {showStorage && targetId && mappableClaims.length > 0 && (
                    <section
                      className={targetView.card}
                      aria-label="Storage mapping review"
                    >
                      <div className={ui.between}>
                        <h3>
                          <HardDrive size={18} aria-hidden /> Storage class
                          mappings
                        </h3>
                        <State
                          value={
                            reviewedClaims === mappableClaims.length
                              ? "REVIEWED"
                              : "PENDING"
                          }
                        >
                          {reviewedClaims} of {mappableClaims.length} confirmed
                        </State>
                      </div>
                      <fieldset
                        aria-label="Target storage mappings"
                        id="target-storage-mappings"
                        className={ui.storage}
                        disabled={locked || !canEdit || !savedScope || dirty}
                      >
                        <div className={ui.storageHeader} aria-hidden>
                          <span>Source claim</span>
                          <span>Class &amp; capacity</span>
                          <span />
                          <span>Target StorageClass</span>
                          <span>Review</span>
                        </div>
                        {mappableClaims.map((claim) => {
                          const sourceStorageClass =
                            typeof claim.storageClassName === "string"
                              ? claim.storageClassName
                              : "Unknown";
                          const matchesClaim = (
                            item: MigrationStorageMapping,
                          ) =>
                            item.namespace === claim.namespace &&
                            item.sourceClaim === claim.name;
                          const mapping =
                            mappingEdits?.find(matchesClaim) ??
                            savedMappings.find(matchesClaim);
                          const evidence =
                            currentCompatibility?.storageEvidence?.claims.find(
                              (item) =>
                                item.namespace === claim.namespace &&
                                item.name === claim.name,
                            );
                          const canConfirm =
                            evidence?.status === "PARTIAL" &&
                            !!mapping?.targetStorageClass &&
                            evidence.targetStorageClass ===
                              mapping.targetStorageClass;
                          return (
                            <div
                              key={scopeKey(claim)}
                              className={ui.storageRow}
                              data-selected={
                                focusClaim ===
                                JSON.stringify([claim.namespace, claim.name])
                              }
                              onFocus={() =>
                                setFocusClaim(
                                  JSON.stringify([claim.namespace, claim.name]),
                                )
                              }
                            >
                              <div>
                                <button
                                  type="button"
                                  className={ui.link}
                                  onClick={() =>
                                    setFocusClaim(
                                      JSON.stringify([
                                        claim.namespace,
                                        claim.name,
                                      ]),
                                    )
                                  }
                                >
                                  {claim.name}
                                </button>
                                <small>{claim.namespace}</small>
                              </div>
                              <div>
                                <strong>
                                  {sourceStorageClass} ·{" "}
                                  {typeof claim.requestedStorage === "string"
                                    ? claim.requestedStorage
                                    : "—"}
                                </strong>
                                <small>
                                  {Array.isArray(claim.accessModes)
                                    ? claim.accessModes.join(", ")
                                    : "Access unknown"}
                                </small>
                              </div>
                              <ArrowRight size={17} aria-hidden />
                              <label>
                                <span className={ui.mobileLabel}>
                                  Target StorageClass
                                </span>
                                <input
                                  ref={
                                    claim === pendingClaims[0]
                                      ? nextClaimField
                                      : undefined
                                  }
                                  aria-label={`Target StorageClass for ${claim.namespace}/${claim.name}`}
                                  list="migration-target-storage-classes"
                                  maxLength={253}
                                  placeholder="Target StorageClass"
                                  value={mapping?.targetStorageClass ?? ""}
                                  onChange={(event) => {
                                    const updated: MigrationStorageMapping = {
                                      namespace: claim.namespace,
                                      sourceClaim: claim.name,
                                      targetCapacity:
                                        typeof claim.requestedStorage ===
                                        "string"
                                          ? claim.requestedStorage
                                          : "",
                                      targetAccessMode:
                                        Array.isArray(claim.accessModes) &&
                                        typeof claim.accessModes[0] === "string"
                                          ? claim.accessModes[0]
                                          : "",
                                      ...mapping,
                                      targetStorageClass:
                                        event.target.value.trim(),
                                      status: "PROPOSED",
                                    };
                                    setMappingEditsByTarget((current) => ({
                                      ...current,
                                      [targetId]: [
                                        ...(current[targetId] ?? []).filter(
                                          (item) => !matchesClaim(item),
                                        ),
                                        updated,
                                      ],
                                    }));
                                    setNotice("");
                                  }}
                                />
                              </label>
                              {mapping?.status === "REVIEWED" ? (
                                <State value="REVIEWED">
                                  Storage mapping reviewed
                                </State>
                              ) : mapping?.status === "PROPOSED" ? (
                                <button
                                  type="button"
                                  aria-label={`Confirm storage mapping for ${claim.namespace}/${claim.name}`}
                                  disabled={!canConfirm}
                                  onClick={() =>
                                    void reviewStorageMapping(mapping)
                                  }
                                >
                                  Confirm mapping
                                </button>
                              ) : (
                                <State value="PENDING">Choose class</State>
                              )}
                              <div className={ui.rowNote}>
                                {!evidence &&
                                  (mapping?.targetStorageClass
                                    ? "Reassess to refresh storage evidence."
                                    : "Enter or select a target class.")}
                                {mapping?.status === "PROPOSED" &&
                                  !canConfirm &&
                                  evidence &&
                                  "Confirmation needs matching class and driver evidence."}
                                <details>
                                  <summary>Claim details</summary>
                                  <RecordFields
                                    items={[
                                      [
                                        "Source claim",
                                        claim.namespace + "/" + claim.name,
                                      ],
                                      [
                                        "Requested storage",
                                        String(
                                          claim.requestedStorage ??
                                            "Unavailable",
                                        ),
                                      ],
                                      [
                                        "Target class observed",
                                        evidence?.targetStorageClass,
                                      ],
                                      [
                                        "Status",
                                        evidence?.status?.replaceAll("_", " "),
                                      ],
                                      ["Reason", evidence?.reason],
                                    ]}
                                  />
                                </details>
                              </div>
                            </div>
                          );
                        })}
                        <datalist id="migration-target-storage-classes">
                          {observedStorageClasses.map((name) => (
                            <option key={name} value={name} />
                          ))}
                        </datalist>
                      </fieldset>
                      <p className={targetView.hint}>
                        Select a source claim to inspect its driver and binding
                        mode. Editing a class requires a new assessment.
                      </p>
                    </section>
                  )}

                  {!canEdit && savedMappings.length > 0 && (
                    <section
                      className={targetView.card}
                      aria-label="Reviewed storage mappings"
                    >
                      <h3>Saved storage mappings</h3>
                      <ul className={targetView.storageSummary}>
                        {savedMappings.map((mapping) => (
                          <li
                            key={JSON.stringify([
                              mapping.namespace,
                              mapping.sourceClaim,
                            ])}
                          >
                            <strong>
                              {mapping.namespace}/{mapping.sourceClaim}
                            </strong>
                            <span>
                              {mapping.targetStorageClass} ·{" "}
                              {statusLabel(mapping.status)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                  {(showChecks || showStorage) &&
                    storedCompatibility.isError &&
                    !compatibility && (
                      <p role="alert" className={styles.error}>
                        Unable to load saved target checks.{" "}
                        <button
                          onClick={() => void storedCompatibility.refetch()}
                        >
                          Retry target checks
                        </button>
                      </p>
                    )}
                  {showChecks && currentCompatibility && (
                    <TargetCompatibilityEvidence
                      evidence={currentCompatibility}
                    />
                  )}
                  {showChecks &&
                    !currentCompatibility &&
                    !storedCompatibility.isError && (
                      <section className={targetView.card}>
                        <h3>Target compatibility</h3>
                        <p>
                          {reviewerView
                            ? "Waiting for current target evidence from the Cloud Engineer."
                            : "Select an active managed cluster and assess the saved workload scope. Review storage mappings and reassess after each change."}
                        </p>
                      </section>
                    )}
                </>
              )}
              <div hidden={view === "target"}>
                {savedScope &&
                  !dirty &&
                  targetId &&
                  targetId === migration.targetConfiguration?.clusterId &&
                  identity && (
                    <RuntimeValidationPanel
                      view={view}
                      onView={go}
                      onScope={() => selectStage(3)}
                      onFiles={() => {
                        setScopeView("artifacts");
                        setFilesStage(2);
                        setStep(3);
                      }}
                      onPackageStep={setPackageStep}
                      onReassessTarget={reassessSavedTarget}
                      preparationTabs={preparationTabs}
                      onStorage={
                        hasClaims ? () => openTargetPane("storage") : undefined
                      }
                      onBusy={setRuntimeBusy}
                      key={JSON.stringify([
                        exportScope,
                        targetId,
                        saved?.resources,
                      ])}
                      actorKey={`${identity.subject}:${identity.authorizationRevision ?? 0}`}
                      migrationId={migration.migrationId}
                      version={migration.version}
                      targetId={targetId}
                      canEdit={canEdit}
                      canApprove={canApprove}
                      embedded
                      targetName={String(
                        migration.targetConfiguration.clusterName ?? targetId,
                      )}
                      namespaces={scope.namespaces}
                      workloadCount={scope.workloads.length}
                      claimCount={pvcs.length}
                      assessmentReady={Boolean(currentCompatibility)}
                      storageReviewPending={
                        mappableClaims.filter(
                          (claim) =>
                            !savedMappings.some(
                              (mapping) =>
                                mapping.namespace === claim.namespace &&
                                mapping.sourceClaim === claim.name &&
                                mapping.status === "REVIEWED",
                            ),
                        ).length
                      }
                      sessionExport={
                        sessionExport?.scope === exportScope
                          ? sessionExport
                          : undefined
                      }
                    />
                  )}

                {(!savedScope ||
                  dirty ||
                  !targetId ||
                  targetId !== migration.targetConfiguration?.clusterId ||
                  !identity) && (
                  <section
                    className={targetView.card}
                    aria-label="Admission validation"
                  >
                    <h3>
                      {reviewerView
                        ? "Admission plan review"
                        : "Admission validation"}
                    </h3>
                    <p>
                      {reviewerView
                        ? "Waiting for the Cloud Engineer to submit a plan for this target."
                        : "Assess the saved destination to prepare an admission plan."}
                    </p>
                  </section>
                )}
              </div>
            </div>
          </div>
          {view === "target" && (
            <MigrationActions
              status={
                canEdit
                  ? showDestination && currentCompatibility
                    ? "Review the saved assessment or reassess if the target changed."
                    : showStorage &&
                        currentCompatibility &&
                        reviewedClaims < mappableClaims.length
                      ? "Confirm each mapping in the table. Reassess after each confirmation."
                      : targetHint
                  : "Review the registered destination and evidence."
              }
              back={
                <button
                  disabled={locked}
                  onClick={() =>
                    showStorage
                      ? openTargetPane("target")
                      : canEdit && showChecks
                        ? openTargetPane("destination")
                        : setStep(3)
                  }
                >
                  <ArrowLeft size={16} />{" "}
                  {canEdit && targetPane === "storage"
                    ? "Back to checks"
                    : canEdit && showChecks
                      ? "Back to destination"
                      : "Back to migration scope"}
                </button>
              }
            >
              {canEdit && (
                <button
                  className={currentCompatibility ? undefined : flow.primary}
                  disabled={
                    locked ||
                    !targetId ||
                    !savedScope ||
                    dirty ||
                    !targets.data?.some(
                      (cluster) => cluster.clusterId === targetId,
                    )
                  }
                  onClick={() => void assessTarget()}
                >
                  <ShieldCheck size={16} aria-hidden />
                  {busy
                    ? "Assessing selected scope…"
                    : showStorage
                      ? "Reassess target"
                      : "Assess target compatibility"}
                </button>
              )}
              {canEdit &&
                showDestination &&
                currentCompatibility &&
                destination && (
                  <button
                    type="button"
                    className={flow.primary}
                    disabled={locked}
                    onClick={() => openTargetPane("target")}
                  >
                    Review saved compatibility{" "}
                    <ArrowRight size={16} aria-hidden />
                  </button>
                )}
              {!canEdit && hasTarget && (
                <button
                  disabled={locked}
                  className={flow.primary}
                  onClick={() => go("plan")}
                >
                  Review admission plan
                </button>
              )}
              {canEdit && showChecks && hasClaims && hasTarget && (
                <button
                  type="button"
                  disabled={locked}
                  className={
                    currentCompatibility &&
                    reviewedClaims < mappableClaims.length
                      ? flow.primary
                      : undefined
                  }
                  onClick={() => openTargetPane("storage")}
                >
                  Review storage mappings
                </button>
              )}
              {showStorage &&
                currentCompatibility &&
                pendingClaims.length > 0 && (
                  <button
                    type="button"
                    className={flow.primary}
                    disabled={locked}
                    onClick={() => {
                      nextClaimField.current?.focus();
                      nextClaimField.current?.scrollIntoView?.({
                        block: "center",
                      });
                    }}
                  >
                    Review next claim <ArrowRight size={16} aria-hidden />
                  </button>
                )}
              {canEdit &&
                !showDestination &&
                currentCompatibility &&
                reviewedClaims === mappableClaims.length && (
                  <button
                    className={flow.primary}
                    disabled={locked}
                    onClick={() => go("package")}
                  >
                    Continue to source export <ArrowRight size={16} />
                  </button>
                )}
            </MigrationActions>
          )}
        </section>
      )}
      {step === 5 && (
        <section className={ui.stack}>
          <div className={ui.layout}>
            <section className={ui.card}>
              <h3>
                <ClipboardCheck size={19} aria-hidden /> Review the application
                migration scope
              </h3>
              <RecordFields
                items={[
                  ["Source assessment", "Completed"],
                  [
                    "Migration scope",
                    savedScope && !dirty ? "Saved" : "Requires saving",
                  ],
                  ["Workloads", scope.workloads.length],
                  ["Namespaces", scope.namespaces.join(", ")],
                  ["Associated resources", scope.dependencies.length],
                  [
                    "Storage mappings",
                    reviewedClaims +
                      " of " +
                      mappableClaims.length +
                      " confirmed",
                  ],
                  [
                    "Target compatibility",
                    currentCompatibility
                      ? statusLabel(currentCompatibility.decision.path)
                      : "Not evaluated",
                  ],
                ]}
              />
              <p>
                Source files &amp; images: review the S3 collection and export
                in Migration scope. An export does not verify target readiness.
              </p>
              {hasPermission(identity, "migration.submit") && (
                <Link
                  href={`/migrations/${migration.migrationId}?view=feasibility`}
                >
                  Review feasibility assessment
                </Link>
              )}
            </section>
            <aside className={ui.stack}>
              <Guidance title="Independent decisions">
                General migration approval is unavailable here. Admission and
                workload staging each require a separate review.
              </Guidance>
              <Guidance title="Data boundary">
                Persistent data migration is handled outside Navigan.
              </Guidance>
            </aside>
          </div>
          <MigrationActions
            back={
              <button onClick={() => go("target")}>
                <ArrowLeft size={16} /> Back to target &amp; compatibility
              </button>
            }
            status="No resources are created during scope review."
          >
            <button
              onClick={() => {
                setScopeView("artifacts");
                setFilesStage(2);
                setStep(3);
              }}
            >
              Review files &amp; images
            </button>
            <button disabled>
              <LockKeyhole size={16} /> Submit for migration approval
            </button>
            {hasTarget && (
              <button className={flow.primary} onClick={() => go("plan")}>
                Review admission plan
              </button>
            )}
          </MigrationActions>
        </section>
      )}
    </div>
  );
}
