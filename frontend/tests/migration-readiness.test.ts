import { describe, expect, it } from "vitest";
import { graphFromSanitizedInventory } from "@/modules/migration-management/migration-graph";
import { evaluateScopeReadiness } from "@/modules/migration-management/migration-readiness";
describe("migration scope readiness", () => {
  const inventory = graphFromSanitizedInventory([
    {
      kind: "Deployment",
      name: "api",
      namespace: "app",
      dependencyReferences: [
        { kind: "Service", name: "api-svc" },
        { kind: "ConfigMap", name: "not-collected" },
      ],
    },
    { kind: "Service", name: "api-svc", namespace: "app" },
  ]);
  const selected = [{ kind: "Deployment", name: "api", namespace: "app" }];
  it("distinguishes missing inventory, unselected dependencies", () => {
    const value = evaluateScopeReadiness(inventory, selected);
    expect(value.state).toBe("INCOMPLETE");
    expect(value.issues.map((i) => i.type).sort()).toEqual([
      "MISSING_INVENTORY",
      "NOT_SELECTED",
    ]);
  });
  it("resolves selection gaps without certifying execution readiness", () => {
    const value = evaluateScopeReadiness(
      graphFromSanitizedInventory([
        {
          kind: "Deployment",
          name: "api",
          namespace: "app",
          dependencyReferences: [{ kind: "Service", name: "api-svc" }],
        },
        { kind: "Service", name: "api-svc", namespace: "app" },
      ]),
      [
        ...selected,
        {
          kind: "Service",
          name: "api-svc",
          namespace: "app",
          dependency: true,
        },
      ],
    );
    expect(value.issues).toHaveLength(0);
    expect(value.state).toBe("REVIEW_REQUIRED");
  });
  it("flags unverified PVC ownership", () => {
    const value = evaluateScopeReadiness(inventory, selected, 2);
    expect(value.issues.map((issue) => issue.type)).toContain(
      "PVC_OWNERSHIP_UNVERIFIED",
    );
  });
  it("requires complete reviewed mappings for scoped PVCs", () => {
    const claims = [{ namespace: "app", name: "data-api-0" }];
    const initial = evaluateScopeReadiness(inventory, selected, 0, claims);
    expect(initial.issues.map((issue) => issue.type)).toContain(
      "STORAGE_MAPPING_REQUIRED",
    );
    const proposed = evaluateScopeReadiness(
      inventory,
      selected,
      0,
      claims,
      [
        {
          namespace: "app",
          sourceClaim: "data-api-0",
          targetStorageClass: "gp3",
          targetCapacity: "10Gi",
          targetAccessMode: "ReadWriteOnce",
          status: "PROPOSED",
        },
      ],
    );
    expect(proposed.issues.map((issue) => issue.type)).toContain(
      "STORAGE_MAPPING_REVIEW",
    );
    const reviewed = evaluateScopeReadiness(
      inventory,
      selected,
      0,
      claims,
      [
        {
          namespace: "app",
          sourceClaim: "data-api-0",
          targetStorageClass: "gp3",
          targetCapacity: "10Gi",
          targetAccessMode: "ReadWriteOnce",
          status: "REVIEWED",
        },
      ],
    );
    expect(
      reviewed.issues.some((issue) => issue.type.startsWith("STORAGE_MAPPING")),
    ).toBe(false);
  });
  it("treats target capability issues as outstanding scope readiness checks", () => {
    const result = evaluateScopeReadiness(
      inventory,
      selected,
      0,
      [],
      [],
      [
        {
          type: "CLASS_UNVERIFIED",
          claim: "app/data",
          detail: "Target class gp3 is unverified.",
        },
      ],
    );
    expect(result.state).toBe("INCOMPLETE");
    expect(
      result.issues.some((issue) => issue.type === "STORAGE_COMPATIBILITY"),
    ).toBe(true);
  });
  it("treats old inventories without references as incomplete evidence", () => {
    const value = evaluateScopeReadiness(
      graphFromSanitizedInventory([
        { kind: "Deployment", name: "api", namespace: "app" },
      ]),
      selected,
    );
    expect(value.issues.map((i) => i.type)).toContain("COVERAGE_UNKNOWN");
  });
});
