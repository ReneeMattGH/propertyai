import type { NextConfig } from "next";

// The admin dashboard talks to the client website's founder API (/api/ops/...)
// through this app, server-side, so the browser stays on one address. The
// founder's own sign-in token is forwarded and checked by the website.
const WEBSITE_URL = (process.env.CRESTION_WEBSITE_URL || "http://127.0.0.1:3100").replace(/\/$/, "");

const nextConfig: NextConfig = {
  async rewrites() {
    return [
      { source: "/portal-api/ops/:path*", destination: `${WEBSITE_URL}/api/ops/:path*` },
      { source: "/portal-catalogue.json", destination: `${WEBSITE_URL}/catalogue.json` },
    ];
  },
  async redirects() {
    // The admin dashboard opens on the project list.
    return [{ source: "/", destination: "/ops", permanent: false }];
  },
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
