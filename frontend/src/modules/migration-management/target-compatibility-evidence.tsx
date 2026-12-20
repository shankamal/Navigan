import { ClipboardCheck } from "lucide-react";
import type { TargetCompatibilityResponse } from "./service";
import { EvidenceTable, State, RecordFields } from "./migration-evidence";
import styles from "./target-compatibility-workspace.module.css";

export function TargetCompatibilityEvidence({
  evidence,
}: {
  evidence: TargetCompatibilityResponse;
}) {
  const resources = evidence.resourceEvaluations ?? [];
  const blockers = resources.filter(
    (r) => r.status === "REMEDIATION_REQUIRED" || r.status === "INCOMPATIBLE",
  );
  return (
    <section className={styles.card} aria-label="Selected scope compatibility">
      <h3>
        <ClipboardCheck size={18} aria-hidden /> Compatibility evidence
      </h3>
      <h4>
        <State value={evidence.decision.path} />
      </h4>
      {evidence.decision.reason && <p>{evidence.decision.reason}</p>}
      {!evidence.coverageComplete && <p>Evidence coverage is incomplete.</p>}
      {blockers.length > 0 && (
        <p role="alert">
          {blockers.length} resources need attention. Open a resource to review
          remediation.
        </p>
      )}
      {resources.length === 0 ? (
        <p>No per-resource checks were returned.</p>
      ) : (
        <details className={styles.evidenceDetails}>
          <summary>Per-resource checks ({resources.length})</summary>
          <EvidenceTable
            title="Resource checks"
            rows={resources.map(
              ({ resource, status, checks, sourceStatus, targetStatus }) => ({
                key: JSON.stringify([
                  resource.apiVersion,
                  resource.kind,
                  resource.namespace,
                  resource.name,
                ]),
                name: resource.name,
                namespace: resource.namespace ?? "",
                kind: resource.kind,
                status,
                detail: (
                  <>
                    <RecordFields
                      items={[
                        ["API version", resource.apiVersion],
                        ["Source", sourceStatus],
                        ["Target", targetStatus],
                      ]}
                    />
                    {checks.length ? (
                      checks.map((check, i) => (
                        <div key={i}>
                          <strong>
                            {check.capability} ·{" "}
                            {check.status.replaceAll("_", " ")}
                          </strong>
                          <p>{check.reason}</p>
                          {check.nextAction && <p>{check.nextAction}</p>}
                        </div>
                      ))
                    ) : (
                      <p>No checks returned for this resource.</p>
                    )}
                  </>
                ),
              }),
            )}
          />
        </details>
      )}
    </section>
  );
}
