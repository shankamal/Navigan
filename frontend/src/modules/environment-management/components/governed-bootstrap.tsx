"use client";

import { useState, useEffect, useRef, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { ApiError, apiClient, parseResponse } from "@/shared/api/client";
import { Button, ErrorNotice } from "@/shared/components/ui";
import { ChevronDown, Download, ExternalLink } from "lucide-react";

const planningWindow = z.object({
  startBefore: z.string().datetime({ offset: true }),
  expiresAt: z.string().datetime({ offset: true }),
});
const executionSchema = z.object({
  planningWindow: planningWindow.optional(),
  enabled: z.boolean(),
  dedicatedEnvironment: z.string().optional(),
  dedicatedApply: z.boolean().optional(),
  status: z.string(),
  version: z.number().int().optional(),
  requestVersion: z.number().int().optional(),
  planGeneration: z.number().int().positive().optional(),
  blocker: z.string().nullable().optional(),
  freshPlanReview: z
    .object({
      status: z.enum([
        "AVAILABLE",
        "FRESH_PLAN_REQUESTED",
        "FRESH_PLAN_DECLINED",
      ]),
      reviewId: z.string().regex(/^\d+$/),
      canRequest: z.boolean(),
    })
    .optional(),
  ownership: z
    .object({
      previousOwnership: z.boolean(),
      recordedDiscoveryRevocation: z.boolean(),
      priorBootstrapRecord: z.boolean(),
      stateRetirementVerified: z.boolean(),
      registeredEvidenceSha256: z.string().optional(),
      receiptSha256: z.string().optional(),
      kmsKeyArn: z.string().optional(),
      custodianActor: z.string().optional(),
      status: z.enum(["NOT_REQUESTED", "AWAITING_REVIEW", "REVIEW_RECORDED"]),
      reviewId: z.string().optional(),
      actor: z.string().optional(),
      evidenceReference: z.string().optional(),
      outcome: z.string().nullable().optional(),
    })
    .optional(),
  certificate: z
    .object({
      sha256: z.string(),
      planSha256: z.string(),
      resourceCount: z.number(),
      expiresAt: z.string(),
      planActor: z.string(),
      resources: z
        .array(
          z.object({
            address: z.string(),
            name: z.string(),
            action: z.literal("create"),
          }),
        )
        .optional(),
    })
    .optional(),
});

const authorizationSchema = z.object({
  phase: z.enum(["PLAN", "APPLY"]),
  accountId: z.string(),
  region: z.string(),
  stackName: z.string(),
  template: z.string(),
  templateSha256: z.string(),
  launchUrl: z.string().url().optional(),
  launchStatus: z
    .enum([
      "READY",
      "EXTENDED_URL",
      "PUBLISH_FAILED",
      "VERIFICATION_FAILED",
      "SIGNING_FAILED",
      "URL_TOO_LONG",
    ])
    .optional(),
  expiresInSeconds: z.number().int().positive().optional(),
  planningWindow: planningWindow.optional(),
  stackUpdateRequired: z.boolean().optional(),
});

type Authorization = z.infer<typeof authorizationSchema>;
type Execution = z.infer<typeof executionSchema>;

const launchErrors = {
  PUBLISH_FAILED: "Navigan could not store the private template.",
  VERIFICATION_FAILED: "Navigan could not verify the stored template.",
  SIGNING_FAILED: "Navigan could not sign the private AWS link.",
  URL_TOO_LONG: "The private link exceeds the AWS template URL limit.",
};

// Keep the SDK signature intact. Only offer a dedicated link for
// this account, stack, template digest and a single immutable S3 version.
function verifiedDedicatedLink(auth: Authorization, url: URL) {
  const prefix = "#/stacks/create/review?";
  if (url.search !== "?region=" + auth.region || !url.hash.startsWith(prefix))
    return false;
  const params = new URLSearchParams(url.hash.slice(prefix.length));
  const inner = params.get("templateURL");
  if (
    params.size !== 2 ||
    params.get("stackName") !== auth.stackName ||
    !inner ||
    inner.length > 5120 ||
    !inner.startsWith("https://") ||
    inner.length > 1024 !== (auth.launchStatus === "EXTENDED_URL") ||
    auth.expiresInSeconds !== 600
  )
    return false;
  let source: URL;
  try {
    source = new URL(inner);
  } catch {
    return false;
  }
  const query = source.searchParams;
  const path = source.pathname.split("/");
  return (
    !source.username &&
    !source.password &&
    !source.port &&
    !source.hash &&
    /^[a-z0-9-]+\.s3(?:\.[a-z0-9-]+)?\.amazonaws\.com$/.test(source.hostname) &&
    path.length === 7 &&
    path[1] === "bootstrap" &&
    path[2] === "authorization" &&
    path[3] === auth.accountId &&
    /^BBL-[a-f0-9]{32}$/.test(path[4]) &&
    path[5] === auth.phase.toLowerCase() &&
    path[6] === auth.templateSha256 + ".json" &&
    /^[a-f0-9]{64}$/.test(auth.templateSha256) &&
    new Set(query.keys()).size === query.size &&
    !!query.get("versionId") &&
    query.get("versionId") !== "null" &&
    query.get("X-Amz-Algorithm") === "AWS4-HMAC-SHA256" &&
    query.get("X-Amz-Expires") === String(auth.expiresInSeconds) &&
    !!query.get("X-Amz-Signature")
  );
}

function launchMessage(auth: Authorization) {
  const code = auth.launchStatus;
  if (code && code !== "READY" && code !== "EXTENDED_URL")
    return launchErrors[code];
  return auth.launchUrl
    ? "Navigan could not verify the AWS link for this request."
    : "Navigan did not receive a private AWS link.";
}

type Action = { action: string; version: number; [key: string]: unknown };

// Re-render at an existing server deadline, including when a background tab returns.
function useReached(at?: number) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!at || at <= Date.now()) return;
    const update = () => tick((n) => n + 1);
    const delay = at - Date.now();
    const timer =
      delay <= 2147483647 ? window.setTimeout(update, delay) : undefined;
    window.addEventListener("focus", update);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", update);
    };
  }, [at]);
  return at !== undefined && (!Number.isFinite(at) || Date.now() >= at);
}

