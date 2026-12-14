import type { TargetCompatibilityResponse } from "./service";
import styles from "./target-compatibility-workspace.module.css";

const label = (value: string) =>
  value.charAt(0).toUpperCase() +
  value.slice(1).toLowerCase().replaceAll("_", " ");

export function TargetCompatibilityEvidence({
  evidence,
}: {
  evidence: TargetCompatibilityResponse;
}) {
  const resources = evidence.resourceEvaluations ?? [];
  return (
    <section className={styles.card} aria-label="Selected scope compatibility">
      <h3>Compatibility evidence</h3>
      <div className={styles.evidenceHeader}>
        <h4>{label(evidence.decision.path)}</h4>
        {evidence.decision.reason && <p>{evidence.decision.reason}</p>}
      </div>
      {!evidence.coverageComplete && <p>Evidence coverage is incomplete.</p>}
      {resources.length === 0 ? (
        <p>No per-resource checks were returned.</p>
      ) : (
        <details className={styles.evidenceDetails}>
          <summary>Per-resource checks ({resources.length})</summary>
          <ul className={styles.resourceList}>
            {resources.map(({ resource, status, checks }) => (
              <li
                key={JSON.stringify([
                  resource.apiVersion,
                  resource.kind,
                  resource.namespace,
                  resource.name,
                ])}
              >
                <details>
                  <summary>
                    <span>
                      <strong>{resource.name}</strong>
                      <small>
                        {[resource.kind, resource.namespace]
                          .filter(Boolean)
                          .join(" · ")}
                      </small>
                    </span>
                    <span className={styles.evidenceStatus}>
                      {label(status)}
                    </span>
                  </summary>
                  {checks.length > 0 ? (
                    <dl className={styles.checks}>
                      {checks.map((check, index) => (
                        <div key={`${check.capability}-${index}`}>
                          <dt>
                            {check.capability} · {label(check.status)}
                          </dt>
                          <dd>{check.reason}</dd>
                        </div>
                      ))}
                    </dl>
                  ) : (
                    <p>No checks returned for this resource.</p>
                  )}
                </details>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
