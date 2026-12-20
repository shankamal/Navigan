"use client";
import Link from "next/link";
import { useAuth } from "@/shared/auth/auth-provider";
import { hasPermission } from "@/shared/auth/permissions";
import { MigrationDetails } from "./migration-details";
import { SourceWorkspaceEntry } from "./source-workspace-entry";
import { useMigration } from "./hooks";
import { SourceDiscoveryScreen } from "./source-discovery-screen";
import { SourceConnectionScreen } from "./source-connection-screen";

export function SourceConnectionEntry({
  migrationId,
  feasibility = false,
}: {
  migrationId: string;
  feasibility?: boolean;
}) {
  const { identity } = useAuth();
  const query = useMigration(migrationId);
  if (query.isPending) return <p role="status">Loading migration…</p>;
  if (query.isError)
    return (
      <p role="alert">
        Unable to load this migration.{" "}
        <button onClick={() => query.refetch()}>Retry</button>
      </p>
    );
  if (!hasPermission(identity, "migration.edit")) {
    const status = query.data.status;
    if (["SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED"].includes(status))
      return <MigrationDetails migrationId={migrationId} />;
    if (status === "ASSESSMENT_READY")
      return <SourceWorkspaceEntry migrationId={migrationId} />;
    return (
      <section className="panel">
        <h1>{query.data.name}</h1>
        <p role="status">
          {status.replaceAll("_", " ")} · No workload review is available for
          this record.
        </p>
        <Link href="/migrations">All migrations</Link>
      </section>
    );
  }
  // The default engineer entry remains discovery. The report uses its own
  // existing permission and status checks for every decision.
  if (
    feasibility &&
    hasPermission(identity, "migration.submit") &&
    [
      "ASSESSMENT_READY",
      "SUBMITTED",
      "UNDER_REVIEW",
      "APPROVED",
      "REJECTED",
    ].includes(query.data.status)
  )
    return <MigrationDetails migrationId={migrationId} />;
  return query.data.sourceConfiguration.discoveryMode === "MANUAL" &&
    query.data.status === "DRAFT" ? (
    <SourceConnectionScreen initialDraftId={migrationId} />
  ) : (
    <SourceDiscoveryScreen migrationId={migrationId} />
  );
}

// Keep direct discovery URLs consistent with entry through the migration list.
export function DiscoveryEntry({ migrationId }: { migrationId: string }) {
  const { identity } = useAuth();
  return hasPermission(identity, "migration.edit") ? (
    <SourceDiscoveryScreen migrationId={migrationId} />
  ) : (
    <SourceConnectionEntry migrationId={migrationId} />
  );
}

export function NewAssessmentEntry() {
  const { identity } = useAuth();
  if (!hasPermission(identity, "migration.create"))
    return (
      <section className="panel">
        <h1>Migration review</h1>
        <p>Select a submitted request to inspect its evidence.</p>
        <Link href="/migrations">All migrations</Link>
      </section>
    );
  return <SourceConnectionScreen />;
}
