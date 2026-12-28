import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fixtureEnvironment, nextCli, resolveRepositoryPython } from "./runtime-paths.mjs";

function projectFixture(t) {
  const project = realpathSync(mkdtempSync(join(tmpdir(), "emperor project ")));
  t.after(() => rmSync(project, { recursive: true, force: true }));
  const app = join(project, "apps", "workbench");
  mkdirSync(app, { recursive: true });
  const release = "f".repeat(32);
  const register = (overrides = {}) => writeFileSync(
    join(app, "install.json"),
    JSON.stringify({ project, release, developmentSource: null, ...overrides }),
  );
  const environment = { EMPEROR_PROJECT_ROOT: project };
  return { app, environment, register, release };
}

test("the browser fixture runs in the registered Workbench release", (t) => {
  const { app, environment, register, release } = projectFixture(t);
  register();
  for (const [platform, interpreter] of [
    ["linux", "bin/python"],
    ["darwin", "bin/python"],
    ["win32", "Scripts/python.exe"],
  ]) {
    const expected = join(app, "releases", release, "venv", interpreter);
    mkdirSync(dirname(expected), { recursive: true });
    writeFileSync(expected, "");
    assert.equal(resolveRepositoryPython(".", { environment, platform }), expected);
  }
});

test("a missing or stale registration never falls back to another Python", (t) => {
  const { environment, register } = projectFixture(t);
  assert.throws(() => resolveRepositoryPython(".", { environment: {} }), /EMPEROR_PROJECT_ROOT/);
  assert.throws(() => resolveRepositoryPython(".", { environment }));
  register({ project: "another" });
  assert.throws(() => resolveRepositoryPython(".", { environment }), /mismatched/);
  register({ release: "../another" });
  assert.throws(() => resolveRepositoryPython(".", { environment }), /Invalid/);
  register();
  assert.throws(() => resolveRepositoryPython(".", { environment }));
  assert.equal(
    resolveRepositoryPython(".", {
      environment: { ...environment, WORKBENCH_E2E_PYTHON: process.execPath },
    }),
    process.execPath,
  );
});

test("Next resolves to its JavaScript CLI instead of a platform shim", () => {
  assert.match(nextCli("frontend"), /next[\\/]dist[\\/]bin[\\/]next$/);
});

test("the unbound fixture never inherits host credentials or a stale adapter", (t) => {
  const { app, environment } = projectFixture(t);
  const adapter = join(
    environment.EMPEROR_PROJECT_ROOT, "torchenv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
  mkdirSync(dirname(adapter), { recursive: true });
  writeFileSync(adapter, "");
  const env = fixtureEnvironment(".", "app-python", app, {
    ...environment,
    EMPEROR_PROJECT_ADAPTER_COMMAND: "other-project",
    WORKBENCH_PROJECT_ROOT: "other-project",
    WORKBENCH_API_TOKEN: "private",
    PYTHONPATH: "other-project",
  });
  assert.equal(env.EMPEROR_PROJECT_ADAPTER_COMMAND, "'" + adapter + "' -I -B -m models.adapter_cli");
  assert.equal(env.WORKBENCH_PROJECT_ROOT, undefined);
  assert.equal(env.WORKBENCH_API_TOKEN, undefined);
  assert.equal(env.PYTHONPATH, undefined);
  assert.equal(env.TMPDIR, app);
});
