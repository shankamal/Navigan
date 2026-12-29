import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { InitialRequestCorrection } from "@/modules/cluster-management/initial-request-correction";
import { clusters } from "@/modules/cluster-management/service";
import { environments } from "@/modules/environment-management/services/environments";
import { ApiError } from "@/shared/api/client";
import type { Cluster } from "@/modules/cluster-management/model";

vi.mock("@/modules/cluster-management/service", () => ({
  clusters: { correctInitialRequest: vi.fn() },
}));
vi.mock("@/modules/environment-management/services/environments", () => ({
  environments: { provisioningOptions: vi.fn() },
}));

it("saves the same failed request with an eligible type, version and reason", async () => {
  vi.mocked(environments.provisioningOptions).mockResolvedValue({
    environmentApprovedVersion: 4,
    capacityEligibility: {
      status: "OBSERVED",
      eligibleInstanceTypes: ["m7i.large", "c7i-flex.large"],
      accountPlan: { type: "FREE", status: "ACTIVE" },
    },
  } as Awaited<ReturnType<typeof environments.provisioningOptions>>);
  const corrected = vi.fn(async () => {});
  const cluster = {
    clusterId: "CLU-example",
    version: 9,
    environmentId: "ENV-example",
    environmentApprovedVersion: 3,
  } as Cluster;
  const saved = { ...cluster, version: 10, status: "DRAFT" } as Cluster;
  vi.mocked(clusters.correctInitialRequest).mockResolvedValueOnce(saved);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <InitialRequestCorrection
        cluster={cluster}
        failedType="m7i.large"
        onCorrected={corrected}
      />
    </QueryClientProvider>,
  );
  const select = await screen.findByLabelText("Replacement instance type");
  expect(screen.queryByRole("option", { name: "m7i.large" })).toBeNull();
  const save = screen.getByRole("button", { name: "Save corrected draft" });
  expect(save).toBeDisabled();
  fireEvent.change(select, { target: { value: "c7i-flex.large" } });
  fireEvent.change(screen.getByLabelText("Correction reason"), {
    target: { value: "Account eligibility" },
  });
  expect(clusters.correctInitialRequest).not.toHaveBeenCalled();
  fireEvent.click(save);
  await waitFor(() => expect(corrected).toHaveBeenCalledExactlyOnceWith(saved));
  expect(clusters.correctInitialRequest).toHaveBeenCalledWith(
    "CLU-example",
    9,
    "c7i-flex.large",
    4,
    "Account eligibility",
  );
});

it("explains status-role read denial without presenting a corrected draft", async () => {
  vi.mocked(environments.provisioningOptions).mockResolvedValue({
    environmentApprovedVersion: 3,
    capacityEligibility: {
      status: "OBSERVED",
      eligibleInstanceTypes: ["c7i-flex.large"],
      accountPlan: { type: "FREE", status: "ACTIVE" },
    },
  } as Awaited<ReturnType<typeof environments.provisioningOptions>>);
  const message =
    "Customer provisioning status role cannot verify EKS cluster existence. Ask your AWS administrator to review status-session read permissions. No changes were saved.";
  vi.mocked(clusters.correctInitialRequest).mockRejectedValueOnce(
    new ApiError(message, 409, "INITIAL_CORRECTION_ACCESS_DENIED", "error-ref"),
  );
  const corrected = vi.fn(async () => {});
  const cluster = {
    clusterId: "CLU-example",
    version: 9,
    environmentId: "ENV-example",
    environmentApprovedVersion: 3,
  } as Cluster;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <InitialRequestCorrection
        cluster={cluster}
        failedType="m7i.large"
        onCorrected={corrected}
      />
    </QueryClientProvider>,
  );
  fireEvent.change(await screen.findByLabelText("Replacement instance type"), {
    target: { value: "c7i-flex.large" },
  });
  fireEvent.change(screen.getByLabelText("Correction reason"), {
    target: { value: "Account eligibility" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save corrected draft" }));
  expect(await screen.findByText(message)).toBeInTheDocument();
  expect(screen.getByText("Reference: error-ref")).toBeInTheDocument();
  expect(corrected).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Replacement instance type")).toHaveValue(
    "c7i-flex.large",
  );
});
