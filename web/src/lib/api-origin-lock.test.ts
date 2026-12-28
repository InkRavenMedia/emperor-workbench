import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

type FetchFn = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

type ClientEnv = {
  apiUrl?: string;
  allowedOrigins?: string;
};

function fakeResponse() {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    json: () => Promise.resolve({ status: "ok" }),
  } as unknown as Response;
}

async function importApiClient({
  apiUrl = "",
  allowedOrigins = "",
}: ClientEnv = {}) {
  vi.resetModules();
  vi.stubEnv("NEXT_PUBLIC_WORKBENCH_API_URL", apiUrl);
  vi.stubEnv("NEXT_PUBLIC_WORKBENCH_API_ALLOWED_ORIGINS", allowedOrigins);
  const [runtime, actions] = await Promise.all([
    import("@/lib/api/_connection-runtime"),
    import("@/features/workbench/providers/_workbench-connection-actions"),
  ]);
  const environment = {
    queryClient: new QueryClient(),
    resetProtectedState: () => undefined,
  };
  return {
    ...runtime,
    signIn: (token: string) => actions.signIn(environment, token),
    useApiBaseUrl: (url: string) => actions.useApiBaseUrl(environment, url),
  };
}

type ConnectionRuntime = Awaited<ReturnType<typeof importApiClient>>;

async function useRuntimeApiBaseUrl(runtime: ConnectionRuntime, url: string) {
  const outcome = await runtime.useApiBaseUrl(url);
  if (!outcome.ok) {
    throw new Error(outcome.message);
  }
  return runtime.getWorkbenchConnectionRuntimeSnapshot().apiBaseUrl;
}

