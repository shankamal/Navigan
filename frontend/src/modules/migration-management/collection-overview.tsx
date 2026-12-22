import { useState, type ReactNode } from "react";
import Link from "next/link";
import {
  ArrowLeft,
  CheckCircle2,
  CircleDashed,
  Container,
  Database,
  FileCode2,
  History,
  Info,
  ListChecks,
  ShieldCheck,
} from "lucide-react";
import { WorkspaceHeading } from "@/shared/components/workspace-heading";
import type { Workspace } from "./artifact-workspace-panel";
import guide from "./source-guide.module.css";
import css from "./collection-overview.module.css";

export function CollectionHeading({
  ready,
  exported,
  lookup,
}: {
  ready: boolean;
  exported: boolean;
  lookup?: "checking" | "available" | "empty" | "unknown";
}) {
  const pending = !ready || lookup === "checking" || lookup === "unknown";
  const Icon = pending ? CircleDashed : CheckCircle2;
  return (
    <WorkspaceHeading>
      <header className={guide.heading}>
        <div>
          <h1>Collect files and images</h1>
          <p>
            Create or reuse the workspace for the saved scope. Resolve remaining
            items here before exporting.
          </p>
        </div>
        <div className={guide.headingActions}>
          <Link href="/migrations" className="button button-secondary">
            <ArrowLeft size={15} /> All migrations
          </Link>
          <strong
            aria-live="polite"
            className={pending ? css.pending : undefined}
          >
            <Icon size={15} aria-hidden />
            {lookup === "checking"
              ? "Checking exports"
              : lookup === "unknown"
                ? "Export status unavailable"
                : lookup === "available"
                  ? "Existing export available"
                  : ready
                    ? exported
                      ? "Export saved"
                      : "Export ready"
                    : "Export pending"}
          </strong>
        </div>
      </header>
    </WorkspaceHeading>
  );
}

type Artifact = Workspace["artifacts"][number];
export type ArtifactGroup = "all" | "files" | "images" | "recovery";
const categories = {
  files: "Repository files",
  images: "Container images",
  recovery: "Source recovery",
  history: "Historical Job runs",
};
function category(a: Artifact): keyof typeof categories {
  if (a.status === "EXCLUDED_FROM_REPLAY") return "history";
  if (a.kind === "REPOSITORY_DEFINITION") return "files";
  if (a.kind === "IMAGE") return "images";
  return "recovery";
}

function SummaryRow({
  name,
  items,
  total = false,
}: {
  name: string;
  items: Artifact[];
  total?: boolean;
}) {
  const saved = items.filter((a) => a.status === "COLLECTED").length;
  const excluded = items.filter(
    (a) => a.status === "EXCLUDED_FROM_REPLAY",
  ).length;
  const remaining = items.length - saved - excluded;
  const Icon = remaining ? CircleDashed : CheckCircle2;
  return (
    <tr>
      <th scope="row">{name}</th>
      <td data-title="Required">{items.length}</td>
      <td data-title="Saved">{saved}</td>
      <td data-title="Excluded">{excluded}</td>
      <td>
        <span className={remaining ? css.pending : css.done}>
          <Icon size={14} aria-hidden />
          {remaining
            ? remaining + " remaining"
            : total
              ? "Resolved"
              : excluded
                ? "Reviewed"
                : "Complete"}
        </span>
      </td>
    </tr>
  );
}

