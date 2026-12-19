"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  ClipboardList,
  Clock3,
  Eye,
  Info,
  LockKeyhole,
  Search,
  ShieldCheck,
} from "lucide-react";
import { WorkspaceHeading } from "@/shared/components/workspace-heading";
import type { SourceClusterRegistration as Registration } from "./model";
import { PlatformIcon } from "./platform-icon";
import css from "./source-guide.module.css";

const steps = {
  assessment: "Assessment",
  cluster: "Source cluster",
  setup: "Connector setup",
  verification: "Verification",
};
export type SourceStep = keyof typeof steps;
const methods = {
  AWS_SSM: "AWS Systems Manager",
  MANUAL_HELM: "Helm configuration",
  GITOPS: "GitOps delivery",
};
type Delivery = keyof typeof methods;
interface GuideProps {
  journey: string[];
  page: SourceStep;
  navigate: (page: SourceStep) => void;
  name: string;
  customer?: string;
  customerReady: boolean;
  assessmentFields: ReactNode;
  clusterFields: ReactNode;
  ssmFields: ReactNode;
  validation: ReactNode;
  reuse: ReactNode;
  references: ReactNode;
  hostCheck: ReactNode;
  sources: Registration[];
  selected?: Registration;
  loading: boolean;
  listError: boolean;
  refresh: () => void;
  existing: boolean;
  choose: (item: Registration) => void;
  toggleMode: (existing: boolean) => void;
  clusterName: string;
  region: string;
  aws: boolean;
  delivery: Delivery;
  changeDelivery: (method: Delivery) => void;
  saved: boolean;
  draft: boolean;
  match: boolean;
  locked: boolean;
  canSave: boolean;
  canDeliver: boolean;
  command: boolean;
  polling: boolean;
  verifiedAt: string;
  expires?: string;
  notice: string;
  error: string;
  blocked: boolean;
  download: () => void;
  retry: () => void;
  verify: () => void;
  proceed: () => void;
}

function place(item: Registration) {
  return [
    item.locationType === "ON_PREMISES"
      ? "On-premises"
      : item.cloudProvider || "Other",
    item.region,
  ]
    .filter(Boolean)
    .join(" · ");
}
function lastConnected(item: Registration) {
  const time = Date.parse(
    typeof item.connectorLastSeenAt === "string"
      ? item.connectorLastSeenAt
      : (item.lastConnectedAt ?? ""),
  );
  return Number.isFinite(time)
    ? new Date(time).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "Not reported";
}

