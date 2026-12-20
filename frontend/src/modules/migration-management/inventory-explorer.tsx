"use client";
import { useMemo, useState, type ReactNode } from "react";
import {
  Boxes,
  Database,
  Eye,
  Folder,
  FolderOpen,
  Network,
  Search,
  ChartPie,
  ListFilter,
} from "lucide-react";
import { discoveryScope, workloadKinds } from "./source-discovery-summary";
import type { SourceInventory } from "./model";
import guide from "./source-guide.module.css";
import css from "./inspection.module.css";

type CatalogueRow = { name: string; resourceCounts: Record<string, number> };
export function namespaceCategory(name: string) {
  return discoveryScope(name) === "platform"
    ? "Platform"
    : name === "default"
      ? "Unclassified"
      : "Application";
}

function summarize(
  namespaces: CatalogueRow[],
  inventory?: SourceInventory | null,
) {
  const rows = new Map<
    string,
    {
      name: string;
      category: string;
      workloads: number;
      associated: number;
      claims: number;
    }
  >();
  function get(name: string) {
    let row = rows.get(name);
    if (!row) {
      row = {
        name,
        category: namespaceCategory(name),
        workloads: 0,
        associated: 0,
        claims: 0,
      };
      rows.set(name, row);
    }
    return row;
  }
  const totals = { workloads: 0, associated: 0, claims: 0 };
  function count(name: string | null | undefined, kind: string, n: number) {
    const key = workloadKinds.has(kind) ? "workloads" : "associated";
    totals[key] += n;
    if (kind === "PersistentVolumeClaim") totals.claims += n;
    if (name) {
      const row = get(name);
      row[key] += n;
      if (kind === "PersistentVolumeClaim") row.claims += n;
    }
  }
  for (const ns of namespaces) {
    get(ns.name);
    if (!inventory)
      for (const [kind, n] of Object.entries(ns.resourceCounts))
        count(ns.name, kind, n);
  }
  for (const item of inventory?.resources ?? []) {
    if (item.kind === "Namespace" && item.name) get(item.name);
    count(item.namespace, item.kind, 1);
  }
  return { rows: Array.from(rows.values()), ...totals };
}

export function InventoryExplorer({
  namespaces,
  inventory,
  inspect,
  children,
}: {
  namespaces: CatalogueRow[];
  inventory?: SourceInventory | null;
  inspect: (name: string) => void;
  children: ReactNode;
}) {
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const { rows, workloads, associated, claims } = useMemo(
    () => summarize(namespaces, inventory),
    [namespaces, inventory],
  );
  const matched = rows.filter(
    (r) =>
      (!category || category === r.category) &&
      r.name.toLowerCase().includes(search.trim().toLowerCase()),
  );
  const metrics = [
    { Icon: FolderOpen, value: rows.length, label: "Namespaces" },
    { Icon: Boxes, value: workloads, label: "Workloads" },
    { Icon: Network, value: associated, label: "Associated objects" },
    { Icon: Database, value: claims, label: "Storage claims" },
  ];
  return (
    <div className={guide.content}>
      <div className={guide.side}>
        <div className={css.metrics} aria-label="Inventory totals">
          {metrics.map(({ Icon, value, label }) => (
            <div key={label}>
              <Icon size={18} aria-hidden />
              <div>
                <strong>{value}</strong>
                <span>{label}</span>
              </div>
            </div>
          ))}
        </div>
        <section className={guide.panel} aria-label="Discovered namespaces">
          <h2>
            <FolderOpen size={18} aria-hidden />
            Namespaces
          </h2>
          <div className={css.tools}>
            <label>
              <Search size={16} aria-hidden />
              <input
                type="search"
                aria-label="Find namespace"
                placeholder="Find namespace"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </label>
            <label>
              <ListFilter size={16} aria-hidden />
              <select
                aria-label="Namespace category"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
              >
                <option value="">All categories</option>
                {["Application", "Platform", "Unclassified"].map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
          </div>
          <div className={guide.tableWrap}>
            <table
              className={guide.table + " " + css.inventory}
              aria-label="Namespace inventory"
            >
              <thead>
                <tr>
                  <th>Namespace</th>
                  <th>Category</th>
                  <th>Workloads</th>
                  <th>Associated</th>
                  <th>Claims</th>
                  <th aria-label="Actions"></th>
                </tr>
              </thead>
              <tbody>
                {matched.map((row) => (
                  <tr key={row.name}>
                    <th scope="row">
                      <span className={css.name}>
                        <Folder aria-hidden size={15} />
                        {row.name}
                      </span>
                    </th>
                    <td>{row.category}</td>
                    <td>{row.workloads}</td>
                    <td>{row.associated}</td>
                    <td>{row.claims}</td>
                    <td>
                      <button
                        className={guide.textAction}
                        disabled={!inventory}
                        title={
                          inventory
                            ? "Inspect " + row.name
                            : "Run source assessment to collect detailed resources"
                        }
                        onClick={() => inspect(row.name)}
                        aria-controls="application-resource-inventory"
                      >
                        <Eye size={14} aria-hidden />
                        Inspect
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!matched.length && <p role="status">No matching namespaces.</p>}
          <small className={css.caption}>
            {matched.length} of {rows.length} namespaces · Storage claims are
            included in associated objects.
          </small>
        </section>
      </div>
      <aside className={guide.side}>
        <section className={guide.panel}>
          <h2>
            <ChartPie size={18} aria-hidden />
            Inventory snapshot
          </h2>
          <div className={css.snapshot}>
            <div>
              <strong>{workloads + associated}</strong>objects
            </div>
            <div>
              <b>{workloads} workloads</b>
              {associated} associated
            </div>
          </div>
          <p>
            {inventory
              ? "Totals include cluster-scoped objects. Rows show namespaced objects only."
              : "Catalogue counts only. Run source assessment to inspect individual resources."}
          </p>
          {children}
        </section>
        <div className={guide.tip}>
          <strong className={css.name}>
            <Eye size={15} aria-hidden />
            Browse first
          </strong>
          <p>
            Inspecting a namespace leaves migration scope unchanged. Select
            workloads in Migration scope.
          </p>
        </div>
      </aside>
    </div>
  );
}
