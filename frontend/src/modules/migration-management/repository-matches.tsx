"use client";

import { useState, type ReactNode } from "react";
import {
  CheckCircle2,
  Search,
  GitBranch,
  Network,
  GitCommitHorizontal,
  BookOpen,
  FileSearch,
} from "lucide-react";
import type {
  DeploymentEvidence,
  DeploymentWorkloadEvidence as Row,
  DeploymentSourcesConfiguration,
} from "./deployment-evidence-service";
import { scopeKey, type NamedSourceResource } from "./source-migration-scope";
import guide from "./source-guide.module.css";
import css from "./repository-matches.module.css";

type Candidate = Row["candidates"][number];
export function candidateKey(
  candidate: Pick<Candidate, "repository" | "commit" | "filePath">,
) {
  return JSON.stringify([
    candidate.repository,
    candidate.commit,
    candidate.filePath,
  ]);
}

export function RepositoryMatches({
  rows,
  scope,
  evidence,
  configuration,
  check,
  inspect,
  choose,
  selection,
  confirm,
  editable,
  canSave,
}: {
  rows: Row[];
  scope?: NamedSourceResource[];
  evidence: DeploymentEvidence;
  configuration?: DeploymentSourcesConfiguration;
  check: ReactNode;
  inspect: (key: string) => void;
  choose: (key: string, value: string) => void;
  selection: (row: Row) => number;
  confirm: (row: Row) => void;
  editable: boolean;
  canSave: boolean;
}) {
  const [ns, setNs] = useState("");
  const [query, setQuery] = useState("");
  const [detail, setDetail] = useState<"dependencies" | "paths" | null>(null);
  const byKey = new Map(rows.map((r) => [scopeKey(r.workload), r]));
  const selected = scope ?? rows.map((r) => r.workload);
  const namespaces = [...new Set(selected.map((w) => w.namespace ?? ""))]
    .filter(Boolean)
    .sort();
  const filter = query.trim().toLowerCase();
  const visible = selected.filter(
    (w) =>
      (!ns || w.namespace === ns) &&
      [
        w.name,
        ...(byKey.get(scopeKey(w))?.containers.map((c) => c.configuredImage) ??
          []),
      ]
        .join(" ")
        .toLowerCase()
        .includes(filter),
  );
  const current =
    evidence.analysisCurrent !== false &&
    evidence.configurationCurrent !== false;
  const candidates = rows.flatMap((row) => row.candidates);
  const repositories = [...new Set(candidates.map((c) => c.repository))];
  const configs =
    configuration?.repositories ?? evidence.configuration?.repositories ?? [];
  const repoNames = repositories.length
    ? repositories
    : configs.map((c) => c.repository);
  const commits = [...new Set(candidates.map((c) => c.commit).filter(Boolean))];
  const directories = Array.from(
    new Set(
      configs
        .filter((r) => repoNames.includes(r.repository))
        .map((r) => r.directory || "/"),
    ),
  );
  const imageCount = new Set(
    rows.flatMap((w) =>
      w.containers.map((c) => c.configuredImage).filter(Boolean),
    ),
  ).size;
  const matched = rows.filter((w) => w.candidates.length).length;
  const short = (id: string) =>
    id.length > 16 ? id.slice(0, 8) + "…" + id.slice(-4) : id;
  const dependencies = rows.filter((r) => r.dependencies?.length);
  return (
    <div className={guide.guide}>
      <div className={guide.content}>
        <section className={guide.panel} aria-label="Source matches">
          <div className={guide.sectionTitle}>
            <h2>
              <GitBranch size={17} aria-hidden />
              Source matches
            </h2>
            {check}
          </div>
          {!current && (
            <p role="status">
              Repository evidence has changed. Check sources before confirming
              matches.
            </p>
          )}
          <div className={css.filters}>
            <label>
              Namespace
              <select value={ns} onChange={(e) => setNs(e.target.value)}>
                <option value="">All namespaces</option>
                {namespaces.map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </label>
            <label>
              Workload or image
              <span>
                <Search size={16} aria-hidden="true" />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Find a selected workload or image"
                />
              </span>
            </label>
          </div>
          <div className={guide.tableWrap}>
            <table className={guide.table + " " + css.matches}>
              <thead>
                <tr>
                  <th>Workload</th>
                  <th>Source definition</th>
                  <th>Review</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((w) => {
                  const key = scopeKey(w),
                    row = byKey.get(key);
                  const index = row ? selection(row) : -1;
                  const chosen = row?.candidates[index];
                  const confirmed =
                    current &&
                    row?.mappingStatus === "CONFIRMED" &&
                    chosen &&
                    (row.candidates.length === 1 ||
                      configuration?.confirmations?.some(
                        (m) =>
                          scopeKey(m) === key &&
                          candidateKey(m) === candidateKey(chosen),
                      ));
                  return (
                    <tr key={key}>
                      <th scope="row">
                        {row ? (
                          <button
                            type="button"
                            className={css.inspect}
                            aria-label={`Inspect ${w.name} in ${w.namespace || "cluster"}`}
                            onClick={() => inspect(key)}
                          >
                            {w.name}
                          </button>
                        ) : (
                          w.name
                        )}
                        {namespaces.length > 1 && !ns && (
                          <small>{w.namespace}</small>
                        )}
                      </th>
                      <td>
                        {row && row.candidates.length ? (
                          <select
                            aria-label={`Source definition for ${w.name} in ${w.namespace || "cluster"}`}
                            value={chosen ? candidateKey(chosen) : ""}
                            title={
                              chosen
                                ? chosen.repository +
                                  " · " +
                                  chosen.commit +
                                  " · " +
                                  chosen.filePath
                                : undefined
                            }
                            disabled={!canSave || !current || !editable}
                            onChange={(e) => choose(key, e.target.value)}
                          >
                            {!chosen && (
                              <option value="" disabled>
                                Choose a file
                              </option>
                            )}
                            {row.candidates.map((c) => (
                              <option
                                value={candidateKey(c)}
                                key={candidateKey(c)}
                              >
                                {c.filePath}
                                {row.candidates.length > 1
                                  ? " · " +
                                    c.repository +
                                    " @ " +
                                    short(c.commit)
                                  : ""}
                              </option>
                            ))}
                          </select>
                        ) : row?.clusterSnapshot ? (
                          "Cluster snapshot"
                        ) : (
                          "No file matched"
                        )}
                      </td>
                      <td>
                        {confirmed ? (
                          <span className={css.confirmed}>
                            <CheckCircle2 size={15} />
                            Confirmed
                          </span>
                        ) : !current ? (
                          "Recheck"
                        ) : row && chosen && editable ? (
                          <button
                            type="button"
                            className={guide.textAction}
                            disabled={!canSave}
                            onClick={() => confirm(row)}
                          >
                            Confirm source
                          </button>
                        ) : row ? (
                          <button
                            type="button"
                            className={guide.textAction}
                            onClick={() => inspect(key)}
                          >
                            {row.candidates.length ? "Review match" : "Inspect"}
                          </button>
                        ) : (
                          "Pending"
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!visible.length && (
              <p role="status">
                {selected.length
                  ? "No selected workloads match these filters."
                  : "Select workloads to review deployment evidence."}
              </p>
            )}
          </div>
          <div className={css.links}>
            <button
              type="button"
              className={guide.textAction}
              aria-expanded={detail === "dependencies"}
              onClick={() =>
                setDetail(detail === "dependencies" ? null : "dependencies")
              }
            >
              <Network size={15} aria-hidden />
              Review dependency namespaces
            </button>
            <button
              type="button"
              className={guide.textAction}
              aria-expanded={detail === "paths"}
              onClick={() => setDetail(detail === "paths" ? null : "paths")}
            >
              <GitCommitHorizontal size={16} aria-hidden />
              Inspect commit and file paths
            </button>
          </div>
          {detail === "dependencies" && (
            <div className={css.detail}>
              {dependencies.length
                ? dependencies.map((w) => (
                    <div key={scopeKey(w.workload)}>
                      <button
                        type="button"
                        className={guide.textAction}
                        onClick={() => inspect(scopeKey(w.workload))}
                      >
                        {w.workload.namespace}/{w.workload.name}
                      </button>
                      <p>
                        {w.dependencies
                          ?.map(
                            (d) =>
                              d.kind +
                              " · " +
                              (d.namespace ?? "No namespace") +
                              "/" +
                              d.name,
                          )
                          .join(", ")}
                      </p>
                    </div>
                  ))
                : "No dependency namespaces reported for the selected workloads."}
            </div>
          )}
          {detail === "paths" && (
            <div className={css.detail}>
              {candidates.length
                ? rows
                    .filter((w) => w.candidates.length)
                    .map((w) => (
                      <div key={scopeKey(w.workload)}>
                        <strong>
                          {w.workload.namespace}/{w.workload.name}
                        </strong>
                        {w.candidates.map((c) => (
                          <p key={candidateKey(c)}>
                            {c.repository} · {c.filePath} ·{" "}
                            <code>{c.commit}</code>
                          </p>
                        ))}
                      </div>
                    ))
                : "No repository paths have been reported."}
            </div>
          )}
          <p>
            Review ConfigMap and ServiceAccount references against the same file
            and commit.
          </p>
        </section>
        <aside className={guide.side}>
          <section className={guide.panel}>
            <h2>
              <BookOpen size={17} aria-hidden />
              Repository evidence
            </h2>
            <dl className={guide.facts}>
              <div>
                <dt>Repository</dt>
                <dd>{repoNames.join(", ") || "Not reported"}</dd>
              </div>
              <div>
                <dt>Commit</dt>
                <dd title={commits.join(", ")}>
                  {commits.map(short).join(", ") || "Not reported"}
                </dd>
              </div>
              <div>
                <dt>Directory</dt>
                <dd>{directories.join(", ") || "Not reported"}</dd>
              </div>
              <div>
                <dt>Matched workloads</dt>
                <dd>
                  {current ? matched + " of " + selected.length : "Recheck"}
                </dd>
              </div>
              <div>
                <dt>Image references</dt>
                <dd>{imageCount}</dd>
              </div>
            </dl>
          </section>
          <div className={guide.tip}>
            <strong className={guide.withIcon}>
              <FileSearch size={16} aria-hidden />
              Check file contents
            </strong>
            <p>
              Open a workload to inspect registry availability, runtime evidence
              and dependencies. Confirm a file only after reviewing its pinned
              revision.
            </p>
          </div>
        </aside>
      </div>
    </div>
  );
}
