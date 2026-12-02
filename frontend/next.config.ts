import path from "node:path";
import type { NextConfig } from "next";

// The admin dashboard talks to the client website's founder API (/api/ops/...)
// through this app, server-side, so the browser stays on one address. The
// founder's own sign-in token is forwarded and checked by the website.
const WEBSITE_URL = (process.env.CRESTION_WEBSITE_URL || "http://127.0.0.1:3100").replace(/\/$/, "");

// The founder's QA view uses the client website's own 3D viewer
// (src/components/portal/DeliveredWorld.tsx in the WorldSmith folder this app
// sits in), so the founder checks the model with exactly what the client gets:
// walkthrough, dollhouse, floors, exterior. The bundler root is widened to that
// folder, and React is pinned to this app's copy so only one React runs.
const WORLDSMITH_ROOT = path.resolve(process.cwd(), "../..");

const nextConfig: NextConfig = {
  async rewrites() {
    return [
      { source: "/portal-api/ops/:path*", destination: `${WEBSITE_URL}/api/ops/:path*` },
      { source: "/portal-catalogue.json", destination: `${WEBSITE_URL}/catalogue.json` },
      // Sky images the website's viewer loads by absolute path.
      { source: "/hdri/:path*", destination: `${WEBSITE_URL}/hdri/:path*` },
    ];
  },
  async redirects() {
    // The admin dashboard opens on the project list.
    return [{ source: "/", destination: "/ops", permanent: false }];
  },
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    root: WORLDSMITH_ROOT,
    // Relative paths only: Turbopack cannot resolve absolute Windows paths here.
    resolveAlias: {
      react: "./node_modules/react",
      "react/jsx-runtime": "./node_modules/react/jsx-runtime.js",
      "react/jsx-dev-runtime": "./node_modules/react/jsx-dev-runtime.js",
      "react-dom": "./node_modules/react-dom",
    },
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