function Connections({ p }: { p: GuideProps }) {
  const [search, setSearch] = useState("");
  const [location, setLocation] = useState("");
  const items = p.sources.filter(
    (item) =>
      (!location || item.locationType === location) &&
      [item.name, item.distribution, place(item)]
        .join(" ")
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
  );
  const selected = p.selected;
  return (
    <>
      <div className={css.filters}>
        <label>
          <Search size={16} aria-hidden="true" />
          <input
            type="search"
            aria-label="Find a source cluster"
            value={search}
            placeholder="Find a source cluster"
            onKeyDown={(event) => {
              if (event.key === "Enter") event.preventDefault();
            }}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        <select
          value={location}
          aria-label="Filter source locations"
          onChange={(e) => setLocation(e.target.value)}
        >
          <option value="">All locations</option>
          <option value="CLOUD">Cloud</option>
          <option value="ON_PREMISES">On-premises</option>
          <option value="OTHER">Other</option>
        </select>
      </div>
      {p.listError ? (
        <div role="alert">
          Unable to load source clusters.{" "}
          <button
            className="button button-secondary"
            type="button"
            onClick={p.refresh}
          >
            Retry
          </button>
        </div>
      ) : p.loading ? (
        <p role="status">Loading source clusters…</p>
      ) : !items.length ? (
        <p className={css.note}>
          {p.sources.length
            ? "No matching clusters. Change the search or location filter."
            : "No available registrations for this customer. Select Register new cluster to continue."}
        </p>
      ) : (
        <div
          className={css.list}
          role="radiogroup"
          aria-label="Connected source cluster"
        >
          <div className={css.columns} aria-hidden="true">
            <span>Source cluster</span>
            <span>Location</span>
            <span>Last connected</span>
            <span>Status</span>
          </div>
          {items.map((item) => {
            const chosen = selected?.sourceClusterId === item.sourceClusterId;
            const connected = item.status === "CONNECTED";
            return (
              <label
                key={item.sourceClusterId}
                className={css.row}
                data-selected={chosen}
              >
                <span className={css.cluster}>
                  <input
                    type="radio"
                    name="sourceId"
                    checked={chosen}
                    onChange={() => p.choose(item)}
                    disabled={p.locked}
                  />
                  <PlatformIcon platform="KUBERNETES" />
                  <span>
                    <strong>{item.name}</strong>
                    <small>{item.distribution || "Kubernetes"}</small>
                  </span>
                </span>
                <span>{place(item)}</span>
                <span>{lastConnected(item)}</span>
                <span className={css.badge} data-ready={connected}>
                  {connected ? (
                    <CheckCircle2 size={13} />
                  ) : (
                    <Clock3 size={13} />
                  )}
                  {connected
                    ? "Connected"
                    : item.status === "STALE"
                      ? "Stale"
                      : "Pending"}
                </span>
              </label>
            );
          })}
        </div>
      )}
      {selected && (
        <div className={css.success}>
          <CheckCircle2 size={17} />
          <div>
            <strong>Selected cluster · {selected.name}</strong>
            <p>
              Verify the connector heartbeat after saving. Reusing a
              registration does not install a connector.
            </p>
          </div>
        </div>
      )}
    </>
  );
}
function DeliveryOptions({ p }: { p: GuideProps }) {
  const ssm = p.delivery === "AWS_SSM";
  return (
    <>
      <div
        className={css.options}
        role="radiogroup"
        aria-label="Connector delivery method"
      >
        {(["AWS_SSM", "MANUAL_HELM", "GITOPS"] as const).map((method) => (
          <label key={method} data-selected={method === p.delivery}>
            <input
              type="radio"
              name="delivery"
              checked={method === p.delivery}
              disabled={p.locked || (method === "AWS_SSM" && !p.aws)}
              onChange={() => p.changeDelivery(method)}
            />
            <PlatformIcon
              platform={
                method === "AWS_SSM"
                  ? "AWS"
                  : method === "GITOPS"
                    ? "GITOPS"
                    : "KUBERNETES"
              }
            />
            <strong>{methods[method]}</strong>
          </label>
        ))}
      </div>
      {!p.aws && (
        <small>AWS Systems Manager requires an AWS source host.</small>
      )}
      {ssm ? (
        <fieldset disabled={p.locked}>{p.ssmFields}</fieldset>
      ) : (
        <>
          <h3>
            {p.delivery === "GITOPS"
              ? "Use your approved GitOps process"
              : "Set up the connector with Helm"}
          </h3>
          <ol className={css.timeline}>
            <li>
              <ClipboardList />
              <div>
                <strong>Generate the enrollment file</strong>
                <p>
                  Save the source registration and download the short-lived
                  configuration.
                </p>
              </div>
            </li>
            <li>
              <ShieldCheck />
              <div>
                <strong>Review access with the cluster owner</strong>
                <p>Confirm the namespace and read-only permissions.</p>
              </div>
            </li>
            <li>
              <PlatformIcon
                platform={p.delivery === "GITOPS" ? "GITOPS" : "KUBERNETES"}
              />
              <div>
                <strong>
                  {p.delivery === "GITOPS"
                    ? "Sync the connector through your reconciler"
                    : "Install the approved Helm chart"}
                </strong>
                <p>
                  {p.delivery === "GITOPS"
                    ? "Use your approved secret store. Keep the enrollment file out of Git."
                    : "Pass the enrollment configuration securely to the cluster administrator."}
                </p>
              </div>
            </li>
            <li>
              <CheckCircle2 />
              <div>
                <strong>Return to verify the connection</strong>
                <p>Check for a recent connector heartbeat after setup.</p>
              </div>
            </li>
          </ol>
        </>
      )}
      {p.reuse}
    </>
  );
}
function Verification({ p, verified }: { p: GuideProps; verified: boolean }) {
  const ssm = p.selected?.deliveryMethod === "AWS_SSM";
  const expired = Boolean(p.verifiedAt && !verified);
  return (
    <>
      <div
        className={
          verified
            ? css.success
            : p.blocked || expired || p.error
              ? css.warning
              : css.note
        }
        role="status"
      >
        {verified ? (
          <CheckCircle2 size={20} />
        ) : p.blocked || expired || p.error ? (
          <CircleAlert size={20} />
        ) : (
          <Clock3 size={20} />
        )}
        <div>
          <strong>
            {verified
              ? "Ready for discovery"
              : expired
                ? "Verification expired"
                : p.polling
                  ? "Waiting for the first heartbeat"
                  : p.blocked
                    ? "Host check needs attention"
                    : p.error
                      ? "Connection needs attention"
                      : p.expires
                        ? "Finish connector setup"
                        : "Verify the source connection"}
          </strong>
          {p.blocked ? (
            p.hostCheck
          ) : (
            <p>
              {expired
                ? "Verify the connection again before continuing."
                : p.notice ||
                  "Check the connector heartbeat before proceeding to discovery."}
            </p>
          )}
        </div>
      </div>
      {p.expires && !verified && (
        <div className={css.download}>
          <h3>
            {p.selected?.deliveryMethod === "GITOPS" ? "GitOps" : "Helm"}{" "}
            enrollment configuration
          </h3>
          <p>
            Expires {new Date(p.expires).toLocaleString()}. Keep this file out
            of Git, chat and shared tickets.
          </p>
          <button
            className="button button-secondary"
            type="button"
            disabled={p.locked}
            onClick={p.download}
          >
            Download enrollment configuration
          </button>
        </div>
      )}
      <h3>Connection checks</h3>
      <dl className={css.checks}>
        <div>
          <dt>Source registration</dt>
          <dd>{p.saved ? "Linked to draft" : "Save required"}</dd>
        </div>
        {p.command && (
          <div>
            <dt>Systems Manager command</dt>
            <dd>Submitted</dd>
          </div>
        )}
        <div>
          <dt>Connector heartbeat</dt>
          <dd>
            {verified
              ? "Verified · " + new Date(p.verifiedAt).toLocaleTimeString()
              : p.polling
                ? "Checking…"
                : expired
                  ? "Check again"
                  : "Awaiting verification"}
          </dd>
        </div>
        <div>
          <dt>Kubernetes access and inventory</dt>
          <dd>Checked during discovery</dd>
        </div>
      </dl>
      {!p.blocked && p.hostCheck}
      {p.canDeliver && p.saved && (
        <details className={css.recovery}>
          <summary>
            {ssm
              ? "Connector installation and recovery"
              : "Prepare enrollment configuration"}
          </summary>
          <p>
            {ssm
              ? "Check the previous command before retrying. This sends an installation command to the registered host."
              : "Generate a short-lived file for your approved installation process."}
          </p>
          <button
            type="button"
            className="button button-secondary"
            disabled={p.locked}
            onClick={p.retry}
          >
            {ssm
              ? p.command
                ? "Retry installation"
                : p.selected?.lastConnectedAt ||
                    p.selected?.status === "CONNECTED"
                  ? "Restore connector"
                  : "Install connector"
              : "Generate enrollment configuration"}
          </button>
        </details>
      )}
      {p.references}
    </>
  );
}
function Guidance({ p }: { p: GuideProps }) {
  if (p.page === "assessment")
    return (
      <>
        <section className={css.panel}>
          <h2>Getting started</h2>
          <ol className={css.timeline}>
            <li>
              <Clock3 />
              <div>
                <strong>Name the assessment</strong>
                <p>Choose an active customer.</p>
              </div>
            </li>
            <li>
              <LockKeyhole />
              <div>
                <strong>Connect a source</strong>
                <p>Reuse a connection or set one up.</p>
              </div>
            </li>
            <li>
              <LockKeyhole />
              <div>
                <strong>Discover workloads</strong>
                <p>Inspect the source before choosing scope.</p>
              </div>
            </li>
          </ol>
        </section>
        <section className={css.panel}>
          <h2>
            <ClipboardList size={19} /> Before you start
          </h2>
          <p>
            Have your cluster name and connector access ready. You can reuse an
            existing customer registration.
          </p>
        </section>
      </>
    );
  const registration =
    p.existing || p.page === "verification" ? p.selected : undefined;
  return (
    <>
      <section className={css.panel}>
        <h2>
          {p.page === "cluster" && !p.existing
            ? "New connection"
            : "Source details"}
        </h2>
        <dl className={css.facts}>
          <div>
            <dt>Customer</dt>
            <dd>{p.customer || "—"}</dd>
          </div>
          <div>
            <dt>Cluster</dt>
            <dd>
              {registration?.name ||
                (!p.existing && p.clusterName) ||
                "Not selected"}
            </dd>
          </div>
          <div>
            <dt>Platform</dt>
            <dd>Self-managed Kubernetes</dd>
          </div>
          <div>
            <dt>Location</dt>
            <dd>
              {registration
                ? place(registration)
                : (!p.existing && p.region) || "—"}
            </dd>
          </div>
          {registration && (
            <div>
              <dt>Delivery</dt>
              <dd>{methods[registration.deliveryMethod]}</dd>
            </div>
          )}
        </dl>
        {registration?.deliveryMethod === "AWS_SSM" && (
          <details>
            <summary>Host details</summary>
            <dl className={css.facts}>
              {[
                ["AWS account ID", "accountId"],
                ["Managed instance", "managedInstanceId"],
                ["Kubeconfig path", "kubeconfigPath"],
              ].map(([label, key]) => (
                <div key={key}>
                  <dt>{label}</dt>
                  <dd>
                    {String(
                      registration.deliveryConfiguration?.[key] ??
                        "Not specified",
                    )}
                  </dd>
                </div>
              ))}
            </dl>
          </details>
        )}
      </section>
      {p.page === "setup" && (
        <div className={css.warning}>
          <CircleAlert size={18} />
          <div>
            <strong>
              {p.delivery === "AWS_SSM"
                ? "Installation changes the source"
                : "Protect the enrollment file"}
            </strong>
            <p>
              {p.delivery === "AWS_SSM"
                ? "Confirm the account and host before installation. Enter the kubeconfig path only, never its contents."
                : "Share the configuration securely with the authorized administrator."}
            </p>
          </div>
        </div>
      )}
      <div className={css.hint}>
        <Eye size={18} />
        <div>
          <strong>Read-only access</strong>
          <p>
            Discovery collects sanitized metadata. Credentials, Secret values
            and application data stay at the source.
          </p>
        </div>
      </div>
    </>
  );
}
export function SourceGuide(p: GuideProps) {
  const { page, existing, locked, navigate } = p;
  const heading = useRef<HTMLHeadingElement>(null);
  const previousPage = useRef(page);
  const content = useRef<HTMLDivElement>(null);
  const [expired, setExpired] = useState("");
  useEffect(() => {
    if (!p.verifiedAt) return;
    const until = Date.parse(p.verifiedAt) + 120000 - Date.now();
    const timer = setTimeout(
      () => setExpired(p.verifiedAt),
      Math.max(0, until),
    );
    return () => clearTimeout(timer);
  }, [p.verifiedAt]);
  const verified = Boolean(p.saved && p.verifiedAt && expired !== p.verifiedAt);
  const details = page === "assessment";
  const pick = page === "cluster";
  const setup = page === "setup";
  const check = page === "verification";
  const source = p.existing ? p.selected : undefined;
  const available = Boolean(
    source &&
    !p.listError &&
    p.sources.some((item) => item.sourceClusterId === source.sourceClusterId),
  );
  const title = details
    ? "Create a migration assessment"
    : pick
      ? existing
        ? "Choose a source cluster"
        : "Register a source cluster"
      : setup
        ? p.delivery === "AWS_SSM"
          ? "Set up the source connector"
          : "Prepare connector configuration"
        : verified
          ? "Source connection verified"
          : p.blocked || p.error
            ? "Resolve a connection issue"
            : "Check the source connection";
  const subtitle = details
    ? "Give the assessment a recognizable name and choose the customer that owns the source."
    : pick
      ? existing
        ? "Reuse an existing registration or register a new Kubernetes source for this customer."
        : "Identify where the cluster runs to see the available connector methods."
      : setup
        ? "Choose how to deliver the read-only connector to the source cluster."
        : "Review the latest connector signal before starting discovery.";
  const previous = pick
    ? "assessment"
    : setup || existing
      ? "cluster"
      : "setup";
  useEffect(() => {
    if (previousPage.current === page) return;
    previousPage.current = page;
    heading.current?.focus({ preventScroll: true });
    content.current?.scrollIntoView?.({ block: "start" });
  }, [page]);
  const submit = (label: string, install: boolean) => (
    <button
      key={install ? "connect" : "draft"}
      type="submit"
      name="intent"
      value={install ? "connect" : "draft"}
      disabled={!p.canSave || (pick && !available)}
      className={install ? "button button-primary" : "button button-secondary"}
    >
      {label}
      {install && <ArrowRight size={16} />}
    </button>
  );
  const stageTitle = p.name.trim() || "New assessment";
  return (
    <div ref={content} className={css.guide}>
      <WorkspaceHeading>
        <header className={css.heading}>
          <div>
            <h1 ref={heading} tabIndex={-1}>
              {title}
            </h1>
            <p>{subtitle}</p>
          </div>
          <Link className="button button-secondary" href="/migrations">
            <ArrowLeft size={15} />
            All migrations
          </Link>
        </header>
      </WorkspaceHeading>
      <aside className={css.rail} aria-label="Migration workflow">
        <small>Migration workspace</small>
        <strong>
          {stageTitle.split(/(?<=[_-])/).map((part, i) => (
            <span key={i}>
              {part}
              <wbr />
            </span>
          ))}
        </strong>
        <p>{p.customer}</p>
        <ol>
          {p.journey.map((label, i) => (
            <li key={label} aria-current={i === 0 ? "step" : undefined}>
              <span>{i + 1}</span>
              {label}
            </li>
          ))}
        </ol>
      </aside>
      <div className={css.body}>
        <nav className={css.tabs} aria-label="Source connection steps">
          {(Object.keys(steps) as SourceStep[]).map((key) => {
            const enabled =
              key === "assessment" ||
              (key === "cluster" && !details) ||
              (key === "setup" && !existing && check) ||
              (key === "verification" && p.saved);
            return (
              <button
                key={key}
                type="button"
                aria-current={page === key ? "step" : undefined}
                disabled={locked || !enabled || page === key}
                onClick={() => navigate(key)}
              >
                {steps[key]}
              </button>
            );
          })}
        </nav>
        <div className={css.content}>
          <section className={css.panel}>
            {p.validation}
            {p.error && (
              <div role="alert" className={css.warning}>
                <CircleAlert size={16} />
                {p.error}
              </div>
            )}
            {details && (
              <>
                <h2>Assessment details</h2>
                <div className={css.identity}>{p.assessmentFields}</div>
                <h2 className={css.scope}>Migration scope</h2>
                <div className={css.success}>
                  <CheckCircle2 size={18} />
                  <div>
                    <strong>Workload migration</strong>
                    <p>
                      Assess application workloads and their Kubernetes
                      dependencies.
                    </p>
                  </div>
                </div>
                <div className={css.note}>
                  <Info size={18} />
                  <div>
                    <strong>Read-only assessment</strong>
                    <p>
                      Navigan inspects workload metadata without changing your
                      applications.
                    </p>
                  </div>
                </div>
              </>
            )}
            {pick && (
              <>
                <h2>Source connection</h2>
                <div
                  className={css.options}
                  role="radiogroup"
                  aria-label="Source registration"
                >
                  {[true, false].map((value) => (
                    <label
                      key={String(value)}
                      data-selected={existing === value}
                    >
                      <input
                        type="radio"
                        disabled={locked}
                        name="source-mode"
                        checked={existing === value}
                        onChange={() => p.toggleMode(value)}
                      />
                      <span>
                        <strong>
                          {value
                            ? "Use connected cluster"
                            : "Register new cluster"}
                        </strong>
                        <small>
                          {value
                            ? "Reuse a read-only connector."
                            : "Create a new registration."}
                        </small>
                      </span>
                    </label>
                  ))}
                </div>
                {existing ? (
                  <Connections p={p} />
                ) : (
                  <>
                    {p.clusterFields}
                    {p.reuse}
                    <div className={css.note}>
                      <Info size={17} />
                      Check existing registrations first to avoid installing a
                      second connector.
                    </div>
                  </>
                )}
              </>
            )}
            {setup && (
              <>
                <h2>Connector delivery</h2>
                <DeliveryOptions p={p} />
              </>
            )}
            {check && <Verification p={p} verified={verified} />}
          </section>
          <aside className={css.side}>
            <Guidance p={p} />
          </aside>
        </div>
        <footer className={css.footer}>
          {details ? (
            <Link href="/migrations" className="button button-secondary">
              <ArrowLeft size={16} />
              {p.draft ? "Close" : "Cancel"}
            </Link>
          ) : (
            <button
              type="button"
              disabled={locked}
              className="button button-secondary"
              onClick={() => navigate(previous)}
            >
              <ArrowLeft size={16} /> Back
            </button>
          )}
          <div>
            {details && (
              <button
                type="button"
                className="button button-primary"
                disabled={!p.canSave || !p.customerReady}
                onClick={() => navigate("cluster")}
              >
                Choose source cluster <ArrowRight size={16} />
              </button>
            )}
            {pick && !existing && (
              <button
                type="button"
                disabled={locked}
                className="button button-primary"
                onClick={() => navigate("setup")}
              >
                Choose delivery method <ArrowRight size={16} />
              </button>
            )}
            {pick &&
              existing &&
              (p.saved ? (
                <button
                  className="button button-primary"
                  type="button"
                  disabled={locked}
                  onClick={() => navigate("verification")}
                >
                  Review connection <ArrowRight size={16} />
                </button>
              ) : (
                submit(p.draft ? "Save changes" : "Use selected cluster", true)
              ))}
            {setup &&
              (p.saved ? (
                <button
                  type="button"
                  className="button button-primary"
                  disabled={locked}
                  onClick={() => navigate("verification")}
                >
                  Review connection <ArrowRight size={16} />
                </button>
              ) : (
                <>
                  {submit(p.draft ? "Save changes" : "Save draft", false)}
                  {submit(
                    p.match
                      ? "Reuse connection"
                      : p.delivery === "AWS_SSM"
                        ? "Save and install connector"
                        : "Save and generate configuration",
                    true,
                  )}
                </>
              ))}
            {check && (
              <>
                <button
                  type="button"
                  disabled={locked || !p.saved}
                  className={
                    verified
                      ? "button button-secondary"
                      : "button button-primary"
                  }
                  onClick={p.verify}
                >
                  {p.polling ? "Checking heartbeat…" : "Verify connection"}
                </button>
                {verified && (
                  <button
                    type="button"
                    disabled={locked}
                    className="button button-primary"
                    onClick={p.proceed}
                  >
                    Continue to discovery <ArrowRight size={16} />
                  </button>
                )}
              </>
            )}
          </div>
        </footer>
      </div>
    </div>
  );
}
