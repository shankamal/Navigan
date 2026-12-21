"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useAuth } from "@/shared/auth/auth-provider";
import { hasPermission } from "@/shared/auth/permissions";
import { PageHeading } from "@/shared/components/ui";
import { SourceMigrationWorkspace } from "./source-migration-workspace";
import { useSourceDiscoverySnapshot } from "./source-discovery-screen";
import { sourceWorkspaceReady } from "./source-discovery-state";

export function SourceWorkspaceEntry({ migrationId }: { migrationId: string }) {
  const enterScope = useSearchParams().get("step") === "scope";
  const { identity } = useAuth();
  const query = useSourceDiscoverySnapshot(migrationId, false);
  if (query.isPending) return <p role="status">Checking source assessment…</p>;
  const data = query.data;
  if (
    query.isError ||
    !data ||
    !sourceWorkspaceReady(data.migration, data.assessment, data.inventory)
  )
    return (
      <section className="panel">
        <PageHeading
          title="Complete Source Discovery & Assessment"
          description="A completed assessment with matching inventory evidence is required before opening the workspace."
        />
        {hasPermission(identity, "migration.edit") ? (
          <Link href={`/migrations/${migrationId}/discovery`}>
            Return to source discovery
          </Link>
        ) : (
          <>
            <p>
              The Cloud Engineer must supply current evidence before review.
            </p>
            <button
              className="button button-secondary"
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              Check again
            </button>
            <Link href="/migrations">All migrations</Link>
          </>
        )}
      </section>
    );
  return (
    <SourceMigrationWorkspace
      key={JSON.stringify([migrationId, enterScope])}
      enterScope={enterScope}
      migration={data.migration}
      assessment={data.assessment!}
      inventory={data.inventory!}
    />
  );
}
