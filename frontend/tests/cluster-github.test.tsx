import {
  beginGitHubReturn,
  readGitHubReturn,
} from "@/modules/cluster-management/github-authorization";
import { StrictMode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import GitHubAppCallbackPage from "@/app/(workspace)/github/callback/page";

const { replace, complete, params } = vi.hoisted(() => ({
  replace: vi.fn(),
  complete: vi.fn(),
  params: new URLSearchParams(),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
  useSearchParams: () => params,
}));
vi.mock("@/modules/cluster-management/service", () => ({
  clusters: { completeGitHubAuthorization: complete },
}));
vi.mock("@/shared/components/ui", () => ({
  PageHeading: () => null,
  Loading: () => null,
  ErrorNotice: ({ error }: { error: Error }) => <p>{error.message}</p>,
}));

const key = "navigan.github.authorization";
const state = "a".repeat(43);
function setup(overrides = {}) {
  sessionStorage.setItem(
    key,
    JSON.stringify({
      state,
      stage: "owner",
      installationId: 12,
      clusterId: "CLU-test",
      version: 3,
      expiresAt: Date.now() + 60000,
      ...overrides,
    }),
  );
}
function show() {
  render(
    <StrictMode>
      <GitHubAppCallbackPage />
    </StrictMode>,
  );
}
describe("GitHub return", () => {
  beforeEach(() => {
    setup();
    for (const k of Array.from(params.keys())) params.delete(k);
    params.set("state", state);
    params.set("code", "example-code");
    complete.mockResolvedValue({});
  });
  it("completes once and returns to the original cluster", async () => {
    show();
    await waitFor(() =>
      expect(replace).toHaveBeenCalledWith("/clusters/CLU-test"),
    );
    expect(complete).toHaveBeenCalledExactlyOnceWith(
      "CLU-test",
      3,
      state,
      12,
      "example-code",
    );
    expect(sessionStorage.getItem(key)).toBeNull();
  });
  it.each([
    "missing",
    "bad-json",
    "path",
    "expired",
    "duplicate",
    "cancelled",
    "zero",
    "unsafe",
    "wrong-state",
    "duplicate-state",
    "missing-code",
    "duplicate-code",
    "bad-code",
    "old-session",
  ])("rejects %s", async (scenario) => {
    if (scenario === "missing-code") params.delete("code");
    if (scenario === "duplicate-code") params.append("code", "different");
    if (scenario === "bad-code") params.set("code", "b&c");
    if (scenario === "old-session") setup({ stage: undefined });
    if (scenario === "missing") sessionStorage.removeItem(key);
    if (scenario === "bad-json") sessionStorage.setItem(key, "{");
    if (scenario === "path") setup({ clusterId: "CLU-../x" });
    if (scenario === "expired") setup({ expiresAt: Date.now() - 1 });
    if (scenario === "duplicate") params.append("installation_id", "13");
    if (scenario === "cancelled") params.set("error", "access_denied");
    if (scenario === "zero") params.set("installation_id", "0");
    if (scenario === "unsafe")
      params.set("installation_id", "9007199254740992");
    if (scenario === "wrong-state") params.set("state", "b".repeat(43));
    if (scenario === "duplicate-state") params.append("state", state);
    show();
    expect(await screen.findByRole("link")).toBeInTheDocument();
    expect(complete).not.toHaveBeenCalled();
    expect(replace).not.toHaveBeenCalled();
    if (scenario.endsWith("state"))
      expect(sessionStorage.getItem(key)).toBeTruthy();
  });
  it("offers a fresh start after a failed callback", async () => {
    complete.mockRejectedValueOnce(new Error("Organization mismatch"));
    show();
    expect(await screen.findByRole("link")).toHaveAttribute(
      "href",
      "/clusters/CLU-test",
    );
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(replace).not.toHaveBeenCalled();
  });
});

const ownerState = "b".repeat(43);
function authorization() {
  const url = new URL("https://github.com/login/oauth/authorize");
  url.searchParams.set(
    "redirect_uri",
    window.location.origin + "/github/callback",
  );
  url.searchParams.set("state", ownerState);
  url.searchParams.set("client_id", "test-id");
  url.searchParams.set("code_challenge", "test-value");
  url.searchParams.set("code_challenge_method", "S256");
  return {
    organization: "sample",
    repositoryName: "demo",
    state,
    ownerState,
    expiresInSeconds: 900,
    authorizationUrl:
      "https://github.com/apps/test-app/installations/new?state=" + state,
    ownerAuthorizationUrl: url.href,
  };
}

describe("Owner sign-in transitions", () => {
  beforeEach(() => sessionStorage.clear());
  it("keeps the original deadline across install and owner sign-in and never stores the code", () => {
    const flow = authorization();
    expect(beginGitHubReturn("CLU-test", 1, flow)).toEqual(
      flow.authorizationUrl,
    );
    const original = JSON.parse(sessionStorage.getItem(key)!);
    const next = readGitHubReturn(
      new URLSearchParams({ state, installation_id: "21" }),
      vi.fn(),
    );
    expect(next).toEqual({
      stage: "sign-in",
      next: flow.ownerAuthorizationUrl,
    });
    expect(JSON.parse(sessionStorage.getItem(key)!)).toMatchObject({
      expiresAt: original.expiresAt,
      state: ownerState,
      installationId: 21,
    });
    expect(() =>
      readGitHubReturn(
        new URLSearchParams({ state, code: "injected" }),
        vi.fn(),
      ),
    ).toThrow(/does not match/);
    const callback = new URLSearchParams({ state: ownerState, code: "once" });
    expect(readGitHubReturn(callback, vi.fn())).toMatchObject({
      stage: "owner",
      code: "once",
      installationId: 21,
    });
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(() => readGitHubReturn(callback, vi.fn())).toThrow(/missing/);
  });
  it("uses an existing installation without modifying its settings", () => {
    const flow = authorization();
    expect(
      beginGitHubReturn("CLU-test", 1, {
        ...flow,
        state: ownerState,
        installationId: 12,
        authorizationUrl: flow.ownerAuthorizationUrl,
      }),
    ).toEqual(flow.ownerAuthorizationUrl);
    expect(JSON.parse(sessionStorage.getItem(key)!)).toMatchObject({
      stage: "owner",
      installationId: 12,
    });
  });
  it.each([
    "https://github.com.invalid/login/oauth/authorize",
    "https://example.com/",
    "javascript:alert(1)",
    "https://github.com/login/oauth/authorize?state=other",
  ])("refuses an unsafe sign-in target %s", (target) => {
    expect(() =>
      beginGitHubReturn("CLU-test", 1, {
        ...authorization(),
        ownerAuthorizationUrl: target,
      }),
    ).toThrow();
    expect(sessionStorage.getItem(key)).toBeNull();
  });
  it.each([
    "",
    "0",
    "-1",
    "01",
    "1e3",
    "9007199254740992",
    "12&installation_id=13",
    "12&code=no",
  ])("refuses malformed installation returns %s", (value) => {
    beginGitHubReturn("CLU-test", 1, authorization());
    expect(() =>
      readGitHubReturn(
        new URLSearchParams("state=" + state + "&installation_id=" + value),
        vi.fn(),
      ),
    ).toThrow(/incomplete/);
    expect(sessionStorage.getItem(key)).toBeNull();
  });
});
