import { CloudAccountsWorkspace } from "@/modules/customer-management/components/cloud-accounts-workspace";
export const metadata = { title: "Cloud Accounts" };
export default async function CloudAccountsPage({
  searchParams,
}: {
  searchParams: Promise<{ customerId?: string | string[] }>;
}) {
  const { customerId } = await searchParams;
  return (
    <CloudAccountsWorkspace
      initialCustomerId={typeof customerId === "string" ? customerId : ""}
    />
  );
}
