import { lstatSync, readFileSync, realpathSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

function checkedPython(candidate) {
  // Keep the venv path intact. Its Python executable may itself be a symlink.
  if (!statSync(candidate, { throwIfNoEntry: false })?.isFile()) {
    throw new Error("Missing Workbench interpreter at " + candidate);
  }
  return candidate;
}

export function resolveRepositoryPython(
  repositoryRoot,
  { environment = process.env, platform = process.platform } = {},
) {
  if (environment.WORKBENCH_E2E_PYTHON) {
    return checkedPython(resolve(environment.WORKBENCH_E2E_PYTHON));
  }
  if (!environment.EMPEROR_PROJECT_ROOT) {
    throw new Error("Set EMPEROR_PROJECT_ROOT or WORKBENCH_E2E_PYTHON for the backend fixture.");
  }
  const project = realpathSync(resolve(repositoryRoot, environment.EMPEROR_PROJECT_ROOT));
  const app = join(project, "apps", "workbench");
  const file = join(app, "install.json");
  if (realpathSync(file) !== file || !lstatSync(file).isFile()) {
    throw new Error("Expected a project-local Workbench registration at " + file);
  }
  const registration = JSON.parse(readFileSync(file, "utf8"));
  if (
    registration?.project !== project ||
    typeof registration.release !== "string" ||
    !/^[0-9a-f]{32}$/.test(registration.release)
  ) {
    throw new Error("Invalid or mismatched Workbench registration at " + file);
  }
  const release = join(app, "releases", registration.release);
  if (registration.developmentSource != null && registration.developmentSource !== release) {
    throw new Error("Workbench development source belongs to another release.");
  }
  const bin = join(release, "venv", platform === "win32" ? "Scripts" : "bin");
  if (realpathSync(bin) !== bin) {
    throw new Error("Expected a project-local Workbench environment at " + bin);
  }
  return checkedPython(join(bin, platform === "win32" ? "python.exe" : "python"));
}

export function nextCli(frontendRoot) {
  return join(frontendRoot, "node_modules", "next", "dist", "bin", "next");
}

export function fixtureEnvironment(repositoryRoot, python, temporaryRoot, env = process.env) {
  const clean = Object.fromEntries(
    Object.entries(env).filter(([key]) =>
      !key.startsWith("WORKBENCH_") && !key.startsWith("EMPEROR_PROJECT_") &&
      !["PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH"].includes(key),
    ),
  );
  const adapter = env.EMPEROR_PROJECT_ROOT && !env.WORKBENCH_E2E_PYTHON
    ? checkedPython(resolve(
        repositoryRoot, env.EMPEROR_PROJECT_ROOT, "torchenv",
        process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
      ))
    : python;
  // ProjectAdapterClient parses this command with shlex.split, including on Windows.
  const quotedPython = "'" + adapter.replaceAll("'", "'\\''") + "'";
  return {
    ...clean,
    EMPEROR_PROJECT_ADAPTER_COMMAND: quotedPython + " -I -B -m models.adapter_cli",
    PYTHONDONTWRITEBYTECODE: "1",
    PYTHONNOUSERSITE: "1",
    TMPDIR: temporaryRoot,
    TMP: temporaryRoot,
    TEMP: temporaryRoot,
    MPLCONFIGDIR: join(temporaryRoot, "matplotlib"),
    XDG_CACHE_HOME: join(temporaryRoot, "cache"),
  };
}
