import { installedWorkbench } from "@/lib/installation";
import { Providers } from "./providers";
import { WorkbenchApp } from "@/features/workbench/components/workbench-app";
import { parseWorkbenchWorkspace } from "@/types/workbench";

export default async function Page({ searchParams }: PageProps<"/">) {
  // The installed page is shared by every URL. Its location store reads the
  // browser query on hydration and observes subsequent history navigation.
  const params = installedWorkbench ? {} : await searchParams;
  const workspaceValue = Array.isArray(params.workspace)
    ? params.workspace[0]
    : params.workspace;
  const initialWorkspace = parseWorkbenchWorkspace(workspaceValue);
  return (
    <Providers>
      <WorkbenchApp initialWorkspace={initialWorkspace} />
    </Providers>
  );
}
