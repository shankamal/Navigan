import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { InitialRequestCorrection } from "@/modules/cluster-management/initial-request-correction";
import { clusters } from "@/modules/cluster-management/service";
import { environments } from "@/modules/environment-management/services/environments";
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
  await waitFor(() => expect(corrected).toHaveBeenCalledOnce());
  expect(clusters.correctInitialRequest).toHaveBeenCalledWith(
    "CLU-example",
    9,
    "c7i-flex.large",
    4,
    "Account eligibility",
  );
});
