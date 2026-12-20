"use client";

import { Fragment, useState, type ReactNode } from "react";
import {
  ChevronRight,
  AlertCircle,
  CheckCircle2,
  Clock,
  Copy,
  Info,
  Search,
  SlidersHorizontal,
} from "lucide-react";
import ui from "./migration-evidence.module.css";

export function State({
  value,
  children,
}: {
  value: string;
  children?: ReactNode;
}) {
  const good = [
    "REVIEWED",
    "MAPPED",
    "READY",
    "BOUND",
    "PASSED",
    "APPROVED",
    "COMPATIBLE",
    "CONFIGURED",
    "CREATED",
    "SUPPORTED",
    "COMPLETED",
  ].includes(value);
  const warning =
    /FAILED|BLOCK|ERROR|REQUIRED|UNSUPPORTED|INTENT|MISSING|EXPIRED|DENIED|INCOMPATIBLE/.test(
      value,
    );
  const Icon = good ? CheckCircle2 : warning ? AlertCircle : Clock;
  return (
    <span
      className={ui.state}
      data-tone={good ? "ok" : warning ? "attention" : "waiting"}
    >
      <Icon size={15} aria-hidden />
      {children ??
        value.charAt(0) + value.slice(1).replaceAll("_", " ").toLowerCase()}
    </span>
  );
}

export function RecordFields({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className={ui.record}>
      {items.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{value ?? "Unavailable"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Guidance({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <section className={ui.guidance}>
      <strong>
        <Info size={16} aria-hidden />
        {title}
      </strong>
      <p>{children}</p>
    </section>
  );
}

export function Reference({ value, label }: { value: string; label: string }) {
  const [notice, setNotice] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setNotice("Copied");
    } catch {
      setNotice("Select the full value to copy manually.");
    }
  }
  return (
    <span className={ui.reference}>
      <code>{value}</code>
      <button
        type="button"
        className={ui.link}
        onClick={() => void copy()}
        aria-label={"Copy " + label}
        title={"Copy " + label}
      >
        <Copy size={15} aria-hidden /> Copy
      </button>
      <small role="status">{notice}</small>
    </span>
  );
}

export function Filters({
  label,
  query,
  onQuery,
  status,
  onStatus,
  options,
}: {
  label: string;
  query: string;
  onQuery: (v: string) => void;
  status: string;
  onStatus: (v: string) => void;
  options: [string, string][];
}) {
  return (
    <div className={ui.tools}>
      <label>
        <Search size={16} aria-hidden />
        <input
          type="search"
          placeholder={label}
          aria-label={label}
          value={query}
          onChange={(e) => onQuery(e.target.value)}
        />
      </label>
      <label>
        <SlidersHorizontal size={16} aria-hidden />
        <select
          aria-label={label + " by status"}
          value={status}
          onChange={(e) => onStatus(e.target.value)}
        >
          {options.map(([id, text]) => (
            <option key={id} value={id}>
              {text}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

export type EvidenceRow = {
  key: string;
  kind: string;
  name: string;
  namespace: string;
  status: string;
  detail?: ReactNode;
};
export function EvidenceTable({
  rows,
  title,
}: {
  rows: EvidenceRow[];
  title: string;
}) {
  const [query, setQuery] = useState(""),
    [filter, setFilter] = useState("");
  const [opened, setOpened] = useState("");
  const states = Array.from(new Set(rows.map((r) => r.status)));
  const active = states.includes(filter) ? filter : "";
  const results = rows.filter(
    (r) =>
      (!active || r.status === active) &&
      [r.kind, r.name, r.namespace, r.key]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  return (
    <div className={ui.stack}>
      <div className={ui.between}>
        <strong>{title}</strong>
        <small>
          {results.length} of {rows.length}
        </small>
      </div>
      <Filters
        label={"Find in " + title.toLowerCase()}
        query={query}
        onQuery={setQuery}
        status={active}
        onStatus={setFilter}
        options={[
          ["", "All statuses"],
          ...states.map((s): [string, string] => [s, s.replaceAll("_", " ")]),
        ]}
      />
      <div className={ui.scroll}>
        <table aria-label={title} className={ui.table}>
          <thead>
            <tr>
              <th>Resource</th>
              <th>Kind</th>
              <th>Namespace</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {results.map((r) => (
              <Fragment key={r.key}>
                <tr data-selected={opened === r.key}>
                  <td data-column="Resource">
                    {r.detail ? (
                      <button
                        className={ui.link}
                        type="button"
                        aria-expanded={opened === r.key}
                        onClick={() => setOpened(opened === r.key ? "" : r.key)}
                      >
                        <ChevronRight size={15} aria-hidden />
                        {r.name}
                      </button>
                    ) : (
                      <strong>{r.name}</strong>
                    )}
                  </td>
                  <td data-column="Kind">{r.kind}</td>
                  <td data-column="Namespace">{r.namespace || "Cluster"}</td>
                  <td data-column="Status">
                    <State value={r.status} />
                  </td>
                </tr>
                {r.detail && (
                  <tr hidden={opened !== r.key}>
                    <td colSpan={4}>
                      <div className={ui.detail}>{r.detail}</div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {!results.length && (
        <p role="status">
          {rows.length
            ? "No matching resources. Change the search or status filter."
            : "No records returned."}
        </p>
      )}
    </div>
  );
}
