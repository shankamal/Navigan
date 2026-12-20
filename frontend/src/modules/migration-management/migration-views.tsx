"use client";
import { ViewTabs } from "./migration-navigation";
import css from "./migration-navigation.module.css";
import type { MigrationPlanningDraft } from "./model";

export const viewLabels = {
  target: "Compatibility & storage",
  package: "Deployment package",
  plan: "Admission plan",
  results: "Dry-run results",
  history: "Validation history",
  staging: "Staging",
  receipts: "Creation receipts",
  verification: "Runtime verification",
} as const;
export type MigrationView = keyof typeof viewLabels;
export const viewTitle = (view: MigrationView, review: boolean) =>
  view === "target" && !review ? "Target Compatibility" : viewLabels[view];

export const stageFor = (view: MigrationView, review: boolean) => {
  if (view === "target" || view === "package") return review ? 1 : 4;
  if (view === "plan" || view === "results" || view === "history")
    return review ? 2 : 5;
  return review ? (view === "staging" ? 3 : 4) : 6;
};
export function MigrationViews({
  review,
  view,
  change,
  locked,
  ready,
  canEdit,
  hasTarget,
}: {
  review: boolean;
  view: MigrationView;
  change: (v: MigrationView) => void;
  locked: boolean;
  ready: boolean;
  canEdit: boolean;
  hasTarget: boolean;
}) {
  const group = stageFor(view, review);
  const options = (Object.keys(viewLabels) as MigrationView[]).filter(
    (k) => stageFor(k, review) === group && (k !== "package" || canEdit),
  );
  return (
    <ViewTabs<MigrationView>
      label="Migration detail views"
      active={view}
      locked={locked}
      onChange={change}
      items={options.map(
        (k) =>
          [
            k,
            viewTitle(k, review),
            k === "package" ? !ready : k !== "target" && !hasTarget,
          ] as const,
      )}
    />
  );
}

export function ReviewScope({
  draft,
  source,
  target,
}: {
  draft?: MigrationPlanningDraft;
  source: string;
  target: string;
}) {
  const resources = draft?.resources ?? [];
  const workloads = resources.filter((r) => !r.dependency);
  const dependencies = resources.filter((r) => r.dependency);
  function table(rows: typeof resources) {
    return (
      <div className={css.scroll}>
        <table className={css.table}>
          <thead>
            <tr>
              <th>Resource</th>
              <th>Kind</th>
              <th>Namespace</th>
              <th>Treatment</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>{r.name}</td>
                <td>{r.kind}</td>
                <td>{r.namespace || "Cluster"}</td>
                <td>{r.treatment?.replaceAll("_", " ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <div className={css.layout}>
      <section className={css.section}>
        <h2>Submitted workload scope</h2>
        {!draft ? (
          <p role="status">
            Waiting for a current workload selection from the Cloud Engineer.
          </p>
        ) : (
          <>
            <Facts
              entries={[
                ["Workloads", workloads.length],
                ["Associated resources", dependencies.length],
                ["Selected resources", resources.length],
              ]}
            />
            {table(workloads)}
            <details>
              <summary>Associated resources ({dependencies.length})</summary>
              {table(dependencies)}
            </details>
          </>
        )}
      </section>
      <aside className={css.section}>
        <h3>Submission</h3>
        <dl>
          {[
            ["Source", source],
            ["Target", target],
            ["Namespaces", draft?.selectedNamespaces?.join(", ") || "Pending"],
          ].map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        <p>
          The Cloud Engineer owns the selection. Review the saved scope and
          storage mappings before approving an admission plan.
        </p>
      </aside>
    </div>
  );
}

export function Facts({ entries }: { entries: [string, number | string][] }) {
  return (
    <dl className={css.facts}>
      {entries.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
