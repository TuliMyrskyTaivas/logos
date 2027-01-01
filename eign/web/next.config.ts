import type { NextConfig } from "next";

// The frontend can be mounted under a sub-path (e.g. /eign behind nginx).
const rawBasePath = (process.env.EIGN_BASE_PATH ?? "").trim().replace(/\/+$/, "");
const basePath = rawBasePath === "" || rawBasePath === "/" ? "" : rawBasePath;

const nextConfig: NextConfig = {
  // The container runs `node server.js` from the standalone bundle.
  output: "standalone",
  reactStrictMode: true,
  basePath,
  // Expose the base path to browser code (raw fetch calls are not prefixed by
  // Next.js automatically, unlike links and the router).
  env: {
    NEXT_PUBLIC_BASE_PATH: basePath,
  },
  async redirects() {
    return [
      {
        source: "/",
        destination: "/portfolio/summary",
        permanent: false,
      },
    ];
  },
};

export default nextConfig;
