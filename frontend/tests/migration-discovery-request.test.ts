import { expect, it, vi } from "vitest";
import { migrations } from "@/modules/migration-management/service";

const post = vi.hoisted(() => vi.fn());

vi.mock("@/shared/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/shared/api/client")>()),
  apiClient: { post },
}));

it("sends a fresh idempotency key and the current version for each discovery action", async () => {
  const migration = {
    migrationId: "MIG-demo",
    customerId: "CUS-demo",
    name: "Discovery",
    version: 8,
    status: "INVENTORY_DISCOVERING",
    sourceConfiguration: {},
    targetConfiguration: {},
    migrationScope: {},
  };
  post.mockResolvedValue({ data: migration });

  await expect(migrations.discover("MIG-demo", 7)).resolves.toEqual(migration);
  await migrations.discover("MIG-demo", 9, "test-connector-token");

  expect(post).toHaveBeenCalledTimes(2);
  const keys = post.mock.calls.map(([url, body, config], index) => {
    const version = index === 0 ? 7 : 9;
    expect(url).toBe("/migrations/MIG-demo/discover");
    expect(body).toEqual({
      version,
      reason: "Begin read-only source discovery",
      connectorToken: index === 0 ? undefined : "test-connector-token",
    });
    expect(config.headers["If-Match"]).toBe(String(version));
    const key = config.headers["Idempotency-Key"];
    expect(key).toMatch(/^[A-Za-z0-9._:-]{1,128}$/);
    return key;
  });
  expect(keys[0]).not.toBe(keys[1]);
});
