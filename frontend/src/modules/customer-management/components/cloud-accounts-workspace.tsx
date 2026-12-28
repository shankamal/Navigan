"use client";

import { useState } from "react";
import { useAuth } from "@/shared/auth/auth-provider";
import { Button, ErrorNotice, PageHeading } from "@/shared/components/ui";
import { useCustomer, useCustomers } from "../hooks/queries";
import { CustomerCloudAccounts } from "./customer-cloud-accounts";

export function CloudAccountsWorkspace({
  initialCustomerId = "",
}: {
  initialCustomerId?: string;
}) {
  const { identity } = useAuth();
  const canEngineer = Boolean(identity?.roles.includes("CLOUD_ENGINEER"));
  const canArchitect = Boolean(identity?.roles.includes("PLATFORM_ARCHITECT"));
  const [customerId, setCustomerId] = useState(initialCustomerId);
  const [page, setPage] = useState(0);
  const customers = useCustomers({
    page,
    pageSize: 50,
    status: "ACTIVE",
    cloudProvider: "AWS",
    sort: "name,asc",
  });
  const selected = useCustomer(customerId);
  const eligible =
    selected.data?.status === "ACTIVE" &&
    selected.data.cloudProviders.includes("AWS");
  const items = customers.data?.items ?? [];
  const onPage = items.some((item) => item.customerId === customerId);
  if (!canEngineer && !canArchitect)
    return (
      <p role="alert">You do not have permission to manage cloud accounts.</p>
    );
  return (
    <div className="central-cloud-workspace">
      <PageHeading
        title="Cloud Accounts"
        description="Connect once and reuse across customer environments and regions."
      />
      <section className="panel cloud-customer-filter">
        <label className="field">
          Customer
          <select
            value={customerId}
            onChange={(event) => setCustomerId(event.target.value)}
          >
            <option value="">Select customer</option>
            {customerId && !onPage && (
              <option value={customerId}>
                {selected.data?.name ?? customerId}
              </option>
            )}
            {items.map((customer) => (
              <option key={customer.customerId} value={customer.customerId}>
                {customer.name}
              </option>
            ))}
          </select>
        </label>
        {(customers.data?.pagination.totalPages ?? 0) > 1 && (
          <div className="cloud-customer-pages">
            <Button
              type="button"
              variant="secondary"
              disabled={page === 0}
              onClick={() => setPage(page - 1)}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={
                page + 1 >= (customers.data?.pagination.totalPages ?? 0)
              }
              onClick={() => setPage(page + 1)}
            >
              Next
            </Button>
          </div>
        )}
      </section>
      {customers.error && (
        <ErrorNotice
          error={customers.error}
          onRetry={() => void customers.refetch()}
        />
      )}
      {selected.error && customerId && <ErrorNotice error={selected.error} />}
      {!customerId && (
        <p className="muted">
          Select a customer to see their registered and existing AWS accounts.
        </p>
      )}
      {customerId && selected.isPending && (
        <p role="status">Loading customer…</p>
      )}
      {customerId && selected.data && !eligible && (
        <p role="alert">Select an active customer authorized for AWS.</p>
      )}
      {eligible && (
        <CustomerCloudAccounts
          key={customerId}
          customerId={customerId}
          canEngineer={canEngineer}
          canArchitect={canArchitect}
        />
      )}
    </div>
  );
}
