import { defineConfig } from "@playwright/test";
import base from "./playwright.sso.config";

// The real-SSO harness (organization budgets are always enforced), for
// restarts that lose the database (a deployment without persistent storage).
// Team budgets and per-user limits come only from configuration, so these
// tests use a hierarchy file that sets them.
const budgets = "../deploy/docker-compose/sso/organization-budgets.json";

export default defineConfig({
  ...base,
  webServer: (Array.isArray(base.webServer) ? base.webServer : []).map(
    (server) => ({
      ...server,
      env: { ...server.env, ORGANIZATION_HIERARCHY_FILE: budgets },
    }),
  ),
  testMatch: [
    "sso-restart.spec.ts",
    "sso-budget-authority.spec.ts",
    "sso-large-org.spec.ts",
  ],
});
