import { EnvironmentV2 } from "@/modules/environment-management/components/environment-v2";

export const metadata = { title: "Environment-2.0" };

export default async function Page({
  searchParams,
}: {
  searchParams: Promise<{
    draft?: string | string[];
    drafts?: string;
    saved?: string;
  }>;
}) {
  const { draft, drafts, saved } = await searchParams;
  if (
    draft !== undefined &&
    (typeof draft !== "string" || !/^ENV-[a-zA-Z0-9-]{1,46}$/.test(draft))
  )
    return (
      <p role="alert">
        Invalid draft reference. Open the draft from Environments.
      </p>
    );
  return (
    <EnvironmentV2
      draftId={draft}
      view={drafts === "1" ? "drafts" : "directory"}
      savedId={saved}
    />
  );
}
