import { connection } from "next/server";
import { isSourceFirstEnabled } from "@/modules/migration-management/source-first-config";
import { DiscoveryEntry } from "@/modules/migration-management/source-connection-entry";
import { MigrationDetails } from "@/modules/migration-management/migration-details";

export default async function Page({
  params,
}: {
  params: Promise<{ migrationId: string }>;
}) {
  await connection();
  const { migrationId } = await params;
  return isSourceFirstEnabled() ? (
    <DiscoveryEntry migrationId={migrationId} />
  ) : (
    <MigrationDetails migrationId={migrationId} />
  );
}
