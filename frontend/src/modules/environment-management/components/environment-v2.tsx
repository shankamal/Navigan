"use client";

import "./environment-workspace.css";
import "./environment-v2.css";
import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Cloud, Layers3, ShieldCheck } from "lucide-react";
import {
  useCustomer,
  useCustomers,
} from "@/modules/customer-management/hooks/queries";
import { ProviderBadges } from "@/modules/customer-management/components/customer-badges";
import { useAuth } from "@/shared/auth/auth-provider";
import { hasPermission } from "@/shared/auth/permissions";
import {
  Button,
  ErrorNotice,
  PageHeading,
  formatDateTime,
} from "@/shared/components/ui";
import { useWorkspaceScope } from "@/shared/components/workspace-scope-context";
import { useMetadata, useEnvironment, useEnvironments } from "../hooks/queries";
import {
  awsRegions,
  cloudConnections,
  type CloudConnection,
} from "../services/cloud-connections";
import {
  distributions,
  type Environment,
  type EnvironmentInput,
  type AwsDiscovery,
  type JsonValue,
} from "../model/types";
import { environments } from "../services/environments";
import { EnvironmentForm } from "./environment-form";
import {
  environmentNames,
  savedWizardDraft,
  verifyDiscoveryScope,
  type WizardDraft,
} from "./aws-discovery-panel";

const steps = [
  "Environment details",
  "Discover resources",
  "Select resources",
  "Review and submit",
];

export function EnvironmentV2({
  draftId,
  showDrafts,
  savedId,
}: {
  draftId?: string;
  showDrafts?: boolean;
  savedId?: string;
}) {
  const { identity } = useAuth();
  const { customerId } = useWorkspaceScope();
  if (
    !identity?.roles.includes("CLOUD_ENGINEER") ||
    !hasPermission(identity, "environment.create") ||
    ((draftId || showDrafts) && !hasPermission(identity, "environment.edit"))
  )
    return (
      <p role="alert">
        Environment-2.0 requires Cloud Engineer access with permission to create
        or edit environments.
      </p>
    );
  if (showDrafts)
    return (
      <GuidedDrafts
        key={customerId}
        scope={customerId === "all" ? "" : customerId}
        savedId={savedId}
      />
    );
  return (
    <ScopedSetup
      key={[
        identity.subject,
        identity.authorizationRevision,
        customerId,
        draftId,
      ].join(":")}
      scope={customerId === "all" ? "" : customerId}
      draftId={draftId}
    />
  );
}

function GuidedDrafts({ scope, savedId }: { scope: string; savedId?: string }) {
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const query = useEnvironments({
    page,
    pageSize: 10,
    sort: "updatedAt,desc",
    status: "DRAFT",
    creationWorkflow: "environment-v2",
    kubernetesDistribution: "EKS",
    customerId: scope || undefined,
    cloudProvider: "AWS",
    search: search.trim() || undefined,
  });
  const rows =
    query.data?.items.filter(
      (row) =>
        row.status === "DRAFT" &&
        !row.approvedVersion &&
        row.cloudProvider === "AWS" &&
        row.kubernetesDistribution === "EKS" &&
        (!scope || row.customerId === scope),
    ) ?? [];
  return (
    <div className="environment-workspace env-v2">
      <PageHeading
        title="Environment-2.0 drafts"
        description="Continue a saved setup. Navigan checks AWS again before you select resources."
        action={
          <Link className="button button-primary" href="/environment-v2">
            New environment
          </Link>
        }
      />
      <section
        className="panel panel-padding env-v2-drafts"
        aria-label="Saved drafts"
      >
        {rows.some((row) => row.environmentId === savedId) && (
          <strong role="status">Draft saved</strong>
        )}
        <label className="field">
          <span>Find a draft</span>
          <input
            type="search"
            maxLength={150}
            placeholder="Environment or customer name"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(0);
            }}
          />
        </label>
        {query.isPending ? (
          <p role="status">Loading drafts…</p>
        ) : query.error ? (
          <ErrorNotice
            error={query.error}
            onRetry={() => void query.refetch()}
          />
        ) : rows.length ? (
          rows.map((row) => (
            <article key={row.environmentId}>
              <div>
                <strong>{row.environmentName}</strong>
                <p className="muted">
                  {row.customerName} · {row.environmentType} · AWS / EKS · Saved{" "}
                  {formatDateTime(row.updatedAt || row.createdAt)}
                </p>
              </div>
              <Link
                className="button button-secondary"
                href={
                  "/environment-v2?draft=" +
                  encodeURIComponent(row.environmentId)
                }
              >
                Continue setup
              </Link>
            </article>
          ))
        ) : (
          <p role="status">
            No matching drafts. If you only have a setup request, enter the same
            environment details, discover resources and use “Already have a
            setup request ID?” to check its status.
          </p>
        )}
        {(page > 0 || (query.data?.pagination.totalPages ?? 0) > 1) && (
          <div className="form-actions">
            <Button
              type="button"
              variant="secondary"
              disabled={!page || query.isFetching}
              onClick={() => setPage(page - 1)}
            >
              Previous
            </Button>
            <span>Page {page + 1}</span>
            <Button
              type="button"
              variant="secondary"
              disabled={
                query.isFetching ||
                page + 1 >= (query.data?.pagination.totalPages ?? 0)
              }
              onClick={() => setPage(page + 1)}
            >
              Next
            </Button>
          </div>
        )}
      </section>
    </div>
  );
}

