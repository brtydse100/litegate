import { defineConfig } from "@playwright/test";
import base from "./playwright.sso.config";

// The real-SSO harness (organization budgets are always enforced), for
// restarts that lose the database (a deployment without persistent storage).
export default defineConfig({
  ...base,
  testMatch: [
    "sso-restart.spec.ts",
    "sso-budget-authority.spec.ts",
    "sso-large-org.spec.ts",
  ],
});
