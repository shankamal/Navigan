import { connection } from "next/server";
import { isSourceFirstEnabled } from "@/modules/migration-management/source-first-config";
import { MigrationManagementPage } from "@/modules/migration-management";

export const metadata = { title: "Migration" };

export default async function Page() {
  await connection();
  return <MigrationManagementPage sourceFirst={isSourceFirstEnabled()} />;
}
