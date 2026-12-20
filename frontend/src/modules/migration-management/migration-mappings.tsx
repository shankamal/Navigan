"use client";
import { useState } from "react";
import { Container, Database, Trash2, Pencil, Boxes } from "lucide-react";
import { Filters, State } from "./migration-evidence";
import ui from "./migration-evidence.module.css";

interface ImageMapping {
  sourceImage: string;
  targetRepository: string;
}
export function ImageMappings({
  rows,
  selected,
  setSelected,
  repositories,
  change,
}: {
  rows: ImageMapping[];
  selected: string;
  setSelected: (v: string) => void;
  repositories: string[];
  change: (source: string, target: string) => void;
}) {
  const [query, setQuery] = useState(""),
    [status, setStatus] = useState("");

  const allowed = new Set(repositories);
  const valid = (row: ImageMapping) =>
    !!row.targetRepository.trim() && allowed.has(row.targetRepository);
  const mapped = rows.filter(valid).length;
  const visible = rows.filter(
    (r) =>
      (!status || (status === "mapped") === valid(r)) &&
      [r.sourceImage, r.targetRepository]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const focused = visible.find((r) => r.sourceImage === selected);
  return (
    <div className={ui.stack}>
      <div className={ui.between}>
        <h3>
          <Container size={19} aria-hidden /> Destination repositories
        </h3>
        <State value={mapped === rows.length ? "MAPPED" : "PENDING"}>
          {mapped} of {rows.length} mapped
        </State>
      </div>
      <Filters
        label="Find image"
        query={query}
        onQuery={(v) => {
          setQuery(v);
          setSelected("");
        }}
        status={status}
        onStatus={(v) => {
          setStatus(v);
          setSelected("");
        }}
        options={[
          ["", "All mappings"],
          ["missing", "Needs mapping"],
          ["mapped", "Mapped"],
        ]}
      />
      <div className={ui.scroll}>
        <table className={ui.table} aria-label="Image mappings">
          <thead>
            <tr>
              <th>Source image</th>
              <th>Digest</th>
              <th className={ui.destination}>Destination repository</th>
              <th>State</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => {
              const [source, digest] = r.sourceImage.split("@"),
                hash = digest?.split(":").pop();
              const name = source.split("/").pop() || source;
              return (
                <tr key={r.sourceImage} data-selected={focused === r}>
                  <td data-column="Source image">
                    <button
                      className={ui.link}
                      type="button"
                      title={r.sourceImage}
                      aria-pressed={focused === r}
                      onClick={() =>
                        setSelected(focused === r ? "" : r.sourceImage)
                      }
                    >
                      <Container size={16} aria-hidden />
                      {name}
                    </button>
                    <small>
                      {source.slice(0, -name.length).replace(/\/$/, "")}
                    </small>
                  </td>
                  <td data-column="Digest">
                    <code title={digest}>
                      {!hash
                        ? "No digest"
                        : hash.length > 14
                          ? hash.slice(0, 6) + "…" + hash.slice(-5)
                          : hash}
                    </code>
                  </td>
                  <td data-column="Destination repository">
                    <select
                      value={valid(r) ? r.targetRepository : ""}
                      aria-label={"Destination repository for " + r.sourceImage}
                      title={r.targetRepository}
                      onChange={(e) => change(r.sourceImage, e.target.value)}
                    >
                      <option value="">Choose an authorized repository</option>
                      {repositories.map((repo) => (
                        <option key={repo} value={repo}>
                          {repo}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td data-column="State">
                    <State value={valid(r) ? "MAPPED" : "REQUIRED"}>
                      {valid(r) ? "Mapped" : "Select"}
                    </State>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {!visible.length && (
        <p role="status">No matching images. Change the search or filter.</p>
      )}
      <small>
        Choose a source image to inspect its full reference and copy the digest.
      </small>
      {!repositories.length && (
        <p role="alert">
          No authorized repositories were returned. Ask your registry owner to
          review access.
        </p>
      )}
    </div>
  );
}

export type Binding = {
  namespace: string;
  statefulSet: string;
  template: string;
  sourceClaim: string;
  ordinal: string;
};
type Candidate = Omit<Binding, "ordinal"> & {
  ordinal: number;
  requestedStorage: string;
};
const labels = {
  namespace: "Namespace",
  statefulSet: "StatefulSet",
  template: "Template",
  sourceClaim: "Source claim",
  ordinal: "Ordinal",
} as const;
export function ClaimBindings({
  rows,
  candidates,
  onChange,
}: {
  rows: Binding[];
  candidates: Candidate[];
  onChange: (rows: Binding[]) => void;
}) {
  const matches = (row: Binding, c: Candidate) =>
    row.namespace === c.namespace && row.sourceClaim === c.sourceClaim;
  return (
    <div className={ui.stack}>
      <div className={ui.between}>
        <h3>
          <Boxes size={18} aria-hidden /> Controller-managed claims
        </h3>
        <strong>{rows.length} bindings</strong>
      </div>
      {candidates.length > 0 && (
        <label>
          Captured StatefulSet claim candidates
          <select
            value=""
            onChange={(e) => {
              const c = candidates[Number(e.target.value)];
              if (e.target.value && c)
                onChange([
                  ...rows,
                  {
                    namespace: c.namespace,
                    statefulSet: c.statefulSet,
                    sourceClaim: c.sourceClaim,
                    ordinal: String(c.ordinal),
                    template: c.template,
                  },
                ]);
            }}
          >
            <option value="">Choose a reviewed claim to add</option>
            {candidates.map((c, i) => (
              <option
                value={i}
                key={i}
                disabled={rows.some((row) => matches(row, c))}
              >
                {c.namespace}/{c.sourceClaim} · {c.statefulSet}/{c.template} ·
                ordinal {c.ordinal} · {c.requestedStorage}
              </option>
            ))}
          </select>
        </label>
      )}
      <p>
        Compare each binding with the captured controller and claim evidence.
      </p>
      {rows.map((r, i) => {
        const candidate = candidates.find((c) => matches(r, c));
        const consistent =
          candidate &&
          candidate.statefulSet === r.statefulSet &&
          candidate.template === r.template &&
          String(candidate.ordinal) === r.ordinal;
        return (
          <section key={i} className={ui.inset}>
            <div className={ui.between}>
              <strong>
                <Database size={17} aria-hidden /> {r.namespace}/
                {r.sourceClaim || "New claim"}
              </strong>
              <small>
                {consistent
                  ? candidate.requestedStorage
                  : "Check against source evidence"}
              </small>
            </div>
            <div className={ui.binding}>
              {(["statefulSet", "template", "ordinal"] as const).map((k) => (
                <div key={k}>
                  <small>{labels[k]}</small>
                  <strong>{r[k] || "Required"}</strong>
                </div>
              ))}
            </div>
            <details open={!r.sourceClaim || undefined}>
              <summary>
                <Pencil size={14} aria-hidden /> Edit claim details
              </summary>
              <div className={ui.fields}>
                {(Object.keys(labels) as (keyof Binding)[]).map((key) => (
                  <label key={key}>
                    {labels[key]} {i + 1}
                    <input
                      value={r[key]}
                      maxLength={key === "ordinal" ? 10 : 253}
                      onChange={(e) =>
                        onChange(
                          rows.map((row, index) =>
                            index === i
                              ? { ...row, [key]: e.target.value }
                              : row,
                          ),
                        )
                      }
                    />
                  </label>
                ))}
              </div>
            </details>
            <button
              type="button"
              className={ui.link}
              onClick={() => onChange(rows.filter((_, index) => index !== i))}
            >
              <Trash2 size={14} aria-hidden /> Remove claim binding
            </button>
          </section>
        );
      })}
      <button
        type="button"
        disabled={rows.length >= 2000}
        onClick={() =>
          onChange([
            ...rows,
            {
              namespace: "",
              statefulSet: "",
              template: "",
              sourceClaim: "",
              ordinal: "0",
            },
          ])
        }
      >
        Enter a claim binding manually
      </button>
    </div>
  );
}