function localTime(value: string) {
  return new Date(value).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    timeZoneName: "short",
  });
}

export function GovernedBootstrap({
  requestId,
  mode,
  accountId,
  region,
  kmsKeys = [],
  dedicatedEnvironment,
  requester,
  reviewer,
  fallback,
  onVerified,
  onProgress,
}: {
  requestId: string;
  mode: "engineer" | "architect";
  accountId: string;
  region: string;
  kmsKeys?: { keyArn?: string; aliasName?: string }[];
  dedicatedEnvironment?: string | null;
  requester?: string;
  reviewer?: string;
  fallback?: ReactNode;
  onVerified?: () => void;
  onProgress?: (value: { id: string; status: string }) => void;
}) {
  const base = `/environments/bootstrap-remediations/${requestId}/execution`;
  const cache = useQueryClient();
  const query = useQuery({
    queryKey: ["governed-bootstrap", requestId],
    queryFn: async () =>
      parseResponse(executionSchema, (await apiClient.get(base)).data),
    retry: false,
    refetchInterval: (current) =>
      mode === "engineer" &&
      current.state.data?.status === "PLAN_READY" &&
      current.state.data.dedicatedApply &&
      Date.parse(current.state.data.certificate?.expiresAt ?? "") > Date.now()
        ? 15000
        : false,
  });
  const [key, setKey] = useState("");
  const [issued, setAuthorization] = useState<
    Authorization & {
      request: string;
      version: number;
      linkUntil?: number;
      attempt: number;
    }
  >();
  const authorization =
    issued &&
    issued.request === requestId &&
    issued.version === query.data?.version &&
    issued.accountId === accountId &&
    issued.region === region
      ? issued
      : undefined;
  const [copyNotice, setCopyNotice] = useState("");
  const linkEnded = useReached(authorization?.linkUntil);
  const windowInfo =
    dedicatedEnvironment &&
    ["AWAITING_PLAN_AUTHORIZATION", "READY_TO_PLAN"].includes(
      query.data?.status ?? "",
    )
      ? (query.data?.planningWindow ?? authorization?.planningWindow)
      : undefined;
  const tooLate = useReached(windowInfo && Date.parse(windowInfo.startBefore));
  const grantEnded = useReached(windowInfo && Date.parse(windowInfo.expiresAt));
  const [confirmed, setConfirmed] = useState(false);
  const [applyConsent, setApplyConsent] = useState("");
  const [reason, setReason] = useState("");
  const [reference, setReference] = useState("");
  const [ownershipOutcome, setOwnershipOutcome] = useState(
    "STATE_RETIREMENT_EVIDENCE_REQUIRED",
  );
  const mutation = useMutation({
    mutationFn: async (action: Action): Promise<Authorization | Execution> => {
      const raw = (await apiClient.post(base, action)).data;
      if (action.action !== "authorization")
        return parseResponse(executionSchema, raw);
      const result = parseResponse(authorizationSchema, raw);
      if (
        result.accountId !== accountId ||
        result.region !== region ||
        (dedicatedEnvironment &&
          result.stackName !==
            (result.phase === "PLAN"
              ? "NaviganBootstrapPlan-"
              : "NaviganBootstrapApply-") +
              requestId.slice(4)) ||
        result.phase !==
          (query.data?.status === "AWAITING_APPLY_AUTHORIZATION"
            ? "APPLY"
            : "PLAN") ||
        (dedicatedEnvironment &&
          !query.data?.dedicatedApply &&
          result.phase !== "PLAN")
      )
        throw new ApiError(
          "Authorization details changed. Refresh request status.",
          409,
          "AUTHORIZATION_MISMATCH",
        );
      return result;
    },
    onMutate: (action) => {
      if (action.action === "authorization") {
        setConfirmed(false);
        setCopyNotice("");
      }
    },
    onError: (_, action) => {
      if (action.action === "authorization") setAuthorization(undefined);
    },
    onSuccess: (result, action) => {
      if ("template" in result) {
        setAuthorization((previous) => ({
          ...result,
          attempt:
            previous?.request === requestId &&
            previous.version === action.version
              ? previous.attempt + 1
              : 1,
          request: requestId,
          version: action.version,
          linkUntil: result.expiresInSeconds
            ? Date.now() + result.expiresInSeconds * 1000
            : undefined,
        }));
        setConfirmed(false);
      } else {
        setAuthorization(undefined);
        setApplyConsent("");
        if (action.action === "reviewFreshPlan" || action.action === "decide") {
          setReason("");
          void cache.invalidateQueries({
            queryKey: ["bootstrap-remediations"],
          });
        }
        setConfirmed(false);
        if (action.action === "verify" && result.status === "COMPLETED")
          onVerified?.();
        void query.refetch();
      }
    },
  });
  const snapshot = query.data;
  const matched =
    snapshot?.enabled &&
    !query.error &&
    snapshot.dedicatedEnvironment === (dedicatedEnvironment ?? undefined);

  const expiresAt = snapshot?.certificate?.expiresAt;
  const expired = useReached(
    expiresAt === undefined ? undefined : Date.parse(expiresAt),
  );
  const timedOut =
    expired &&
    ["PLAN_READY", "AWAITING_APPLY_AUTHORIZATION", "READY_TO_APPLY"].includes(
      snapshot?.status || "",
    );
  const status = !matched
    ? query.isPending
      ? "LOADING"
      : "UNAVAILABLE"
    : snapshot.blocker
      ? "BLOCKED"
      : grantEnded
        ? "PLAN_ACCESS_ENDED"
        : tooLate
          ? "PLAN_ACCESS_CLOSING"
          : timedOut
            ? snapshot.freshPlanReview?.status || "EXPIRED"
            : mutation.isError && snapshot.status === "VERIFY_REQUIRED"
              ? "VERIFY_RETRY"
              : snapshot.status;
  useEffect(() => {
    onProgress?.({ id: requestId, status });
  }, [requestId, onProgress, status]);
  // Only observe a dispatched build. Never retry start or authorize on mount.
  const verified = useRef("");
  const { mutate, isPending, isError } = mutation;
  useEffect(() => {
    if (
      !matched ||
      !dedicatedEnvironment ||
      !snapshot.dedicatedApply ||
      mode !== "engineer" ||
      !snapshot.version ||
      query.isFetching ||
      isPending ||
      isError
    )
      return;
    const version = snapshot.version;
    if (snapshot.status === "VERIFY_REQUIRED") {
      const id = requestId + "-" + version;
      if (verified.current !== id) {
        verified.current = id;
        mutate({ action: "verify", version });
      }
    } else if (
      snapshot.status === "APPLY_RUNNING" ||
      snapshot.status === "PLAN_RUNNING"
    ) {
      const timer = window.setTimeout(
        () => mutate({ action: "refresh", version }),
        8000,
      );
      return () => window.clearTimeout(timer);
    }
  }, [
    requestId,
    matched,
    dedicatedEnvironment,
    snapshot,
    mode,
    query.isFetching,
    mutate,
    isPending,
    isError,
  ]);
  if (query.isPending)
    return <p role="status">Checking available bootstrap actions…</p>;
  if (query.isError)
    return (
      <div>
        <ErrorNotice error={query.error} />
        <Button
          type="button"
          variant="secondary"
          onClick={() => query.refetch()}
        >
          Retry status check
        </Button>
      </div>
    );
  const state = query.data!;
  if (!state.enabled)
    return dedicatedEnvironment ? (
      <p>Dedicated planning is unavailable.</p>
    ) : (
      <>{fallback}</>
    );
  if (
    dedicatedEnvironment &&
    !state.dedicatedApply &&
    ![
      "NOT_STARTED",
      "AWAITING_PLAN_AUTHORIZATION",
      "READY_TO_PLAN",
      "PLAN_STARTING",
      "PLAN_RUNNING",
      "PLAN_READY",
      "FAILED",
      "RECONCILIATION_REQUIRED",
    ].includes(state.status)
  )
    return (
      <p role="alert">
        Dedicated requests only support planning. Check the request status.
      </p>
    );
  if ((dedicatedEnvironment ?? undefined) !== state.dedicatedEnvironment)
    return (
      <p role="alert">
        This plan belongs to a different environment. Check the request ID.
      </p>
    );
  const version = state.version ?? state.requestVersion ?? 0;
  const run = (action: string, fields: Record<string, unknown> = {}) =>
    mutation.mutate({ action, version, ...fields });
  const busy = mutation.isPending || query.isFetching || !version;
  const cert = state.certificate;

  const keys = kmsKeys.filter(
    (v) =>
      typeof v.keyArn === "string" &&
      v.keyArn &&
      (!state.ownership?.stateRetirementVerified ||
        v.keyArn === state.ownership.kmsKeyArn),
  );
  const selected = key || (keys.length === 1 ? keys[0].keyArn : "");
  const upload = () => {
    if (!authorization) return;
    const url = URL.createObjectURL(
      new Blob([authorization.template], { type: "application/json" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = authorization.stackName + ".json";
    a.click();
    URL.revokeObjectURL(url);
  };
  const launch = authorization?.launchUrl;
  const awsConsole = `https://${region}.console.aws.amazon.com`;
  async function copyForAdmin(value: string, message: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopyNotice(message);
    } catch {
      setCopyNotice(
        "Copy unavailable. Use the AWS console or the downloaded template.",
      );
    }
  }
  const url = launch ? new URL(launch) : undefined;
  const preparing =
    mutation.isPending && mutation.variables.action === "authorization";
  const validLaunch =
    launch &&
    url &&
    !url.username &&
    !url.password &&
    !authorization.stackUpdateRequired &&
    (!authorization.launchStatus ||
      ["READY", "EXTENDED_URL"].includes(authorization.launchStatus)) &&
    url.origin === awsConsole &&
    url.pathname === "/cloudformation/home" &&
    (!dedicatedEnvironment || verifiedDedicatedLink(authorization, url));
  const renewal = state.freshPlanReview;
  const independent = reviewer !== requester && reviewer !== cert?.planActor;
  return (
    <section
      className="discovery-selection"
      aria-label="Governed bootstrap execution"
    >
      <h3>Next action</h3>
      {windowInfo && !tooLate && (
        <p className="muted">
          Start planning before{" "}
          <strong>{localTime(windowInfo.startBefore)}</strong>. Reopening this
          request keeps the same authorization.
        </p>
      )}
      {windowInfo && tooLate ? (
        <div role="status">
          <strong>
            {grantEnded
              ? "Planning access expired"
              : "Too little time to start planning"}
          </strong>
          <p>
            {grantEnded
              ? "Keep this draft. Check AWS again, then request a new plan for any missing resources. A Platform Architect will review it."
              : `Keep this draft. At ${localTime(windowInfo.expiresAt)}, you can check AWS again and request a new plan.`}
          </p>
        </div>
      ) : dedicatedEnvironment && state.dedicatedApply && timedOut ? (
        <p role="alert">
          This certificate has expired. Stop tracking this request and check AWS
          again. Request a new plan for anything still missing.
        </p>
      ) : state.blocker === "OWNERSHIP_RECONCILIATION_REQUIRED" ? (
        <div className="notice" role="alert">
          <strong>Previous account ownership needs reconciliation</strong>
          <p>
            Terraform state retirement has not been verified. No new roles or
            Terraform state can be created yet. Keep this environment as a
            draft.
          </p>
          {state.ownership && (
            <>
              <dl>
                <dt>Prior discovery access</dt>
                <dd>
                  {state.ownership.recordedDiscoveryRevocation
                    ? "Revocation recorded"
                    : "Revocation not verified"}
                </dd>
                <dt>Previous Terraform state</dt>
                <dd>Retirement evidence required</dd>
              </dl>
              {mode === "engineer" &&
                state.ownership.status !== "AWAITING_REVIEW" && (
                  <>
                    {state.ownership.status === "REVIEW_RECORDED" && (
                      <p>
                        Review recorded:{" "}
                        {state.ownership.outcome === "OWNERSHIP_CONFLICT"
                          ? "ownership conflict"
                          : "retirement evidence required"}
                        . Do not retry bootstrap.
                      </p>
                    )}
                    <label className="field">
                      <span>Retirement evidence ticket (optional)</span>
                      <input
                        value={reference}
                        maxLength={32}
                        placeholder="CHG-12345"
                        onChange={(event) =>
                          setReference(event.target.value.toUpperCase())
                        }
                      />
                    </label>
                    <p className="muted">
                      Use an approved change or governance ticket reference
                      only. Never upload Terraform state or credentials here.
                    </p>
                    <Button
                      type="button"
                      disabled={
                        busy ||
                        (!!reference &&
                          !/^[A-Z][A-Z0-9]{1,15}-[0-9]{1,15}$/.test(reference))
                      }
                      onClick={() =>
                        run("requestOwnershipReview", {
                          evidenceReference: reference,
                        })
                      }
                    >
                      {state.ownership.status === "REVIEW_RECORDED"
                        ? "Request another ownership review"
                        : "Request ownership review"}
                    </Button>
                  </>
                )}
              {state.ownership.status === "AWAITING_REVIEW" && (
                <>
                  <p>
                    Awaiting independent Platform Architect review
                    {state.ownership.evidenceReference
                      ? " · " + state.ownership.evidenceReference
                      : ""}
                    .
                  </p>
                  {mode === "architect" &&
                    (reviewer !== requester &&
                    reviewer !== state.ownership.actor ? (
                      <>
                        {state.ownership.registeredEvidenceSha256 &&
                          reviewer !== state.ownership.custodianActor && (
                            <div>
                              <p>
                                Platform-registered retirement receipt:{" "}
                                <code>{state.ownership.receiptSha256}</code>
                              </p>
                              <p>
                                Independently verify the archived ownership
                                evidence and retained encryption key before
                                approving. This permits planning only, never AWS
                                changes.
                              </p>
                              <Button
                                type="button"
                                disabled={busy || !state.ownership.reviewId}
                                onClick={() =>
                                  run("confirmOwnershipRetirement", {
                                    reviewId: state.ownership?.reviewId,
                                    evidenceSha256:
                                      state.ownership?.registeredEvidenceSha256,
                                  })
                                }
                              >
                                Confirm verified retirement
                              </Button>
                            </div>
                          )}
                        {state.ownership.registeredEvidenceSha256 &&
                          reviewer === state.ownership.custodianActor && (
                            <p>
                              The state custodian cannot approve their own
                              retirement evidence. A different Platform
                              Architect must review it.
                            </p>
                          )}
                        <label className="field">
                          <span>Review finding</span>
                          <select
                            value={ownershipOutcome}
                            onChange={(event) =>
                              setOwnershipOutcome(event.target.value)
                            }
                          >
                            <option value="STATE_RETIREMENT_EVIDENCE_REQUIRED">
                              State retirement evidence required
                            </option>
                            <option value="OWNERSHIP_CONFLICT">
                              Ownership conflict
                            </option>
                          </select>
                        </label>
                        <Button
                          type="button"
                          disabled={busy || !state.ownership.reviewId}
                          onClick={() =>
                            run("recordOwnershipReview", {
                              reviewId: state.ownership?.reviewId,
                              outcome: ownershipOutcome,
                            })
                          }
                        >
                          Record review finding
                        </Button>
                        <p className="muted">
                          Recording this finding does not authorize planning or
                          execution.
                        </p>
                      </>
                    ) : (
                      <p>
                        A different Platform Architect must record the review.
                      </p>
                    ))}
                </>
              )}
              {mode === "architect" &&
                state.ownership.status === "NOT_REQUESTED" && (
                  <p>
                    The Cloud Engineer can request an ownership review in
                    Account readiness.
                  </p>
                )}
              {mode === "architect" &&
                state.ownership.status === "REVIEW_RECORDED" && (
                  <p>
                    Review finding recorded. Bootstrap remains blocked until
                    authoritative ownership and state retirement evidence is
                    established.
                  </p>
                )}
            </>
          )}
        </div>
      ) : state.blocker ? (
        <p role="alert">Verify the connected AWS account before continuing.</p>
      ) : state.status === "NOT_STARTED" ? (
        mode === "engineer" ? (
          dedicatedEnvironment ? (
            <>
              <p>
                Check the missing resources again for {dedicatedEnvironment}{" "}
                before requesting read-only planning access.
              </p>
              <Button
                type="button"
                disabled={busy}
                onClick={() => run("initializeDedicated")}
              >
                Prepare planning access
              </Button>
            </>
          ) : (
            <>
              <p>
                {state.ownership?.stateRetirementVerified &&
                  "Previous ownership reviewed and retired. "}
                Prepare a read-only plan for the approved prerequisites. No AWS
                resources will be created in this step.
              </p>
              <label className="field">
                <span>Existing approved encryption key</span>
                <select
                  value={selected}
                  onChange={(event) => setKey(event.target.value)}
                >
                  <option value="">Select the existing key</option>
                  {keys.map((v) => (
                    <option key={v.keyArn} value={v.keyArn}>
                      {v.aliasName || v.keyArn}
                    </option>
                  ))}
                </select>
              </label>
              <Button
                type="button"
                disabled={busy || !selected}
                onClick={() => run("initialize", { kmsKeyArn: selected })}
              >
                Prepare bootstrap
              </Button>
            </>
          )
        ) : (
          <p>
            Planning approved. The Cloud Engineer must obtain customer
            authorization and prepare the plan.
          </p>
        )
      ) : !dedicatedEnvironment &&
        state.status === "AWAITING_APPLY_AUTHORIZATION" &&
        cert &&
        (expired || renewal) ? (
        <div className="notice" role="status">
          <div>
            <strong>This shared plan has expired</strong>
            <p>
              The previous plan can no longer run. Its approval stays in the
              request history.
            </p>
            {!renewal ? (
              <p>
                Refresh the status. If renewal is unavailable, ask a Platform
                Architect to check for active access or an earlier execution.
              </p>
            ) : renewal.status === "FRESH_PLAN_REQUESTED" ? (
              mode === "architect" && independent ? (
                <>
                  <p>
                    Review a new plan request for AWS account {accountId} in{" "}
                    {region}. Approval allows planning only. The customer must
                    authorize access again.
                  </p>
                  <label className="field">
                    <span>Review reason</span>
                    <textarea
                      maxLength={2000}
                      value={reason}
                      onChange={(event) => setReason(event.target.value)}
                    />
                  </label>
                  <div className="form-actions">
                    {[false, true].map((approved) => (
                      <Button
                        key={String(approved)}
                        type="button"
                        variant={approved ? "primary" : "danger"}
                        disabled={busy || !reason.trim()}
                        onClick={() =>
                          run("reviewFreshPlan", {
                            reviewId: renewal.reviewId,
                            certificateSha256: cert.sha256,
                            approved,
                            reason: reason.trim(),
                          })
                        }
                      >
                        {approved ? "Approve planning only" : "Decline request"}
                      </Button>
                    ))}
                  </div>
                </>
              ) : (
                <p>
                  Waiting for an independent Platform Architect to review the
                  new planning request.
                </p>
              )
            ) : mode === "engineer" && renewal.canRequest ? (
              <>
                {renewal.status === "FRESH_PLAN_DECLINED" && (
                  <p>
                    The request was declined. Check with your Platform Architect
                    before trying again.
                  </p>
                )}
                <p>
                  Navigan will check AWS again and send a planning request for
                  review. No resources will change.
                </p>
                <Button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    run("requestFreshPlan", {
                      reviewId: renewal.reviewId,
                      certificateSha256: cert.sha256,
                    })
                  }
                >
                  Request fresh plan
                </Button>
              </>
            ) : (
              <p>The original Cloud Engineer can request a fresh plan.</p>
            )}
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => query.refetch()}
            >
              Refresh plan status
            </Button>
          </div>
        </div>
      ) : [
          "AWAITING_PLAN_AUTHORIZATION",
          "AWAITING_APPLY_AUTHORIZATION",
        ].includes(state.status) ? (
        mode === "engineer" ? (
          <>
            {dedicatedEnvironment &&
            state.status === "AWAITING_PLAN_AUTHORIZATION" ? (
              <p>
                The AWS administrator for <strong>{accountId}</strong> in{" "}
                <strong>{region}</strong> reviews one read-only planning role.
                {!windowInfo &&
                  !authorization &&
                  " Prepare access only when the administrator is ready. You can save this draft and return later."}
              </p>
            ) : (
              <p>
                Ask the AWS account administrator to authorize{" "}
                {state.status.includes("PLAN")
                  ? "read-only planning"
                  : "the certified execution"}{" "}
                in account {accountId}, region {region}.
              </p>
            )}
            {state.status === "AWAITING_PLAN_AUTHORIZATION" &&
              (state.planGeneration ?? 1) > 1 && (
                <p role="status">
                  Previous plan expired. Its result has been retained for audit.
                  Renew the customer planning authorization to generate a fresh
                  plan. No infrastructure changes have been applied.
                </p>
              )}
            {state.dedicatedApply &&
              state.status === "AWAITING_APPLY_AUTHORIZATION" && (
                <p>
                  The planning role cannot apply changes. Review the separate
                  time-limited Apply role and any node permissions boundary with
                  the customer administrator.
                </p>
              )}
            {preparing ? (
              <p role="status">
                Preparing a private AWS link for this request…
              </p>
            ) : !authorization ||
              authorization.phase !==
                (state.status === "AWAITING_PLAN_AUTHORIZATION"
                  ? "PLAN"
                  : "APPLY") ? (
              <Button
                type="button"
                disabled={busy || !!expired}
                onClick={() => run("authorization")}
              >
                Open customer authorization
              </Button>
            ) : (
              <>
                {validLaunch && !linkEnded ? (
                  <>
                    <div className="cloud-account-row-actions">
                      <a
                        className="button button-primary"
                        href={launch}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        <ExternalLink size={16} /> Authorize in AWS console
                      </a>
                      {dedicatedEnvironment && (
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={busy}
                          onClick={() =>
                            void copyForAdmin(
                              launch,
                              "Private link copied. Share only with the authorized AWS administrator.",
                            )
                          }
                        >
                          Copy authorization link
                        </Button>
                      )}
                    </div>
                    <p className="muted" role="status">
                      {authorization.attempt > 1 && "New link ready. "}
                      The AWS administrator reviews the prefilled stack and
                      chooses Create stack.
                      {authorization.linkUntil &&
                        ` This private link expires by ${localTime(new Date(authorization.linkUntil).toISOString())}.`}
                    </p>
                    {authorization.launchStatus === "EXTENDED_URL" && (
                      <p className="muted">
                        This private link is longer than the AWS console’s
                        documented limit. If AWS declines it, keep the draft and
                        contact Navigan support. No IAM edits are needed to
                        retry.
                      </p>
                    )}
                  </>
                ) : (
                  <>
                    {linkEnded ? (
                      <p>
                        The AWS link has expired. Refresh the link to reopen the
                        same request.
                      </p>
                    ) : (
                      !authorization.stackUpdateRequired && (
                        <div role="status" className="notice">
                          <strong>
                            {authorization.attempt > 1
                              ? `Retry ${authorization.attempt - 1} did not produce a link.`
                              : "Quick launch is unavailable."}
                          </strong>{" "}
                          {launchMessage(authorization)}{" "}
                          {authorization.attempt > 1 ||
                          authorization.launchStatus === "URL_TOO_LONG"
                            ? "Keep this draft and contact Navigan support. Do not share the template or link."
                            : "Retry with this request. No customer IAM changes are needed to retry."}
                        </div>
                      )
                    )}
                    {authorization.stackUpdateRequired ? (
                      <Button
                        variant="secondary"
                        type="button"
                        onClick={upload}
                      >
                        <Download size={16} /> Download authorization template
                      </Button>
                    ) : (
                      authorization.launchStatus !== "URL_TOO_LONG" && (
                        <Button
                          type="button"
                          disabled={busy}
                          onClick={() => run("authorization")}
                        >
                          {linkEnded
                            ? "Refresh authorization link"
                            : "Retry quick launch"}
                        </Button>
                      )
                    )}
                  </>
                )}
                <details
                  className="onboarding-finding-group"
                  open={
                    authorization.stackUpdateRequired ||
                    (!validLaunch && !authorization.launchStatus) ||
                    undefined
                  }
                >
                  <summary>
                    {authorization.stackUpdateRequired
                      ? "Update the existing stack"
                      : "Alternative for administrators with upload access"}{" "}
                    <ChevronDown size={16} />
                  </summary>
                  {authorization.stackUpdateRequired ? (
                    <p>
                      Select the existing stack {authorization.stackName},
                      choose Update, and replace the current template with the
                      downloaded template. Review the IAM changes and wait for
                      UPDATE_COMPLETE. Do not create another stack.
                    </p>
                  ) : (
                    <>
                      <p>
                        Only use this option if you already have upload access.
                        In CloudFormation, choose Upload a template file. Review
                        the IAM resources and use this stack name.
                      </p>
                      <code className="break-all">
                        {authorization.stackName}
                      </code>
                      <div className="cloud-account-row-actions">
                        <Button
                          variant="secondary"
                          type="button"
                          onClick={upload}
                        >
                          <Download size={16} /> Download authorization template
                        </Button>
                        <Button
                          type="button"
                          variant="secondary"
                          onClick={() =>
                            void copyForAdmin(
                              authorization.stackName,
                              "Stack name copied.",
                            )
                          }
                        >
                          Copy stack name
                        </Button>
                        <a
                          className="button button-secondary"
                          href={
                            awsConsole +
                            "/cloudformation/home?region=" +
                            region +
                            "#/stacks/create"
                          }
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          Open CloudFormation
                        </a>
                      </div>
                      <p className="muted">
                        If AWS denies access, stop and use an authorized
                        administrator. Keep this file private.
                      </p>
                    </>
                  )}
                </details>
                {copyNotice && !linkEnded && <p role="status">{copyNotice}</p>}
                {!authorization.stackUpdateRequired && (
                  <p>
                    {authorization.phase === "APPLY"
                      ? "Confirm only after AWS shows CREATE_COMPLETE for the stack, the Apply role and any required permissions boundaries."
                      : "Confirm only after AWS shows CREATE_COMPLETE for this stack and its role."}
                  </p>
                )}
                <label>
                  <input
                    type="checkbox"
                    checked={confirmed}
                    onChange={(event) => setConfirmed(event.target.checked)}
                  />{" "}
                  The authorization stack is complete in the specified customer
                  account.
                </label>
                <Button
                  type="button"
                  disabled={busy || !confirmed || !!expired}
                  onClick={() =>
                    run("confirm", {
                      confirmed,
                      templateSha256: authorization.templateSha256,
                    })
                  }
                >
                  Confirm customer authorization
                </Button>
              </>
            )}
          </>
        ) : (
          <p>Waiting for customer administrator authorization.</p>
        )
      ) : ["READY_TO_PLAN", "READY_TO_APPLY"].includes(state.status) ? (
        mode === "engineer" ? (
          state.dedicatedApply && state.status === "READY_TO_APPLY" ? (
            cert &&
            cert.resourceCount > 0 &&
            cert.resources?.length === cert.resourceCount ? (
              <>
                <p>
                  Apply will create {cert.resourceCount} resources for{" "}
                  <strong>{dedicatedEnvironment}</strong> in AWS account{" "}
                  {accountId} · {region}. Shared access stays unchanged.
                </p>
                <details className="onboarding-finding-group">
                  <summary>Review approved changes and expiry</summary>
                  <p>Expires {new Date(cert.expiresAt).toLocaleString()}</p>
                  <code className="break-all">{cert.sha256}</code>
                  <ul>
                    {cert.resources.map((r) => (
                      <li key={r.address}>
                        {r.address} · {r.name}
                      </li>
                    ))}
                  </ul>
                </details>
                <label>
                  <input
                    type="checkbox"
                    checked={applyConsent === cert.sha256}
                    onChange={(e) =>
                      setApplyConsent(e.target.checked ? cert.sha256 : "")
                    }
                  />{" "}
                  I confirm the account and approved changes. Apply this saved
                  plan now.
                </label>
                <Button
                  type="button"
                  disabled={busy || expired || applyConsent !== cert.sha256}
                  onClick={() => {
                    setApplyConsent("");
                    run("start");
                  }}
                >
                  Apply approved Terraform plan
                </Button>
              </>
            ) : (
              <p role="alert">
                The approved resource list is unavailable. Refresh status before
                continuing.
              </p>
            )
          ) : (
            <Button
              type="button"
              disabled={busy || !!expired}
              onClick={() => run("start")}
            >
              {state.status === "READY_TO_PLAN"
                ? "Generate Terraform plan"
                : "Execute approved plan"}
            </Button>
          )
        ) : (
          <p>Awaiting Cloud Engineer action.</p>
        )
      ) : ["PLAN_RUNNING", "APPLY_RUNNING"].includes(state.status) ? (
        <>
          <p role="status">
            {state.status === "PLAN_RUNNING"
              ? "Terraform planning in progress."
              : "Approved execution in progress."}
          </p>
          {mode === "engineer" ? (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => run("refresh")}
            >
              Refresh execution status
            </Button>
          ) : (
            <Button
              type="button"
              variant="secondary"
              onClick={() => query.refetch()}
            >
              Refresh status
            </Button>
          )}
        </>
      ) : state.status === "PLAN_READY" && cert ? (
        <>
          <p>
            Certified plan: {cert.resourceCount} creates. No updates or deletes.
          </p>
          <details className="onboarding-finding-group">
            <summary>
              Review certified resource changes <ChevronDown size={16} />
            </summary>
            <dl>
              <dt>Certificate SHA-256</dt>
              <dd className="break-all">{cert.sha256}</dd>
              <dt>Saved plan SHA-256</dt>
              <dd className="break-all">{cert.planSha256}</dd>
              <dt>Expires</dt>
              <dd>{new Date(cert.expiresAt).toLocaleString()}</dd>
            </dl>
            {cert.resources && (
              <ul>
                {cert.resources.map((r) => (
                  <li key={r.address}>
                    {r.action}: {r.name} ({r.address})
                  </li>
                ))}
              </ul>
            )}
          </details>
          {dedicatedEnvironment && !state.dedicatedApply ? (
            <p>
              {expired
                ? "This plan has expired. Check AWS again before requesting a new plan."
                : "Review only. No AWS resources were created. Ask your cloud administrator to verify the checklist."}
            </p>
          ) : mode === "architect" && independent && !expired ? (
            <>
              <label className="field">
                <span>Execution decision reason</span>
                <textarea
                  maxLength={2000}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <div className="form-actions">
                <Button
                  type="button"
                  variant="danger"
                  disabled={busy || !reason.trim()}
                  onClick={() =>
                    run("decide", {
                      approved: false,
                      certificateSha256: cert.sha256,
                      reason: reason.trim(),
                    })
                  }
                >
                  Reject plan
                </Button>
                <Button
                  type="button"
                  disabled={busy || !reason.trim() || !cert.resources?.length}
                  onClick={() =>
                    run("decide", {
                      approved: true,
                      certificateSha256: cert.sha256,
                      reason: reason.trim(),
                    })
                  }
                >
                  Approve certified plan
                </Button>
              </div>
            </>
          ) : (
            <p>
              {expired
                ? "The certified plan has expired. Execution is blocked."
                : "Awaiting an independent Platform Architect execution decision."}
            </p>
          )}
        </>
      ) : state.status === "VERIFY_REQUIRED" ? (
        mode === "engineer" ? (
          <>
            <p>
              Execution completed. Verify the approved prerequisites against
              live AWS inventory before continuing.
            </p>
            <Button type="button" disabled={busy} onClick={() => run("verify")}>
              Verify AWS prerequisites
            </Button>
          </>
        ) : (
          <p>Awaiting live AWS verification.</p>
        )
      ) : state.status === "COMPLETED" ? (
        <p role="status">
          {state.dedicatedApply
            ? "AWS verification complete. Check the inventory for any remaining shared access requirements."
            : "Bootstrap verified. Refresh AWS inventory and continue with infrastructure selection."}
        </p>
      ) : [
          "PLAN_STARTING",
          "APPLY_STARTING",
          "RECONCILIATION_REQUIRED",
          "FAILED",
          "REJECTED",
        ].includes(state.status) ? (
        <p role="alert">
          Execution is halted ({state.status.replaceAll("_", " ").toLowerCase()}
          ). Do not submit a duplicate request. Independent reconciliation is
          required before another attempt.
        </p>
      ) : (
        <p role="alert">The current execution status cannot be advanced.</p>
      )}
      {mutation.isError && <ErrorNotice error={mutation.error} />}
    </section>
  );
}