function ScopedSetup({ scope, draftId }: { scope: string; draftId?: string }) {
  const draft = useEnvironment(draftId ?? "");
  if (!draftId) return <EnvironmentDetailsForm scope={scope} />;
  if (draft.isPending) return <p role="status">Loading draft…</p>;
  if (draft.error)
    return (
      <ErrorNotice error={draft.error} onRetry={() => void draft.refetch()} />
    );
  const env = draft.data;
  if (
    env.environmentId !== draftId ||
    (scope && scope !== env.customerId) ||
    env.approvedVersion ||
    !["DRAFT", "REJECTED"].includes(env.status) ||
    env.cloudProvider !== "AWS" ||
    env.kubernetesDistribution !== "EKS" ||
    env.configurationSchemaVersion !== "1.0" ||
    (env.configuration.extensions as Record<string, unknown> | undefined)
      ?.creationWorkflow !== "environment-v2"
  )
    return (
      <p role="alert">
        This draft is unavailable for Environment-2.0 in the current workspace.{" "}
        <Link href="/environments">View environments</Link>
      </p>
    );
  return <EnvironmentDetailsForm scope={env.customerId} draft={env} />;
}

function EnvironmentDetailsForm({
  scope,
  draft,
}: {
  scope: string;
  draft?: Environment;
}) {
  const [initialVersion] = useState(draft?.version);
  const [savedDraft, setSavedDraft] = useState<Environment>();
  const [previous, setPrevious] = useState(draft?.configuration);
  const [previousDetails, setPreviousDetails] = useState({
    name: draft?.environmentName,
    type: draft?.environmentType,
  });
  const [saved] = useState(() => savedWizardDraft(draft?.configuration, scope));
  const [start, setStart] = useState<{
    input: EnvironmentInput;
    inventory: AwsDiscovery;
    dedicatedNames: WizardDraft["desiredResources"];
  }>();
  const [failure, setFailure] = useState<unknown>();
  const [page, setPage] = useState(0);
  const [customerId, setCustomerId] = useState(scope);
  const [selection, setSelection] = useState<
    Pick<CloudConnection, "connectionId" | "accountId" | "roleArn"> | undefined
  >(() =>
    saved
      ? {
          ...saved,
          connectionId:
            saved.connectionId ||
            String(
              (draft?.configuration.extensions as Record<string, JsonValue>)
                ?.creationConnectionId || "",
            ),
        }
      : undefined,
  );
  const [region, setRegion] = useState(
    saved && awsRegions.includes(saved.region) ? saved.region : "",
  );
  const [name, setName] = useState(draft?.environmentName ?? "");
  const [type, setType] = useState(draft?.environmentType ?? "");
  const [checking, setChecking] = useState(false);

  // Share the workspace's active customer list. A scoped customer may be on a different page.
  const customers = useCustomers({
    page,
    pageSize: 100,
    status: "ACTIVE",
    sort: "name,asc",
  });
  const scoped = useCustomer(scope);
  const source = scope ? scoped : customers;
  const options = (
    scope
      ? scoped.data?.customerId === scope
        ? [scoped.data]
        : []
      : (customers.data?.items ?? [])
  ).filter((item) => item.status === "ACTIVE");
  const customer =
    !source.error && options.find((item) => item.customerId === customerId);
  const metadata = useMetadata();
  const supported =
    customer &&
    customer.cloudProviders.includes("AWS") &&
    metadata.data?.distributions.some(
      (item) =>
        item.cloudProvider === "AWS" &&
        item.kubernetesDistribution === distributions.AWS &&
        item.schemaVersions.includes("1.0"),
    );
  const eligible = Boolean(supported && !metadata.error);
  const accounts = useQuery({
    queryKey: ["customer-cloud-connections", customerId],
    queryFn: () => cloudConnections.list(customerId),
    enabled: eligible,
    refetchOnMount: "always",
  });
  const verified =
    eligible && !accounts.error
      ? (accounts.data ?? []).filter(
          (item) =>
            item.customerId === customerId &&
            item.status === "VERIFIED" &&
            item.cloudProvider === "AWS",
        )
      : [];
  const account = verified.find(
    (item) =>
      item.connectionId === selection?.connectionId &&
      item.accountId === selection.accountId &&
      item.roleArn === selection.roleArn,
  );
  const types = metadata.data?.environmentTypes ?? [];
  const ready = Boolean(
    account &&
    awsRegions.includes(region) &&
    name.trim() &&
    name.trim().length <= 150 &&
    types.includes(type),
  );
  const busy =
    source.isFetching || metadata.isFetching || accounts.isFetching || checking;
  const pages = customers.data?.pagination.totalPages ?? 0;

  function changeCustomer(id: string) {
    setStart(undefined);
    setPrevious(undefined);
    setCustomerId(id);
    setSelection(undefined);
    setRegion("");
    setName("");
    setType("");
    setFailure(undefined);
  }

  async function checkScope() {
    if (!account || !customer) return false;
    const [current, catalog, connections] = await Promise.all([
      scope ? scoped.refetch() : customers.refetch(),
      metadata.refetch(),
      accounts.refetch(),
    ]);
    if (!current.isSuccess || !catalog.isSuccess || !connections.isSuccess)
      return false;
    const list = "items" in current.data ? current.data.items : [current.data];
    return (
      list.some(
        (item) =>
          item.customerId === customerId &&
          item.status === "ACTIVE" &&
          item.cloudProviders.includes(account.cloudProvider),
      ) &&
      catalog.data.environmentTypes.includes(type) &&
      catalog.data.distributions.some(
        (item) =>
          item.cloudProvider === account.cloudProvider &&
          item.kubernetesDistribution ===
            distributions[account.cloudProvider] &&
          item.schemaVersions.includes("1.0"),
      ) &&
      connections.data.some(
        (item) =>
          item.customerId === customerId &&
          item.status === "VERIFIED" &&
          item.connectionId === account.connectionId &&
          item.accountId === account.accountId &&
          item.roleArn === account.roleArn,
      )
    );
  }

  async function discover() {
    if (!ready || busy || !account || !customer) return;
    setChecking(true);
    setFailure(undefined);
    try {
      if (!(await checkScope())) return;
      const { connectionId, accountId, roleArn, cloudProvider } = account;
      const inventory = await environments.discoverAws({
        customerId,
        connectionId,
        regions: [region],
        inventoryOnly: true,
      });
      verifyDiscoveryScope(inventory, customerId, accountId, roleArn, region);
      const prior = savedWizardDraft(previous, customerId);
      const restore =
        prior &&
        name.trim() === previousDetails.name &&
        type === previousDetails.type &&
        prior.accountId === accountId &&
        prior.roleArn === roleArn &&
        (!prior.connectionId || prior.connectionId === connectionId) &&
        prior.region === region;
      const intent: WizardDraft = {
        strategy: "EXISTING",
        desiredResources: {},
        ...(restore ? prior : {}),
        customerId,
        connectionId,
        accountId,
        roleArn,
        region,
      };
      const extensions = previous?.extensions as
        Record<string, JsonValue> | undefined;
      setStart({
        dedicatedNames: await environmentNames(
          customerId,
          accountId,
          region,
          name,
        ),
        inventory,
        input: {
          customerId,
          cloudProvider,
          kubernetesDistribution: distributions[cloudProvider],
          environmentName: name.trim(),
          environmentType: type,
          description: draft?.description ?? "",
          configurationSchemaVersion: "1.0",
          configuration: {
            account: { accountId },
            location: { region },
            ...(previous?.tags ? { tags: previous.tags } : {}),
            extensions: {
              creationWorkflow: "environment-v2",
              creationConnectionId: connectionId,
              wizardDraft: intent as unknown as JsonValue,
              ...((draft || savedDraft) &&
              restore &&
              extensions?.bootstrapRequest
                ? { bootstrapRequest: extensions.bootstrapRequest }
                : {}),
            },
          },
        },
      });
    } catch (error) {
      setFailure(error);
    } finally {
      setChecking(false);
    }
  }

  if (
    draft &&
    initialVersion !== draft.version &&
    savedDraft?.version !== draft.version
  )
    return (
      <p role="alert">
        This draft has changed.{" "}
        <Link href={"/environments/" + draft.environmentId}>
          Review the latest version
        </Link>{" "}
        before continuing.
      </p>
    );
  if (start && ready && customer)
    return (
      <EnvironmentForm
        environment={savedDraft ?? draft}
        guided={{
          ...start,
          customerName: customer.name,
          onSaved: setSavedDraft,
          checkScope,
          back: (configuration) => {
            setPreviousDetails({ name: name.trim(), type });
            setPrevious(configuration);
            setStart(undefined);
          },
        }}
      />
    );
  return (
    <div className="environment-workspace env-v2">
      <PageHeading
        title={draft ? "Continue environment setup" : "Create environment"}
        action={
          <Link
            className="button button-secondary"
            href="/environment-v2?drafts=1"
          >
            View drafts
          </Link>
        }
        description="Use a verified cloud account to set up a new environment."
      />
      <div className="env-v2-layout">
        <div className="panel env-v2-details">
          <form
            id="environment-details"
            onChange={() => {
              setStart(undefined);
              setFailure(undefined);
            }}
            onSubmit={(event) => {
              event.preventDefault();
              void discover();
            }}
          >
            <fieldset disabled={checking}>
              <legend>
                <Cloud size={18} aria-hidden="true" /> Cloud connection
              </legend>
              <div className="env-v2-fields">
                <label className="field env-v2-wide">
                  Customer
                  <select
                    required
                    value={customer ? customerId : ""}
                    disabled={
                      Boolean(scope || savedDraft) ||
                      source.isPending ||
                      Boolean(source.error)
                    }
                    onChange={(event) => changeCustomer(event.target.value)}
                  >
                    <option value="">
                      {source.isPending
                        ? "Loading customers…"
                        : "Select an active customer"}
                    </option>
                    {options.map((item) => (
                      <option key={item.customerId} value={item.customerId}>
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
                {scope && (
                  <p className="env-v2-wide muted">
                    {draft || savedDraft
                      ? "The customer on a saved draft cannot change."
                      : "This customer follows your workspace selection."}
                  </p>
                )}
                {!scope && pages > 1 && (
                  <div className="env-v2-wide env-v2-pages">
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={!page}
                      onClick={() => {
                        changeCustomer("");
                        setPage(page - 1);
                      }}
                    >
                      Previous customers
                    </Button>
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={page + 1 >= pages}
                      onClick={() => {
                        changeCustomer("");
                        setPage(page + 1);
                      }}
                    >
                      More customers
                    </Button>
                  </div>
                )}
                {source.isSuccess && !options.length && (
                  <p className="env-v2-wide" role="alert">
                    No active customer is available in this scope.
                  </p>
                )}
                {source.isSuccess &&
                  customerId &&
                  options.length > 0 &&
                  !customer && (
                    <p className="env-v2-wide" role="alert">
                      The selected customer is no longer available. Select an
                      active customer again.
                    </p>
                  )}
                {customer && metadata.isSuccess && !supported && (
                  <p className="env-v2-wide" role="alert">
                    AWS / EKS is unavailable for this customer. Select an active
                    customer with AWS enabled.
                  </p>
                )}
                <label className="field">
                  Connected cloud account
                  <select
                    required
                    value={account?.connectionId ?? ""}
                    disabled={!verified.length || accounts.isFetching}
                    onChange={(event) => {
                      const next = verified.find(
                        (item) => item.connectionId === event.target.value,
                      );
                      setSelection(next);
                      setRegion(
                        next && awsRegions.includes(next.defaultRegion)
                          ? next.defaultRegion
                          : "",
                      );
                    }}
                  >
                    <option value="">
                      {!customer
                        ? "Select a customer first"
                        : accounts.isFetching
                          ? "Loading accounts…"
                          : "Select a verified account"}
                    </option>
                    {verified.map((item) => (
                      <option key={item.connectionId} value={item.connectionId}>
                        {item.cloudProvider} · {item.accountId}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Region
                  <select
                    required
                    disabled={!account}
                    value={account ? region : ""}
                    onChange={(event) => setRegion(event.target.value)}
                  >
                    <option value="">
                      {account ? "Select a region" : "Select an account first"}
                    </option>
                    {account &&
                      awsRegions.map((item) => (
                        <option key={item}>{item}</option>
                      ))}
                  </select>
                </label>
                {account && (
                  <div className="env-v2-wide env-v2-verified">
                    <ProviderBadges codes={[account.cloudProvider]} compact />
                    {account.cloudProvider} /{" "}
                    {distributions[account.cloudProvider]}
                    <ShieldCheck size={16} aria-hidden="true" /> Verified
                    connection
                  </div>
                )}
                {eligible &&
                  accounts.isSuccess &&
                  !accounts.isFetching &&
                  !verified.length && (
                    <p className="env-v2-wide" role="alert">
                      No verified AWS account is available for this customer.
                      Ask the customer’s cloud administrator to confirm access
                      in{" "}
                      <Link
                        href={
                          "/cloud-accounts?customerId=" +
                          encodeURIComponent(customerId)
                        }
                      >
                        Cloud Accounts
                      </Link>
                      .
                    </p>
                  )}
                {selection && verified.length > 0 && !account && (
                  <p className="env-v2-wide" role="alert">
                    The selected connection changed. Select a verified account
                    again.
                  </p>
                )}
              </div>
            </fieldset>
            <fieldset disabled={checking || !eligible}>
              <legend>
                <Layers3 size={18} aria-hidden="true" /> Environment details
              </legend>
              <div className="env-v2-fields">
                <label className="field">
                  Environment name
                  <input
                    required
                    maxLength={150}
                    aria-invalid={Boolean(name && !name.trim())}
                    placeholder="Enter environment name"
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                  />
                  {name && !name.trim() && (
                    <span className="field-error">
                      The name cannot contain only spaces.
                    </span>
                  )}
                </label>
                <label className="field">
                  Environment type
                  <select
                    required
                    value={types.includes(type) ? type : ""}
                    disabled={!types.length || Boolean(metadata.error)}
                    onChange={(event) => setType(event.target.value)}
                  >
                    <option value="">
                      {metadata.isPending ? "Loading types…" : "Select a type"}
                    </option>
                    {types.map((item) => (
                      <option key={item}>{item}</option>
                    ))}
                  </select>
                </label>
                {metadata.isSuccess && !types.length && (
                  <p className="env-v2-wide" role="alert">
                    No environment types are available. Contact your platform
                    administrator.
                  </p>
                )}
                {type && !types.includes(type) && types.length > 0 && (
                  <p className="env-v2-wide" role="alert">
                    The selected environment type is no longer available. Select
                    another type.
                  </p>
                )}
              </div>
            </fieldset>
          </form>
          {[source, metadata, ...(eligible ? [accounts] : [])].map(
            (query, index) =>
              query.error && (
                <ErrorNotice
                  key={index}
                  error={query.error}
                  onRetry={() => {
                    setStart(undefined);
                    setFailure(undefined);
                    void query.refetch();
                  }}
                />
              ),
          )}
          {failure != null && <ErrorNotice error={failure} />}
          <footer>
            <p role="status" className="muted">
              <strong>1 of 4 · Environment details</strong>
              <br />
              {checking
                ? "Checking the selected account and region…"
                : "Next · Discover available resources in this account and region. This check makes no changes."}
            </p>
            <Button
              type="submit"
              form="environment-details"
              disabled={!ready || busy}
            >
              {checking ? "Discovering…" : "Discover resources"}
            </Button>
          </footer>
        </div>
        <aside className="panel env-v2-progress" aria-label="Environment setup">
          <h2>Setup steps</h2>
          <ol>
            {steps.map((step, index) => (
              <li key={step} aria-current={index === 0 ? "step" : undefined}>
                <span aria-hidden="true">{index + 1}</span>
                {step}
              </li>
            ))}
          </ol>
          <p className="muted">
            A Platform Architect reviews and activates the submitted
            environment.
          </p>
        </aside>
      </div>
    </div>
  );
}
