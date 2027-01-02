import { EnvironmentV2 } from "@/modules/environment-management/components/environment-v2";

export const metadata = { title: "New Environment" };

export default function Page() {
  return <EnvironmentV2 view="new" />;
}