export function CollectionOverview({
  workspace,
  namespaces,
  emptyMessage,
  snapshots,
  choose,
  controls,
  help,
  inspect,
  inProgress,
}: {
  workspace?: Workspace;
  namespaces: string[];
  emptyMessage: string;
  snapshots: Workspace[];
  choose: (id: string) => void;
  controls: ReactNode;
  help: ReactNode;
  inspect: (group: ArtifactGroup, saved?: boolean) => void;
  inProgress: boolean;
}) {
  const [show, setShow] = useState("all");
  const items = workspace?.artifacts ?? [];
  const rows = Object.entries(categories)
    .map(([key, name]) => ({
      key,
      name,
      items: items.filter((a) => category(a) === key),
    }))
    .filter((row) => row.items.length);
  const selected = rows.some((row) => row.key === show) ? show : "all";
  const history = items.filter((a) => category(a) === "history").length;
  const unresolved = items.filter(
    (a) => !["COLLECTED", "EXCLUDED_FROM_REPLAY"].includes(a.status),
  ).length;
  const commits = [
    ...new Set(
      items.map((a) => a.source?.commit).filter((id): id is string => !!id),
    ),
  ];
  return (
    <div className={guide.guide}>
      <div className={guide.content}>
        <section
          className={guide.panel + " " + css.layout}
          aria-label="Artifact workspace controls"
        >
          <div className={css.title}>
            <h2>
              <Database size={17} aria-hidden />
              Artifact workspace {help}
            </h2>
            {controls}
          </div>
          {workspace ? (
            <>
              {" "}
              <div className={css.filters}>
                <label>
                  Workspace snapshot
                  <select
                    value={workspace.workspaceId}
                    onChange={(e) => choose(e.target.value)}
                  >
                    {snapshots.map((w) => (
                      <option key={w.workspaceId} value={w.workspaceId}>
                        {w.namespaces.join(", ")} /{" "}
                        {w.stale ? "Older inventory" : "Current inventory"}
                        {snapshots.length > 1 ? " · " + w.workspaceId : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Show
                  <select
                    value={selected}
                    onChange={(e) => setShow(e.target.value)}
                  >
                    <option value="all">All artifacts</option>
                    {rows.map((row) => (
                      <option key={row.key} value={row.key}>
                        {row.name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              {items.length ? (
                <div className={guide.tableWrap}>
                  <table
                    className={guide.table + " " + css.summary}
                    aria-label="Artifact collection summary"
                  >
                    <thead>
                      <tr>
                        {[
                          "Category",
                          "Required",
                          "Saved",
                          "Excluded",
                          "Status",
                        ].map((h) => (
                          <th key={h} scope="col">
                            {h}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {rows
                        .filter(
                          (row) => selected === "all" || selected === row.key,
                        )
                        .map((row) => (
                          <SummaryRow
                            key={row.key}
                            name={row.name}
                            items={row.items}
                          />
                        ))}
                      <SummaryRow name="All artifacts" items={items} total />
                    </tbody>
                  </table>
                </div>
              ) : (
                <p>
                  No artifacts in this snapshot. Check repository matches and
                  update the workspace index.
                </p>
              )}
              <div className={guide.sectionTitle}>
                <h3>Collection evidence</h3>
                <button
                  type="button"
                  className={css.evidence}
                  onClick={() => inspect("all", true)}
                >
                  <ListChecks size={15} aria-hidden />
                  View saved files &amp; exclusions
                </button>
              </div>
              <p className={css.description}>
                {history > 0 &&
                  (history === 1
                    ? "1 historical Job run is"
                    : history + " historical Job runs are") +
                    " excluded from replay. "}
                {unresolved
                  ? "Open a category to collect available artifacts or resolve missing items."
                  : "Review saved versions and any exclusions before exporting."}
              </p>
              <div className={css.links}>
                <button
                  type="button"
                  className={guide.textAction}
                  onClick={() => inspect("files")}
                >
                  <FileCode2 size={15} aria-hidden />
                  Repository files
                </button>
                <button
                  type="button"
                  className={guide.textAction}
                  onClick={() => inspect("images")}
                >
                  <Container size={15} aria-hidden />
                  Images
                </button>
                <button
                  type="button"
                  className={guide.textAction}
                  onClick={() => inspect("recovery")}
                >
                  <History size={15} aria-hidden />
                  Recovery history
                </button>
              </div>
            </>
          ) : (
            <p role="status">{emptyMessage}</p>
          )}
        </section>
        <aside className={guide.side}>
          <section className={guide.panel}>
            <h2>
              <ShieldCheck size={17} aria-hidden />
              Export readiness
            </h2>
            <dl className={guide.facts}>
              <div>
                <dt>Namespace{namespaces.length === 1 ? "" : "s"}</dt>
                <dd>{namespaces.join(", ")}</dd>
              </div>
              <div>
                <dt>Source commit</dt>
                <dd title={commits.join(", ")}>
                  {commits
                    .map((id) =>
                      id.length > 14 ? id.slice(0, 8) + "…" + id.slice(-4) : id,
                    )
                    .join(", ") || "Not reported"}
                </dd>
              </div>
              <div>
                <dt>Scope</dt>
                <dd className={workspace?.stale ? css.pending : css.done}>
                  {!workspace
                    ? "Saved scope"
                    : workspace.stale
                      ? "Older inventory"
                      : "Current"}
                </dd>
              </div>
              <div>
                <dt>Unresolved items</dt>
                <dd>{workspace ? unresolved : "—"}</dd>
              </div>
              <div>
                <dt>Collection jobs</dt>
                <dd>
                  {!workspace
                    ? "—"
                    : inProgress
                      ? "In progress"
                      : "None active"}
                </dd>
              </div>
            </dl>
          </section>
          <div className={guide.tip}>
            <strong className={guide.withIcon}>
              <Info size={15} aria-hidden />
              What the export contains
            </strong>
            <p>
              The manifest references saved file and image versions and reviewed
              exclusions. It does not deploy workloads or transfer volume data.
            </p>
          </div>
        </aside>
      </div>
    </div>
  );
}
