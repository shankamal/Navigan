"use client";
import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { environments } from "@/modules/environment-management/services/environments";
import { AccountPlanNotice } from "@/modules/environment-management/components/account-plan-notice";
import { Button, ErrorNotice } from "@/shared/components/ui";
import { clusters } from "./service";
import type { Cluster } from "./model";

export function InitialRequestCorrection({
  cluster,
  failedType,
  onCorrected,
}: {
  cluster: Cluster;
  failedType: string;
  onCorrected: (corrected: Cluster) => Promise<void>;
}) {
  const options = useQuery({
    queryKey: [
      "cluster-initial-correction-options",
      cluster.environmentId,
      cluster.version,
    ],
    queryFn: () => environments.provisioningOptions(cluster.environmentId),
    retry: false,
  });
  const [selected, setSelected] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const evidence = options.data?.capacityEligibility;
  const revision = options.data?.environmentApprovedVersion;
  const types =
    evidence?.eligibleInstanceTypes.filter((type) => type !== failedType) ?? [];
  const ready =
    revision &&
    evidence?.status === "OBSERVED" &&
    types.includes(selected) &&
    reason.trim();
  async function correct() {
    if (!ready || !revision) return;
    setBusy(true);
    setError(undefined);
    try {
      const corrected = await clusters.correctInitialRequest(
        cluster.clusterId,
        cluster.version,
        selected,
        revision,
        reason.trim(),
      );
      await onCorrected(corrected);
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="panel panel-padding">
      <h3>Correct and resubmit request</h3>
      <p>
        Previous system instance type: {failedType}. Corrections keep this
        request ID and require independent review and a new certified plan
        before apply.
      </p>
      <AccountPlanNotice plan={evidence?.accountPlan} />
      {options.error && (
        <ErrorNotice error={options.error} onRetry={() => options.refetch()} />
      )}
      {Boolean(error) && <ErrorNotice error={error} />}
      {options.isPending ? (
        <p role="status">Checking live account eligibility…</p>
      ) : (
        <>
          {revision && (
            <p>
              Approved environment: v{revision}
              {revision !== cluster.environmentApprovedVersion
                ? " (rebind after verifying only the capacity catalogue changed)"
                : " (no environment revision required)"}
            </p>
          )}
          {types.length ? (
            <label className="field">
              Replacement instance type
              <select
                value={selected}
                onChange={(event) => setSelected(event.target.value)}
                disabled={busy}
              >
                <option value="">Choose an eligible type</option>
                {types.map((type) => (
                  <option key={type} value={type}>
                    {type}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <p>
              No eligible replacement in the approved catalogue.{" "}
              <Link href={`/environments/${cluster.environmentId}`}>
                Review the environment
              </Link>{" "}
              and request a governed revision if needed.
            </p>
          )}
          <label className="field">
            Correction reason
            <textarea
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              disabled={busy}
              maxLength={2000}
            />
          </label>
          <Button disabled={busy || !ready} onClick={() => void correct()}>
            {busy ? "Verifying and correcting…" : "Save corrected draft"}
          </Button>
        </>
      )}
    </div>
  );
}
