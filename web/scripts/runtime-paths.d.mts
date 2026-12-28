export function resolveRepositoryPython(
  repositoryRoot: string,
  options?: {
    environment?: NodeJS.ProcessEnv;
    platform?: string;
  },
): string;
export function nextCli(frontendRoot: string): string;
export function fixtureEnvironment(
  repositoryRoot: string,
  python: string,
  temporaryRoot: string,
  environment?: NodeJS.ProcessEnv,
): NodeJS.ProcessEnv;
