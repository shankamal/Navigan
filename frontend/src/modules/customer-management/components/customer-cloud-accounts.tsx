"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CloudCog,
  ShieldCheck,
  Plus,
  Download,
  CheckCircle2,
} from "lucide-react";
import { normalizeApiError } from "@/shared/api/client";
import { Button, ErrorNotice } from "@/shared/components/ui";
import {
  awsRegions,
  cloudConnections,
  type CloudConnection,
  type OffboardPlan,
} from "@/modules/environment-management/services/cloud-connections";
import { AccountPlanNotice } from "@/modules/environment-management/components/account-plan-notice";
import {
  accountPlanSchema,
  type AccountPlan,
} from "@/modules/environment-management/services/cloud-connections";
import "./customer-cloud-accounts.css";

export function CustomerCloudAccounts({
  customerId,
  canEngineer = true,
  canArchitect = false,
}: {
  customerId: string;
  canEngineer?: boolean;
  canArchitect?: boolean;
}) {
  const client = useQueryClient();
  const key = ["customer-cloud-connections", customerId];
  const accounts = useQuery({
    queryKey: [...key, "inventory"],
    queryFn: () => cloudConnections.inventory(customerId),
  });
  const [mode, setMode] = useState<"GUIDED" | "ADOPT">("GUIDED");
  const [adoptingPending, setAdoptingPending] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [open, setOpen] = useState(false);
  const [account, setAccount] = useState("");
  const [region, setRegion] = useState("ap-south-1");
  const [external, setExternal] = useState("");
  const [setup, setSetup] =
    useState<Awaited<ReturnType<typeof cloudConnections.create>>>();
  const [busy, setBusy] = useState(false);
  const [autoVerify, setAutoVerify] = useState<{
    id: string;
    deadline: number;
  }>();
  const verifying = useRef(false);
  const [linkPreparedAt, setLinkPreparedAt] = useState(0);
  const [planPrompt, setPlanPrompt] = useState<{
    customerId: string;
    accountId: string;
    plan: AccountPlan;
    proceed: () => void;
  }>();
  const [error, setError] = useState<unknown>();
  const [notice, setNotice] = useState("");
  const [offboardItem, setOffboardItem] = useState<CloudConnection>();
  const [offboardPlan, setOffboardPlan] = useState<OffboardPlan>();
  const [offboardReason, setOffboardReason] = useState("");
  const [revoked, setRevoked] = useState(false);
  const openOffboard = (item: CloudConnection) => {
    reset();
    setOffboardItem(item);
    setOffboardPlan(item.offboarding?.plan);
    setOffboardReason("");
    setRevoked(false);
    if (item.status === "VERIFIED") void runOffboard(item, "PREVIEW");
  };
  async function runOffboard(
    item: CloudConnection,
    action: "PREVIEW" | "REQUEST" | "APPROVE" | "REJECT" | "COMPLETE",
  ) {
    setBusy(true);
    setError(undefined);
    setNotice("");
    try {
      const result = await cloudConnections.offboard(
        customerId,
        item.connectionId,
        {
          action,
          ...(["REQUEST", "APPROVE"].includes(action)
            ? { planDigest: offboardPlan?.digest }
            : {}),
          ...(["REQUEST", "REJECT", "COMPLETE"].includes(action)
            ? { reason: offboardReason.trim() }
            : {}),
          ...(action === "COMPLETE" ? { revocationConfirmed: revoked } : {}),
        },
      );
      if (action === "PREVIEW") setOffboardPlan(result.plan);
      else {
        setOffboardItem(undefined);
        setOffboardPlan(undefined);
        setNotice(
          action === "APPROVE"
            ? "Management relationships relinquished. Customer resources were preserved. Confirm customer access revocation to complete."
            : action === "COMPLETE"
              ? "Cloud account offboarded."
              : action === "REQUEST"
                ? "Offboarding request submitted for independent approval."
                : "Offboarding request rejected; connection remains active.",
        );
        await client.invalidateQueries({ queryKey: key });
      }
    } catch (failure) {
      setError(normalizeApiError(failure));
    } finally {
      setBusy(false);
    }
  }
  const reset = () => {
    setAutoVerify(undefined);
    setPlanPrompt(undefined);
    setSetup(undefined);
    setExternal("");
    setAccount("");
    setError(undefined);
    setNotice("");
    setOpen(false);
    setMode("GUIDED");
    setAdoptingPending(false);
    setReconnecting(false);
    setRegion("ap-south-1");
  };
  async function register(
    accountId = account,
    selectedRegion = region,
    selectedMode = mode,
    acknowledged = false,
    externalId = external,
  ) {
    setBusy(true);
    setError(undefined);
    setNotice("");
    setSetup(undefined);
    setAutoVerify(undefined);
    try {
      const result = await cloudConnections.create({
        customerId,
        accountId,
        region: selectedRegion,
        mode: selectedMode,
        ...(selectedMode === "ADOPT" ? { externalId } : {}),
        ...(acknowledged ? { acknowledgeFreePlan: true } : {}),
      });
      setSetup(result.setup ? result : undefined);
      setLinkPreparedAt(Date.now());
      if (result.status === "VERIFIED") {
        reset();
        setNotice("AWS account verified and available to new environments.");
      }
      await client.invalidateQueries({ queryKey: key });
    } catch (failure) {
      const error = normalizeApiError(failure);
      const plan =
        error.code === "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED"
          ? accountPlanSchema.safeParse(error.details?.accountPlan)
          : undefined;
      if (
        error.code === "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED" &&
        plan?.success
      ) {
        setPlanPrompt({
          customerId,
          accountId,
          plan: plan.data,
          proceed: () =>
            void register(
              accountId,
              selectedRegion,
              selectedMode,
              true,
              externalId,
            ),
        });
      } else if (error.code === "REONBOARDING_GUIDED_REQUIRED") {
        setMode("GUIDED");
        setAdoptingPending(false);
        setReconnecting(true);
        setNotice(
          "This account needs fresh customer authorization. Prepare guided setup to continue.",
        );
      } else {
        setError(error);
      }
    } finally {
      setExternal("");
      setBusy(false);
    }
  }
  async function verify(id: string, acknowledged = false, automatic = false) {
    if (verifying.current) return;
    verifying.current = true;
    if (!automatic) setAutoVerify(undefined);
    setBusy(true);
    setError(undefined);
    setNotice("");
    try {
      await (acknowledged
        ? cloudConnections.verify(customerId, id, true)
        : cloudConnections.verify(customerId, id));
      reset();
      setNotice(
        "AWS account verified. You can reuse it in any authorized environment.",
      );
      await client.invalidateQueries({ queryKey: key });
    } catch (failure) {
      const error = normalizeApiError(failure);
      const plan =
        error.code === "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED"
          ? accountPlanSchema.safeParse(error.details?.accountPlan)
          : undefined;
      if (automatic && error.code === "CLOUD_CONNECTION_NOT_AUTHORIZED") {
        return; // AWS stack creation is still pending; retry within the bounded window.
      }
      setAutoVerify(undefined);
      if (
        error.code === "FREE_PLAN_ACKNOWLEDGEMENT_REQUIRED" &&
        plan?.success
      ) {
        const accountId =
          accounts.data?.items.find((item) => item.connectionId === id)
            ?.accountId ?? account;
        setPlanPrompt({
          customerId,
          accountId,
          plan: plan.data,
          proceed: () => void verify(id, true),
        });
      } else setError(error);
    } finally {
      verifying.current = false;
      setBusy(false);
    }
  }

  const checkAuthorization = useEffectEvent((id: string) => {
    if (!busy && open && canEngineer && setup?.connectionId === id) {
      void verify(id, false, true);
    }
  });
  useEffect(() => {
    if (!autoVerify || !open || setup?.connectionId !== autoVerify.id) return;
    const timer = window.setInterval(() => {
      if (Date.now() >= autoVerify.deadline) {
        setAutoVerify(undefined);
        setNotice(
          "Automatic checking paused. After AWS creates the role, select Verify connection.",
        );
        return;
      }
      checkAuthorization(autoVerify.id);
    }, 15000);
    return () => window.clearInterval(timer);
  }, [autoVerify, open, setup?.connectionId, customerId]);

  function beginAuthorizationCheck() {
    if (setup) {
      setError(undefined);
      setNotice("");
      setAutoVerify({
        id: setup.connectionId,
        deadline: Date.now() + 5 * 60 * 1000,
      });
    }
  }

  function downloadAuthorizationTemplate() {
    const data = setup?.setup?.authorization?.template;
    if (!data) return;
    const url = URL.createObjectURL(
      new Blob([data], { type: "application/json" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = "navigan-discovery-role.json";
    a.click();
    URL.revokeObjectURL(url);
    beginAuthorizationCheck();
  }

  function validAuthorizationLink() {
    const expiry = setup?.setup?.authorization?.expiresInSeconds ?? 0;
    if (!expiry || Date.now() >= linkPreparedAt + expiry * 1000 - 15000) {
      setNotice(
        "Authorization link expired. Select Refresh authorization link or use the template.",
      );
      return false;
    }
    return true;
  }
  function launchAuthorization(event: React.MouseEvent<HTMLAnchorElement>) {
    if (!validAuthorizationLink()) {
      event.preventDefault();
      return;
    }
    beginAuthorizationCheck();
  }

  async function copyAuthorizationLink() {
    if (!awsLaunchUrl || !validAuthorizationLink()) return;
    try {
      await navigator.clipboard.writeText(awsLaunchUrl);
      beginAuthorizationCheck();
      setNotice(
        "Authorization link copied. Share privately with the customer AWS administrator.",
      );
    } catch {
      setNotice(
        "Unable to copy the link. Open it directly or use the template.",
      );
    }
  }

  function downloadSetup() {
    if (!setup?.setup) return;
    const data = {
      customer_id: customerId,
      customer_account_id: setup.accountId,
      region: setup.defaultRegion,
      discovery_external_id: setup.setup.discoveryExternalId,
      navigan_discovery_principal_arn: setup.setup.naviganDiscoveryPrincipalArn,
      navigan_validation_role_arn: setup.setup.naviganDiscoveryPrincipalArn,
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(data, null, 2) + "\n"], {
        type: "application/json",
      }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = "navigan-discovery-inputs.json";
    a.click();
    URL.revokeObjectURL(url);
  }
  const authorization = setup?.setup?.authorization;
  let awsLaunchUrl: string | undefined;
  if (authorization?.launchUrl && setup) {
    try {
      const url = new URL(authorization.launchUrl);
      if (
        url.origin ===
          `https://${setup.defaultRegion}.console.aws.amazon.com` &&
        url.pathname === "/cloudformation/home" &&
        url.hash.startsWith("#/stacks/quickcreate?") &&
        !url.username &&
        !url.password
      )
        awsLaunchUrl = authorization.launchUrl;
    } catch {
      /* Use the browser template upload instead. */
    }
  }
  if (planPrompt && planPrompt.customerId === customerId) {
    return (
      <section
        className="panel form-section customer-cloud-accounts"
        role="region"
        aria-label="AWS Free Plan acknowledgement"
      >
        <h2>Confirm AWS Free Plan restrictions</h2>
        <p>AWS account {planPrompt.accountId}</p>
        <AccountPlanNotice plan={planPrompt.plan} />
        <p>
          Only eligible resources can be used. Continuing does not upgrade the
          AWS account or authorize infrastructure creation.
        </p>
        <div className="form-actions">
          <Button variant="secondary" disabled={busy} onClick={reset}>
            Cancel
          </Button>
          <Button
            disabled={busy}
            onClick={() => {
              const proceed = planPrompt.proceed;
              setPlanPrompt(undefined);
              proceed();
            }}
          >
            Acknowledge and continue
          </Button>
        </div>
      </section>
    );
  }
  return (
    <section className="panel form-section customer-cloud-accounts">
      <header className="cloud-accounts-header">
        <div>
          <h2>AWS accounts</h2>
        </div>
        {canEngineer && (
          <Button
            type="button"
            disabled={busy}
            onClick={() => {
              reset();
              setOffboardItem(undefined);
              setOpen(true);
            }}
          >
            <Plus size={17} /> Connect AWS account
          </Button>
        )}
      </header>
      <div className="cloud-accounts-trust">
        <ShieldCheck size={16} /> Customer-authorized IAM roles · Temporary AWS
        STS sessions
      </div>
      {notice && (
        <div className="notice" role="status">
          <CheckCircle2 size={18} />
          {notice}
        </div>
      )}
      {accounts.error && (
        <ErrorNotice
          error={accounts.error}
          onRetry={() => void accounts.refetch()}
        />
      )}
      {error ? <ErrorNotice error={error} /> : null}
      {accounts.isPending ? (
        <p role="status">Loading accounts…</p>
      ) : !accounts.error &&
        !accounts.data?.items.length &&
        !accounts.data?.legacyCandidates.length ? (
        <div className="cloud-accounts-empty">
          <CloudCog size={32} />
          <h3>No cloud accounts connected</h3>
          <p>
            Register an AWS account or adopt an existing authorized discovery
            role.
          </p>
        </div>
      ) : (
        <div className="cloud-accounts-list">
          {accounts.data?.legacyCandidates.map((item) => (
            <article key={item.accountId} className="cloud-account-row">
              <img
                src="/logos/amazonwebservices.svg"
                alt="AWS"
                width={38}
                height={30}
              />
              <div>
                <strong>{item.accountId}</strong>
                <small>
                  {item.regions.join(", ")} · {item.environmentCount} approved
                  environment{item.environmentCount === 1 ? "" : "s"}
                </small>
              </div>
              <span className="cloud-account-status">
                Existing · verification required
              </span>
              <div className="cloud-account-row-actions">
                {canEngineer && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => {
                      reset();
                      setOffboardItem(undefined);
                      setAccount(item.accountId);
                      setRegion(item.defaultRegion);
                      setMode("ADOPT");
                      setOpen(true);
                    }}
                  >
                    Verify existing connection
                  </Button>
                )}
              </div>
            </article>
          ))}
          {accounts.data?.items.map((item) => (
            <article key={item.connectionId} className="cloud-account-row">
              <div>
                <img
                  src="/logos/amazonwebservices.svg"
                  alt="AWS"
                  width={38}
                  height={30}
                />
              </div>
              <div>
                <strong>{item.accountId}</strong>
                <small>Default region: {item.defaultRegion}</small>
                {item.status === "VERIFIED" && (
                  <AccountPlanNotice plan={item.accountPlan} compact />
                )}
              </div>
              <span
                className={
                  item.status === "VERIFIED"
                    ? "cloud-account-status verified"
                    : "cloud-account-status"
                }
              >
                {
                  {
                    VERIFIED: "Connected",
                    PENDING: "Awaiting authorization",
                    OFFBOARD_REQUESTED: "Offboarding requested",
                    OFFBOARDING: "Awaiting access revocation",
                    OFFBOARDED: "Offboarded",
                  }[item.status]
                }
              </span>
              <div className="cloud-account-row-actions">
                {canEngineer && item.status === "PENDING" && (
                  <>
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => {
                        reset();
                        setOffboardItem(undefined);
                        setOpen(true);
                        setAccount(item.accountId);
                        setRegion(item.defaultRegion);
                        void register(
                          item.accountId,
                          item.defaultRegion,
                          "GUIDED",
                        );
                      }}
                    >
                      Resume setup
                    </Button>
                    {!item.reonboarding && (
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={busy}
                        onClick={() => {
                          reset();
                          setOffboardItem(undefined);
                          setAccount(item.accountId);
                          setRegion(item.defaultRegion);
                          setMode("ADOPT");
                          setAdoptingPending(true);
                          setOpen(true);
                        }}
                      >
                        Adopt existing connection
                      </Button>
                    )}
                  </>
                )}
                {canEngineer &&
                  ["PENDING", "VERIFIED"].includes(item.status) && (
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => void verify(item.connectionId)}
                    >
                      {item.status === "VERIFIED"
                        ? "Recheck access"
                        : "Verify connection"}
                    </Button>
                  )}
                {canEngineer &&
                  item.status === "OFFBOARDED" &&
                  !accounts.data?.items.some(
                    (other) =>
                      other.accountId === item.accountId &&
                      other.status !== "OFFBOARDED",
                  ) &&
                  accounts.data?.items.find(
                    (other) =>
                      other.accountId === item.accountId &&
                      other.status === "OFFBOARDED",
                  )?.connectionId === item.connectionId && (
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => {
                        reset();
                        setOffboardItem(undefined);
                        setAccount(item.accountId);
                        setRegion(item.defaultRegion);
                        setReconnecting(true);
                        setOpen(true);
                      }}
                    >
                      Reconnect AWS account
                    </Button>
                  )}
                {((canEngineer && item.status === "VERIFIED") ||
                  (canArchitect &&
                    ["OFFBOARD_REQUESTED", "OFFBOARDING"].includes(
                      item.status,
                    )) ||
                  item.status === "OFFBOARDED") && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => openOffboard(item)}
                  >
                    {item.status === "VERIFIED"
                      ? "Offboard account"
                      : item.status === "OFFBOARDED"
                        ? "View offboarding"
                        : "Review offboarding"}
                  </Button>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
      {offboardItem && (
        <div className="cloud-account-setup cloud-offboard-panel">
          <div className="cloud-accounts-header">
            <div>
              <h3>Offboard AWS account</h3>
              <p>
                {offboardItem.accountId} · {offboardItem.defaultRegion}
              </p>
            </div>
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => setOffboardItem(undefined)}
            >
              Close
            </Button>
          </div>
          <div className="cloud-accounts-trust">
            <ShieldCheck size={19} /> Preserve EKS clusters, worker nodes,
            workloads, network and Terraform state. Relinquish Navigan
            management only.
          </div>
          {offboardPlan && (
            <>
              <div className="cloud-offboard-totals">
                <strong>{offboardPlan.environments.length} environments</strong>
                <strong>{offboardPlan.clusters.length} clusters</strong>
                <strong>{offboardPlan.blockers.length} blockers</strong>
              </div>
              <div className="cloud-offboard-inventory">
                {offboardPlan.environments.map((e) => (
                  <div key={e.id}>
                    <span>{e.name}</span>
                    <small>Environment · {e.status}</small>
                  </div>
                ))}
                {offboardPlan.clusters.map((k) => (
                  <div key={k.id}>
                    <span>{k.name}</span>
                    <small>Cluster · {k.status}</small>
                  </div>
                ))}
              </div>
              {!!offboardPlan.blockers.length && (
                <div role="alert">
                  <strong>Resolve before offboarding</strong>
                  <ul>
                    {offboardPlan.blockers.map((b) => (
                      <li key={b}>{b}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
          {offboardItem.offboarding?.reason && (
            <p>Request reason: {offboardItem.offboarding.reason}</p>
          )}
          {offboardItem.status === "VERIFIED" && (
            <>
              <label className="field">
                Reason for offboarding
                <textarea
                  value={offboardReason}
                  onChange={(e) => setOffboardReason(e.target.value)}
                  maxLength={500}
                />
              </label>
              <Button
                type="button"
                disabled={
                  busy ||
                  !offboardPlan ||
                  !!offboardPlan.blockers.length ||
                  offboardReason.trim().length < 3
                }
                onClick={() => void runOffboard(offboardItem, "REQUEST")}
              >
                Request offboarding
              </Button>
            </>
          )}
          {offboardItem.status === "OFFBOARD_REQUESTED" && canArchitect && (
            <>
              <p>
                Approval archives cluster management relationships and
                deactivates the listed environments. Existing platform
                components and infrastructure remain in the customer account.
              </p>
              <div className="cloud-account-row-actions">
                <Button
                  type="button"
                  disabled={
                    busy || !offboardPlan || !!offboardPlan.blockers.length
                  }
                  onClick={() => void runOffboard(offboardItem, "APPROVE")}
                >
                  Approve and relinquish management
                </Button>
                <label className="field">
                  Rejection reason
                  <textarea
                    value={offboardReason}
                    maxLength={500}
                    onChange={(e) => setOffboardReason(e.target.value)}
                  />
                </label>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={busy || offboardReason.trim().length < 3}
                  onClick={() => void runOffboard(offboardItem, "REJECT")}
                >
                  Reject request
                </Button>
              </div>
            </>
          )}
          {offboardItem.status === "OFFBOARDING" && canArchitect && (
            <>
              <h4>Confirm customer administrator handover</h4>
              {offboardPlan?.revocation && (
                <div className="cloud-offboard-inventory">
                  <div>
                    <small>Discovery role</small>
                    <span>{offboardPlan.revocation.discoveryRoleArn}</span>
                  </div>
                  {offboardPlan.revocation.provisioningRoleArns.map((arn) => (
                    <div key={arn}>
                      <small>Provisioning role</small>
                      <span>{arn}</span>
                    </div>
                  ))}
                  <div>
                    <small>Known regions</small>
                    <span>{offboardPlan.revocation.regions.join(", ")}</span>
                  </div>
                </div>
              )}
              <p>
                Customer administrator must review and revoke Navigan-specific
                discovery, provisioning, installer and cluster access, remove or
                disable the Navigan connector, revoke remaining sessions and
                repository grants, and take control of Terraform state and
                GitOps management. Do not remove shared customer resources or
                workloads. Navigan checks discovery role denial; other access
                removal requires administrator evidence.
              </p>
              <label className="field">
                Revocation and handover evidence reference
                <textarea
                  value={offboardReason}
                  maxLength={500}
                  onChange={(e) => setOffboardReason(e.target.value)}
                />
              </label>
              <label className="cloud-offboard-confirm">
                <input
                  type="checkbox"
                  checked={revoked}
                  onChange={(e) => setRevoked(e.target.checked)}
                />{" "}
                Customer administrator has confirmed handover and revocation of
                all Navigan management access and sessions.
              </label>
              <Button
                type="button"
                disabled={busy || !revoked || offboardReason.trim().length < 3}
                onClick={() => void runOffboard(offboardItem, "COMPLETE")}
              >
                Verify and complete offboarding
              </Button>
            </>
          )}
          {offboardItem.status === "OFFBOARDED" && (
            <p>
              Management has been relinquished. Historical records are retained.
              Customer infrastructure remains customer-owned.
            </p>
          )}
        </div>
      )}
      {open && (
        <div className="cloud-account-setup">
          <div className="cloud-accounts-header">
            <h3>
              {setup?.setup
                ? "Authorize discovery access"
                : reconnecting
                  ? "Reconnect AWS account"
                  : adoptingPending
                    ? "Adopt existing connection"
                    : "Connect AWS account"}
            </h3>
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={reset}
            >
              Close
            </Button>
          </div>
          {setup?.setup ? (
            <>
              {setup.reonboarding && (
                <p role="status">
                  A fresh account connection is required. Previous management
                  records remain archived. Ask the customer AWS administrator to
                  authorize the new discovery External ID and remove all
                  previous Navigan discovery grants before verifying.
                </p>
              )}
              {authorization ? (
                <>
                  <p>
                    Ask the customer AWS administrator to complete authorization
                    in the AWS console. No CLI, scripts or access keys are
                    needed.
                  </p>
                  <ol className="cloud-setup-steps">
                    <li>
                      Sign in to AWS account <strong>{setup.accountId}</strong>{" "}
                      and select <strong>{setup.defaultRegion}</strong>.
                    </li>
                    <li>
                      Open AWS CloudFormation using the authorization link or
                      browser-uploaded template. Review the read-only discovery
                      role, acknowledge the IAM capability and choose Create
                      stack.
                    </li>
                    <li>
                      Wait for CREATE_COMPLETE, then return here. Navigan checks
                      the connection automatically.
                    </li>
                  </ol>
                  {awsLaunchUrl && (
                    <div className="cloud-account-row-actions">
                      <a
                        className="button button-primary"
                        href={awsLaunchUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        onClick={launchAuthorization}
                      >
                        Authorize in AWS Console
                      </a>
                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => void copyAuthorizationLink()}
                      >
                        Copy authorization link
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={busy}
                        onClick={() =>
                          void register(
                            setup.accountId,
                            setup.defaultRegion,
                            "GUIDED",
                          )
                        }
                      >
                        Refresh authorization link
                      </Button>
                    </div>
                  )}
                  {awsLaunchUrl ? (
                    <p className="muted">
                      Link expires in 10 minutes. Share only with the authorized
                      customer administrator.
                    </p>
                  ) : (
                    <p>
                      Quick launch is unavailable. Use the browser template
                      below to authorize without a terminal.
                    </p>
                  )}
                  {autoVerify && (
                    <p role="status">
                      Waiting for AWS authorization… Navigan checks every 15
                      seconds.
                    </p>
                  )}
                  <p className="muted">
                    Discovery only. No cluster, network or provisioning access
                    is created. Continue to Environments after verification.
                  </p>
                  <details open={!awsLaunchUrl}>
                    <summary>Use a browser-uploaded template instead</summary>
                    <p>
                      Download the private template, open CloudFormation in the
                      specified account and region, choose Create stack → With
                      new resources → Upload a template file, upload it, and
                      enter stack name <code>{authorization.stackName}</code>.
                      Review and create the stack.
                    </p>
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={downloadAuthorizationTemplate}
                    >
                      <Download size={16} /> Download discovery template
                    </Button>{" "}
                    <a
                      href={`https://${setup.defaultRegion}.console.aws.amazon.com/cloudformation/home?region=${setup.defaultRegion}#/stacks`}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      Open AWS CloudFormation
                    </a>
                  </details>
                  <p>
                    <a
                      href="/downloads/navigan-aws-discovery-setup.md"
                      download
                    >
                      Download simple customer instructions
                    </a>
                  </p>
                </>
              ) : (
                <p>
                  Download the guided setup and discovery inputs below, or
                  resume setup after the new authorization flow is available.
                </p>
              )}
              <details open={!authorization}>
                <summary>Enterprise customer-managed Terraform setup</summary>
                <p>
                  Use the existing guided package and separate discovery inputs.
                  Review the exact plan before applying. Do not create the same
                  role with both CloudFormation and Terraform or replace
                  existing Terraform state. Provisioning uses a separate
                  External ID.
                </p>
                <p className="muted">
                  Expected customer role: <code>{setup.roleArn}</code>.
                </p>
                <div className="cloud-account-row-actions">
                  <a
                    className="button button-secondary"
                    href="/downloads/navigan-aws-account-setup-v1.0.2.zip"
                  >
                    <Download size={16} /> Guided AWS setup
                  </a>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={downloadSetup}
                  >
                    <Download size={16} /> Discovery inputs
                  </Button>
                </div>
              </details>
              <div className="cloud-account-row-actions">
                <Button
                  type="button"
                  disabled={busy}
                  onClick={() => void verify(setup.connectionId)}
                >
                  Verify connection
                </Button>
              </div>
            </>
          ) : (
            <>
              {reconnecting && (
                <p>
                  Reconnect with new customer-authorized discovery access.
                  Historical records and archived resources remain unchanged.
                </p>
              )}
              {!adoptingPending && !reconnecting && (
                <div className="cloud-mode-options">
                  <button
                    type="button"
                    aria-pressed={mode === "GUIDED"}
                    disabled={busy}
                    onClick={() => {
                      setMode("GUIDED");
                      setExternal("");
                    }}
                  >
                    <strong>New AWS connection</strong>
                    <small>
                      Authorize read-only discovery in the AWS console.
                    </small>
                  </button>
                  <button
                    type="button"
                    aria-pressed={mode === "ADOPT"}
                    disabled={busy}
                    onClick={() => setMode("ADOPT")}
                  >
                    <strong>Adopt existing connection</strong>
                    <small>
                      Verify the existing Navigan discovery role using its
                      original authorized External ID.
                    </small>
                  </button>
                </div>
              )}
              <div className="environment-identity-grid">
                <label className="field">
                  AWS account ID
                  <input
                    inputMode="numeric"
                    maxLength={12}
                    value={account}
                    onChange={(e) => setAccount(e.target.value)}
                    disabled={busy || adoptingPending || reconnecting}
                    placeholder="12-digit AWS account ID"
                  />
                </label>
                <label className="field">
                  Default region
                  <select
                    value={region}
                    disabled={busy || adoptingPending}
                    onChange={(e) => setRegion(e.target.value)}
                  >
                    {Array.from(new Set([...awsRegions, region])).map(
                      (value) => (
                        <option key={value}>{value}</option>
                      ),
                    )}
                  </select>
                </label>
                {mode === "ADOPT" && (
                  <label className="field discovery-wide-field">
                    Authorized discovery External ID
                    <input
                      type="password"
                      autoComplete="new-password"
                      maxLength={1224}
                      value={external}
                      onChange={(e) => setExternal(e.target.value)}
                      disabled={busy}
                    />
                    <small>
                      {adoptingPending
                        ? "Use the original External ID authorized in the existing discovery role, not the pending setup download or the provisioning External ID. No customer AWS resources will be changed."
                        : "Obtain privately from the existing customer-authorized discovery setup. Never use the provisioning External ID."}
                    </small>
                  </label>
                )}
              </div>
              <Button
                type="button"
                className="cloud-setup-submit"
                disabled={
                  busy ||
                  !/^[0-9]{12}$/.test(account) ||
                  (mode === "ADOPT" && external.length < 2)
                }
                onClick={() => void register()}
              >
                {busy
                  ? "Checking…"
                  : mode === "GUIDED"
                    ? "Prepare customer setup"
                    : "Verify and connect"}
              </Button>
            </>
          )}
        </div>
      )}
    </section>
  );
}
