"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { readGitHubReturn } from "@/modules/cluster-management/github-authorization";
import { clusters } from "@/modules/cluster-management/service";
import { ErrorNotice, Loading, PageHeading } from "@/shared/components/ui";
import { ApiError } from "@/shared/api/client";

export default function GitHubAppCallbackPage() {
  const router = useRouter();
  const parameters = useSearchParams();
  const started = useRef(false);
  const [error, setError] = useState<unknown>();
  const [returnTo, setReturnTo] = useState("/clusters");

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    async function complete() {
      // Remove the one-time code and nonce before navigating or calling the API.
      window.history.replaceState(
        window.history.state,
        "",
        window.location.pathname,
      );
      const request = readGitHubReturn(parameters, (id) =>
        setReturnTo(`/clusters/${id}`),
      );
      if (request.stage === "sign-in") {
        window.location.replace(request.next);
        return;
      }
      await clusters.completeGitHubAuthorization(
        request.clusterId,
        request.version,
        request.state,
        request.installationId,
        request.code,
      );
      router.replace(`/clusters/${request.clusterId}`);
    }
    void complete().catch(setError);
  }, [parameters, router]);

  const settingsUrl =
    error instanceof ApiError &&
    typeof error.details?.githubSettingsUrl === "string" &&
    /^https:\/\/github\.com\/organizations\/[A-Za-z0-9-]+\/settings\/installations\/[1-9][0-9]*$/.test(
      error.details.githubSettingsUrl,
    )
      ? error.details.githubSettingsUrl
      : undefined;
  return (
    <>
      <PageHeading
        eyebrow="GITHUB ORGANIZATION"
        title={
          error ? "GitHub connection incomplete" : "Completing authorization"
        }
        description={
          error
            ? "Return to the cluster, check its connection status and start a new connection if needed."
            : "Navigan is verifying the installation and your organization owner role."
        }
      />
      {error ? (
        <>
          <ErrorNotice error={error} />
          {settingsUrl && (
            <p className="notice">
              <a href={settingsUrl} target="_blank" rel="noopener noreferrer">
                Open GitHub App repository access settings
              </a>
              . Restore access to the exact repository, then return and
              reconnect.
            </p>
          )}
          <Link className="button button-primary" href={returnTo}>
            {returnTo === "/clusters"
              ? "Back to clusters"
              : "Return to cluster"}
          </Link>
        </>
      ) : (
        <Loading label="Verifying GitHub organization…" />
      )}
    </>
  );
}