async function useRuntimeAuthToken(runtime: ConnectionRuntime, token: string) {
  const outcome = await runtime.signIn(token);
  if (!outcome.ok) {
    throw new Error(outcome.message);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  vi.resetModules();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("Workbench API origin lock", () => {
  it("locks installed requests to this page and ignores saved credentials", async () => {
    vi.stubEnv("WORKBENCH_STATIC_EXPORT", "1");
    const fetchMock = vi.fn<FetchFn>(() => Promise.resolve(fakeResponse()));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importApiClient({
      apiUrl: "https://other.example.test",
      allowedOrigins: "https://other.example.test",
    });
    window.localStorage.setItem(
      client.WORKBENCH_API_BASE_URL_STORAGE_KEY,
      "https://other.example.test",
    );
    window.sessionStorage.setItem(client.WORKBENCH_AUTH_TOKEN_STORAGE_KEY, "old");
    expect(client.loadWorkbenchConnectionRuntime()).toMatchObject({
      apiBaseUrl: window.location.origin,
      hasAuthToken: false,
    });
    await expect(
      useRuntimeApiBaseUrl(client, "https://other.example.test"),
    ).rejects.toThrow(/selected by its Emperor project/);
    await expect(
      useRuntimeApiBaseUrl(client, window.location.origin + "/another"),
    ).rejects.toThrow(/selected by its Emperor project/);

    const health = await import("@/lib/api/health");
    await health.fetchHealth();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(window.location.origin + "/health");
    expect(init).toMatchObject({ mode: "same-origin", redirect: "error" });
    expect(new Headers(init?.headers).has("authorization")).toBe(false);

    await useRuntimeAuthToken(client, "fresh");
    await health.fetchHealth();
    const sentHeaders = new Headers(fetchMock.mock.calls[1][1]?.headers);
    expect(sentHeaders.get("authorization")).toBe("Bearer fresh");
    expect(
      window.sessionStorage.getItem(client.WORKBENCH_AUTH_TOKEN_STORAGE_KEY),
    ).toBe("old");
    expect(client.loadWorkbenchConnectionRuntime().hasAuthToken).toBe(false);
  });

  it("keeps installed target selections local to the open page", async () => {
    vi.stubEnv("WORKBENCH_STATIC_EXPORT", "1");
    const targets = await import("@/features/workbench/state/target/target-selection-storage");
    const selection = {
      selectedModelType: "linears",
      selectedModel: "linear",
      selectedPreset: "baseline",
      selectedTargetMode: "snapshot",
      selectedSnapshotId: "other-project",
    } as const;
    const key = targets.TARGET_SELECTION_STORAGE_KEY;
    window.localStorage.setItem(key, JSON.stringify(selection));
    expect(targets.getPersistedTargetSelectionSnapshot()).toBeNull();
    const local = { ...selection, selectedSnapshotId: "local" };
    targets.setPersistedTargetSelection(local);
    expect(targets.getPersistedTargetSelectionSnapshot()).toEqual(local);
    expect(window.localStorage.getItem(key)).toBe(JSON.stringify(selection));
  });

  it("keeps the launcher-selected development API on its own port", async () => {
    vi.stubEnv("NEXT_PUBLIC_WORKBENCH_PROJECT_BOUND", "1");
    const apiUrl = "http://127.0.0.1:49100";
    const stale = "http://127.0.0.1:9999";
    const runtime = await importApiClient({ apiUrl, allowedOrigins: stale });
    window.localStorage.setItem(runtime.WORKBENCH_API_BASE_URL_STORAGE_KEY, stale);
    expect(runtime.loadWorkbenchConnectionRuntime().apiBaseUrl).toBe(apiUrl);
    await expect(useRuntimeApiBaseUrl(runtime, stale)).rejects.toThrow(
      /selected by its Emperor project/,
    );
    const fetchMock = vi.fn<FetchFn>(() => Promise.resolve(fakeResponse()));
    vi.stubGlobal("fetch", fetchMock);
    const health = await import("@/lib/api/health");
    await health.fetchHealth();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(apiUrl + "/health");
    expect(init?.mode).not.toBe("same-origin");
    expect(init?.redirect).toBe("error");
  });

  it("rejects a project-bound build missing the selected API", async () => {
    vi.stubEnv("NEXT_PUBLIC_WORKBENCH_PROJECT_BOUND", "1");
    const client = await importApiClient();
    expect(() => client.captureWorkbenchConnectionRequest("/health")).toThrow(
      /NEXT_PUBLIC_WORKBENCH_API_URL must be an absolute/,
    );
  });

  it("keeps local development runtime API switching unlocked by default", async () => {
    const client = await importApiClient();

    const apiBaseUrl = await useRuntimeApiBaseUrl(
      client,
      " https://api.example.test/workbench/// ",
    );

    expect(apiBaseUrl).toBe("https://api.example.test/workbench");
    expect(client.getWorkbenchConnectionRuntimeSnapshot().apiBaseUrl).toBe(
      "https://api.example.test/workbench",
    );
    expect(
      window.localStorage.getItem(client.WORKBENCH_API_BASE_URL_STORAGE_KEY),
    ).toBe("https://api.example.test/workbench");
  });

  it("locks hosted builds to the configured non-local API origin by default", async () => {
    const client = await importApiClient({
      apiUrl: "https://api.example.test/workbench",
    });

    expect(client.WORKBENCH_API_BASE_URL).toBe("https://api.example.test/workbench");
    window.localStorage.setItem(
      client.WORKBENCH_API_BASE_URL_STORAGE_KEY,
      "https://other-api.example.test/workbench",
    );

    expect(client.loadWorkbenchConnectionRuntime().apiBaseUrl).toBe(
      "https://api.example.test/workbench",
    );
    expect(
      window.localStorage.getItem(client.WORKBENCH_API_BASE_URL_STORAGE_KEY),
    ).toBeNull();
    await expect(
      useRuntimeApiBaseUrl(
        client,
        "https://other-api.example.test/workbench",
      ),
    ).rejects.toThrow(/not allowed by this build/i);
  });

  it("honors an explicit hosted API origin allowlist", async () => {
    const client = await importApiClient({
      apiUrl: "https://api.example.test/workbench",
      allowedOrigins: JSON.stringify([
        "https://api.example.test",
        "https://backup-api.example.test",
      ]),
    });

    await expect(
      useRuntimeApiBaseUrl(client, "https://backup-api.example.test/v2"),
    ).resolves.toBe("https://backup-api.example.test/v2");
    await expect(
      useRuntimeApiBaseUrl(client, "https://other-api.example.test"),
    ).rejects.toThrow(/allowed origins: https:\/\/api\.example\.test/i);
  });

  it("honors one explicitly allowed hosted origin", async () => {
    const client = await importApiClient({
      apiUrl: "https://api.example.test/workbench",
      allowedOrigins: "https://backup-api.example.test",
    });

    await expect(
      useRuntimeApiBaseUrl(client, "https://backup-api.example.test/v2"),
    ).resolves.toBe("https://backup-api.example.test/v2");
    await expect(
      useRuntimeApiBaseUrl(client, "https://api.example.test/workbench"),
    ).rejects.toThrow(/not allowed/i);
  });

  it("rejects URL user information before persistence or network activity", async () => {
    const fetchMock = vi.fn<FetchFn>(() => Promise.resolve(fakeResponse()));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importApiClient();

    expect(
      client.validateWorkbenchApiBaseUrl(
        "https://operator:secret@api.example.test/workbench",
      ),
    ).toMatchObject({ ok: false });
    await expect(
      useRuntimeApiBaseUrl(
        client,
        "https://operator:secret@api.example.test/workbench",
      ),
    ).rejects.toThrow(/without credentials/i);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(window.localStorage.length).toBe(0);
  });

  it("fails closed when the configured hosted API URL is invalid", async () => {
    const fetchMock = vi.fn<FetchFn>(() => Promise.resolve(fakeResponse()));
    vi.stubGlobal("fetch", fetchMock);
    await importApiClient({ apiUrl: "not-an-absolute-url" });
    const health = await import("@/lib/api/health");

    await expect(health.fetchHealth()).rejects.toThrow(
      /NEXT_PUBLIC_WORKBENCH_API_URL must be an absolute/i,
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not call fetch when the configured API origin is outside the explicit allowlist", async () => {
    const fetchMock = vi.fn<FetchFn>(() => Promise.resolve(fakeResponse()));
    vi.stubGlobal("fetch", fetchMock);

    const runtime = await importApiClient({
      apiUrl: "https://api.example.test/workbench",
      allowedOrigins: "https://allowed-api.example.test",
    });
    const health = await import("@/lib/api/health");
    await useRuntimeAuthToken(runtime, "hosted-secret");

    await expect(health.fetchHealth()).rejects.toThrow(
      /origin https:\/\/api\.example\.test is not allowed/i,
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
