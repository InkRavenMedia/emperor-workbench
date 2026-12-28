import type { NextConfig } from "next";

const staticExport = process.env.WORKBENCH_STATIC_EXPORT === "1";

const nextConfig: NextConfig = {
  ...(staticExport ? { output: "export" } : {}),
  env: { WORKBENCH_STATIC_EXPORT: staticExport ? "1" : "0" },
  reactStrictMode: true,
  poweredByHeader: false,
  reactCompiler: true,
  typedRoutes: true,
  turbopack: { root: __dirname },
  experimental: {
    // Cached loader paths can survive a workspace-root change and break HMR.
    turbopackFileSystemCacheForDev: false,
  },
};

export default nextConfig;
