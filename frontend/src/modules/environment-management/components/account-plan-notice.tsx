import type { AccountPlan } from "../services/cloud-connections";

export function AccountPlanNotice({
  plan,
  compact = false,
}: {
  plan?: AccountPlan;
  compact?: boolean;
}) {
  const known = plan && plan.type !== "UNVERIFIED";
  const label = !known
    ? "AWS account plan: Unverified"
    : `AWS ${plan.type === "FREE" ? "Free Plan" : "Paid Plan"} · ${plan.status.replaceAll("_", " ").toLowerCase()}`;
  const text = !known
    ? "Account plan could not be verified. Ask the account administrator for the scoped freetier:GetAccountPlanState read and recheck access."
    : plan.type === "FREE"
      ? "Only eligible AWS resources can be used; usage limits apply. This does not guarantee cost-free provisioning."
      : "Resource eligibility, quotas and the approved environment still apply.";
  return (
    <div className={compact ? "muted" : "notice"} role="status">
      <strong>{label}</strong>
      {(!compact || !known || plan.type === "FREE") && <div>{text}</div>}
      {plan?.expiresAt && (
        <small>Expires: {new Date(plan.expiresAt).toLocaleDateString()}</small>
      )}
      {plan?.observedAt && (
        <small>
          {" "}
          · Last checked: {new Date(plan.observedAt).toLocaleString()}
        </small>
      )}
      {!compact && plan?.acknowledgedAt && (
        <small>
          {" "}
          · Acknowledged: {new Date(plan.acknowledgedAt).toLocaleString()}
        </small>
      )}
    </div>
  );
}
