import { z } from "zod";

const key = "navigan.github.authorization";
const nonce = z.string().regex(/^[a-zA-Z0-9_-]{43}$/);
const id = z.number().int().positive();
const pending = z.object({
  clusterId: z.string().regex(/^CLU-[A-Za-z0-9-]{1,46}$/),
  version: id,
  state: nonce,
  expiresAt: id,
});
const session = z.discriminatedUnion("stage", [
  pending.extend({
    stage: z.literal("install"),
    ownerState: nonce,
    ownerAuthorizationUrl: z.string(),
  }),
  pending.extend({ stage: z.literal("owner"), installationId: id }),
]);
type Authorization = {
  authorizationUrl: string;
  state: string;
  expiresInSeconds: number;
  organization: string;
  repositoryName: string;
  installationId?: number;
  ownerState?: string;
  ownerAuthorizationUrl?: string;
};

function validatedUrl(raw: string, state: string, install = false) {
  const url = new URL(raw);
  const query = url.searchParams;
  if (
    url.origin !== "https://github.com" ||
    url.username ||
    url.password ||
    url.hash ||
    query.getAll("state").length !== 1 ||
    query.get("state") !== state ||
    (install
      ? !/^\/apps\/[\w-]+\/installations\/new$/.test(url.pathname)
      : url.pathname !== "/login/oauth/authorize" ||
        query.getAll("redirect_uri").length !== 1 ||
        query.get("redirect_uri") !==
          window.location.origin + "/github/callback" ||
        query.get("code_challenge_method") !== "S256" ||
        !query.get("code_challenge") ||
        !query.get("client_id"))
  )
    throw new Error(
      "Check the configured GitHub sign-in and return addresses.",
    );
  return url.href;
}

export function beginGitHubReturn(
  clusterId: string,
  version: number,
  authorization: Authorization,
) {
  const {
    state,
    ownerState,
    ownerAuthorizationUrl,
    installationId,
    authorizationUrl,
    expiresInSeconds,
  } = authorization;
  const base = {
    clusterId,
    version,
    state,
    expiresAt: Date.now() + Math.min(expiresInSeconds, 900) * 1000,
  };
  const request = session.parse(
    installationId === undefined
      ? { ...base, stage: "install", ownerState, ownerAuthorizationUrl }
      : { ...base, stage: "owner", installationId },
  );
  if (request.stage === "install") {
    validatedUrl(request.ownerAuthorizationUrl, request.ownerState);
    if (request.ownerState === state)
      throw new Error("Restart GitHub sign-in.");
  }
  const next = validatedUrl(
    authorizationUrl,
    state,
    request.stage === "install",
  );
  sessionStorage.setItem(key, JSON.stringify(request));
  return next;
}

export function readGitHubReturn(
  params: Pick<URLSearchParams, "getAll" | "has">,
  onMatch: (clusterId: string) => void,
) {
  let request;
  try {
    request = session.parse(JSON.parse(sessionStorage.getItem(key) ?? "null"));
  } catch {
    throw new Error("This GitHub connection session is missing or incomplete.");
  }
  const states = params.getAll("state");
  if (states.length !== 1 || request.state !== states[0])
    throw new Error(
      "This GitHub return does not match the current connection request.",
    );
  onMatch(request.clusterId);
  sessionStorage.removeItem(key);
  if (request.expiresAt <= Date.now())
    throw new Error("The GitHub connection session expired.");
  if (params.has("error"))
    throw new Error("GitHub sign-in was cancelled or denied.");
  const ids = params.getAll("installation_id");
  const codes = params.getAll("code");
  if (request.stage === "install") {
    const installationId = Number(ids[0]);
    if (
      codes.length ||
      ids.length !== 1 ||
      !/^[1-9][0-9]*$/.test(ids[0]) ||
      !Number.isSafeInteger(installationId)
    )
      throw new Error("GitHub installation was cancelled or incomplete.");
    const next = validatedUrl(
      request.ownerAuthorizationUrl,
      request.ownerState,
    );
    sessionStorage.setItem(
      key,
      JSON.stringify({
        stage: "owner",
        installationId,
        clusterId: request.clusterId,
        version: request.version,
        expiresAt: request.expiresAt,
        state: request.ownerState,
      }),
    );
    return { stage: "sign-in", next } as const;
  }
  if (
    ids.length ||
    codes.length !== 1 ||
    !/^[A-Za-z0-9._-]{1,512}$/.test(codes[0])
  )
    throw new Error(
      "GitHub did not return a valid owner sign-in. Please reconnect.",
    );
  return { ...request, code: codes[0] };
}
