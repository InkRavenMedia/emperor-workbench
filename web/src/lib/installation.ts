// Provided by next.config.ts at build time. An installed UI always belongs to
// the API serving this page, even when a different project reused its port.
export const installedWorkbench = process.env.WORKBENCH_STATIC_EXPORT === "1";

// The Emperor dev launcher selects its API too, on a separate loopback port.
export const projectBound =
  installedWorkbench || process.env.NEXT_PUBLIC_WORKBENCH_PROJECT_BOUND === "1";
