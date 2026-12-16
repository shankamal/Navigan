// @vitest-environment node
import { expect, it } from "vitest";
import { isAllowedRoute } from "@/shared/api/proxy";
const base = ["migrations", `MIG-${"a".repeat(32)}`, "validation-plans"];
const plan = `VAL-${"b".repeat(32)}`;
it.each([
  ["GET", base],
  ["POST", base],
  ["GET", [...base, plan]],
  ["POST", [...base, plan, "cancel"]],
  ["POST", [...base, plan, "execute"]],
  ["POST", [...base, plan, "approve"]],
  ["POST", [...base, plan, "submit"]],
  ["POST", [...base, plan, "staging-preflight"]],
  ["POST", [...base, plan, "staging-submit"]],
  ["POST", [...base, plan, "staging-approve"]],
  ["POST", [...base, plan, "staging-execute"]],
  ["POST", [...base, plan, "staging-cancel"]],
  ["POST", [...base, plan, "staging-verify"]],
])("allows scoped validation route %s %j", (method, path) => {
  expect(isAllowedRoute(method as string, path as string[])).toBe(true);
});
it.each([
  ["DELETE", base],
  ["GET", [...base, plan, "execute"]],
  ["GET", [...base, plan, "staging-execute"]],
  ["POST", [...base, plan, "staging-delete"]],
  ["POST", [...base, "VAL-invalid", "staging-approve"]],
  ["POST", [...base, "VAL-invalid", "approve"]],
  ["GET", [...base, "VAL-invalid"]],
  ["POST", [...base, plan, "cancel", "extra"]],
])("rejects unsupported validation route %s %j", (method, path) => {
  expect(isAllowedRoute(method as string, path as string[])).toBe(false);
});
