"use client";
import { useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Box,
  Database,
  Eye,
  FileCode,
  GitFork,
  KeyRound,
  List,
  ListFilter,
  Network,
  Search,
  Shield,
  Workflow,
} from "lucide-react";
import {
  graphFromSanitizedInventory,
  migrationNodeId,
  type MigrationEdge,
} from "./migration-graph";
import type { SourceInventoryResource } from "./model";
import {
  scopeKey,
  type selectedApplicationScope,
} from "./source-migration-scope";
import { MigrationActions } from "./migration-actions";
import { AssociatedResourcesTable } from "./associated-resources-table";
import guide from "./source-guide.module.css";
import css from "./inspection.module.css";
import flow from "./migration-experience.module.css";

type Props = {
  resources: SourceInventoryResource[];
  scope: ReturnType<typeof selectedApplicationScope>;
  back: () => void;
};
const icons: Record<string, typeof Box> = {
  Service: Network,
  ConfigMap: FileCode,
  ServiceAccount: Shield,
  Secret: KeyRound,
  PersistentVolumeClaim: Database,
};
function nodeId(r: { name: string; kind: string; namespace?: string | null }) {
  return migrationNodeId(r.kind, r.namespace, r.name);
}
const limit = 5;
export function WorkloadDependencies({ scope, resources, back }: Props) {
  const [workload, setWorkload] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("direct");
  const [inspected, setInspected] = useState("");
  const [page, setPage] = useState(0);
  const [list, setList] = useState(false);
  const graph = useMemo(
    () => graphFromSanitizedInventory(resources),
    [resources],
  );
  const current =
    scope.workloads.find((r) => scopeKey(r) === workload) ?? scope.workloads[0];
  if (!current) return null;
  const root = nodeId(current);
  const selected = new Set(scope.workloads.map(nodeId));
  const names = new Map<string, number>();
  for (const r of scope.workloads) {
    const key = r.namespace + "/" + r.name;
    names.set(key, (names.get(key) ?? 0) + 1);
  }
  const users = new Map<string, number>();
  for (const edge of graph.edges)
    if (selected.has(edge.from))
      users.set(edge.to, (users.get(edge.to) ?? 0) + 1);
  const refs = graph.edges.filter((e) => e.from === root);
  const visible = refs.filter(
    (e) =>
      (filter === "direct" ||
        (filter === "shared"
          ? (users.get(e.to) ?? 0) > 1
          : e.resolution === "NOT_IN_INVENTORY")) &&
      [e.kind, e.name]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const pages = Math.max(1, Math.ceil(visible.length / limit));
  const index = Math.min(page, pages - 1);
  const shown = visible.slice(index * limit, index * limit + limit);
  const services = shown.filter((e) => e.kind === "Service");
  const objects = shown.filter((e) => e.kind !== "Service");
  const detail = shown.find((e) => e.to === inspected);
  const rows = Math.max(3, services.length, objects.length);
  const height = rows * 94;
  const claims = scope.dependencies.filter(
    (r) => r.kind === "PersistentVolumeClaim",
  ).length;
  function node(item: { kind: string; name: string }, edge?: MigrationEdge) {
    const Icon = icons[item.kind] ?? Box;
    const missing = edge?.resolution === "NOT_IN_INVENTORY";
    const badge = missing
      ? "Missing"
      : edge?.evidence === "INFERRED"
        ? "Derived claim"
        : edge && (users.get(edge.to) ?? 0) > 1
          ? "Shared"
          : "";
    return (
      <button
        type="button"
        className={css.node}
        data-kind={item.kind}
        aria-label={[item.kind, item.name, badge].filter(Boolean).join(" ")}
        aria-pressed={edge ? detail?.to === edge.to : !detail}
        onClick={() => setInspected(edge?.to ?? "")}
        title={item.kind + " / " + item.name}
      >
        <Icon size={17} aria-hidden />
        <span>
          {item.kind}
          <strong>{item.name}</strong>
          {badge && <em>{badge}</em>}
        </span>
      </button>
    );
  }
  function branch(edges: MigrationEdge[], left: boolean) {
    if (!edges.length) return null;
    return (
      <div className={css.branch} data-left={left}>
        {edges.map((edge, i) => {
          const y = (height * (i + 0.5)) / edges.length;
          return (
            <div key={edge.to} className={css.leaf} style={{ top: y }}>
              <svg
                aria-hidden="true"
                viewBox={"0 0 100 " + height}
                preserveAspectRatio="none"
                style={{ height, top: -y }}
              >
                <path
                  d={`M 0 ${height / 2} C 74 ${height / 2} 26 ${y} 88 ${y}`}
                  fill="none"
                  stroke={
                    edge.resolution === "IN_INVENTORY" ? "#428b79" : "#a45a1b"
                  }
                  strokeWidth="1.6"
                  vectorEffect="non-scaling-stroke"
                  strokeDasharray={
                    edge.evidence === "INFERRED" ? "4 3" : undefined
                  }
                />
                <path
                  d={`M 78 ${y - 5} L 100 ${y} L 78 ${y + 5} Z`}
                  fill={
                    edge.resolution === "IN_INVENTORY" ? "#428b79" : "#a45a1b"
                  }
                />
              </svg>
              {node(edge, edge)}
            </div>
          );
        })}
      </div>
    );
  }
  function reset() {
    setPage(0);
    setInspected("");
  }
  return (
    <>
      <div className={guide.guide}>
        <div className={guide.content}>
          <section
            className={guide.panel}
            aria-label="Workload dependency inspection"
          >
            <div className={guide.sectionTitle}>
              <h2>
                <Workflow size={18} aria-hidden />
                {list ? "Associated resources" : "Dependency map"}
              </h2>
              <button
                className={guide.textAction}
                onClick={() => setList(!list)}
              >
                {list ? (
                  <>
                    <Network size={16} aria-hidden />
                    Map view
                  </>
                ) : (
                  <>
                    <List size={16} aria-hidden />
                    List view
                  </>
                )}
              </button>
            </div>
            {list ? (
              <>
                <AssociatedResourcesTable resources={scope.dependencies} />
                {scope.missing.length > 0 && (
                  <p role="status">
                    Missing from inventory:{" "}
                    {scope.missing.map((r) => r.kind + "/" + r.name).join(", ")}
                  </p>
                )}
              </>
            ) : (
              <>
                <div className={css.tools}>
                  <label>
                    <Search size={16} aria-hidden />
                    <input
                      type="search"
                      placeholder="Find a resource"
                      aria-label="Find a resource"
                      value={query}
                      onChange={(e) => {
                        setQuery(e.target.value);
                        reset();
                      }}
                    />
                  </label>
                  <label>
                    <Box size={16} aria-hidden />
                    <select
                      aria-label="Selected workload"
                      value={scopeKey(current)}
                      onChange={(e) => {
                        setWorkload(e.target.value);
                        setQuery("");
                        reset();
                      }}
                    >
                      {scope.workloads.map((r) => (
                        <option key={scopeKey(r)} value={scopeKey(r)}>
                          {scope.namespaces.length > 1 ? r.namespace + "/" : ""}
                          {r.name}
                          {(names.get(r.namespace + "/" + r.name) ?? 0) > 1
                            ? " · " + r.kind
                            : ""}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    <ListFilter size={16} aria-hidden />
                    <select
                      aria-label="Reference filter"
                      value={filter}
                      onChange={(e) => {
                        setFilter(e.target.value);
                        reset();
                      }}
                    >
                      <option value="direct">Direct references</option>
                      <option value="shared">Shared references</option>
                      <option value="missing">Missing references</option>
                    </select>
                  </label>
                </div>
                <div className={css.mapScroll}>
                  <div
                    className={css.map}
                    style={{ height }}
                    data-services={!!services.length}
                    data-objects={!!objects.length}
                  >
                    {branch(services, true)}
                    <div className={css.root}>{node(current)}</div>
                    {branch(objects, false)}
                  </div>
                </div>
                {pages > 1 && (
                  <div className={guide.sectionTitle}>
                    <button
                      className={guide.textAction}
                      disabled={!index}
                      onClick={() => setPage(index - 1)}
                    >
                      Previous references
                    </button>
                    {index + 1} / {pages}
                    <button
                      className={guide.textAction}
                      disabled={index === pages - 1}
                      onClick={() => setPage(index + 1)}
                    >
                      Next references
                    </button>
                  </div>
                )}
                <small className={css.caption} role="status">
                  {!refs.length
                    ? graph.coverage === "REFERENCES_NOT_COLLECTED"
                      ? "Reference data was not collected. Review the source before saving."
                      : "No references reported for this workload."
                    : !visible.length
                      ? "No matching references."
                      : "Arrows point to referenced resources. Dashed lines indicate derived claim ownership."}
                </small>
              </>
            )}
          </section>
          <aside className={guide.side}>
            <section className={guide.panel}>
              <h2>
                <GitFork size={17} aria-hidden />
                Selected scope
              </h2>
              <dl className={guide.facts}>
                <div>
                  <dt>Namespaces</dt>
                  <dd>{scope.namespaces.join(", ") || "—"}</dd>
                </div>
                <div>
                  <dt>Workloads</dt>
                  <dd>{scope.workloads.length}</dd>
                </div>
                <div>
                  <dt>Associated resources</dt>
                  <dd>{scope.dependencies.length}</dd>
                </div>
                <div>
                  <dt>Total resources</dt>
                  <dd>{scope.resources.length}</dd>
                </div>
                <div>
                  <dt>Storage claims</dt>
                  <dd>{claims} included</dd>
                </div>
              </dl>
            </section>
            {!list && (
              <section className={guide.panel} aria-live="polite">
                <h2>
                  <Box size={16} aria-hidden />
                  Selected {detail?.kind ?? current.kind}
                </h2>
                <strong>{detail?.name ?? current.name}</strong>
                <p>
                  {current.namespace} ·{" "}
                  {detail ? (
                    <>
                      {detail.resolution === "NOT_IN_INVENTORY"
                        ? "Missing from inventory."
                        : detail.evidence === "INFERRED"
                          ? "Derived from claim template and observed claim name."
                          : "Present in inventory."}{" "}
                      Referenced by {users.get(detail.to)} selected{" "}
                      {users.get(detail.to) === 1 ? "workload" : "workloads"}.
                    </>
                  ) : (
                    <>
                      {refs.length} references,{" "}
                      {
                        refs.filter((e) => e.resolution === "NOT_IN_INVENTORY")
                          .length
                      }{" "}
                      missing from inventory. Select a resource to inspect its
                      evidence.
                    </>
                  )}
                </p>
              </section>
            )}
            <div className={guide.tip}>
              <strong className={css.name}>
                <Eye size={15} aria-hidden />
                Reference view
              </strong>
              <p>
                Connections show configuration relationships. Runtime traffic is
                outside this view.
              </p>
            </div>
          </aside>
        </div>
      </div>
      <MigrationActions
        back={
          <button onClick={list ? () => setList(false) : back}>
            <ArrowLeft size={16} />
            Back
          </button>
        }
      >
        <button
          className={flow.primary}
          onClick={list ? back : () => setList(true)}
        >
          {list ? "Return to scope" : "View associated resources"}
          <ArrowRight size={16} />
        </button>
      </MigrationActions>
    </>
  );
}
