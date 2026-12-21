import { expect, test, type Page } from "@playwright/test";
import { openGroup } from "./organizationPanel";

// Real Keycloak, real LiteLLM and the real backend with enforced budgets.
// Team budgets come only from configuration (organization-budgets.json:
// Engineering $100, Core $60, Platform $40): nobody changes them in the UI or
// through the API, also not a system administrator. Owners set people's amounts.
const origin = "http://127.0.0.1:4176";
const password = "litegate-sso-test-password";
const headers = { Origin: origin };
const ordinaryUser = "10000000-0000-4000-8000-000000000004";
const teamAdminUser = "10000000-0000-4000-8000-000000000002";

interface Group {
  id: string;
  name: string;
  assigned: number;
}

async function login(page: Page, username: string) {
  await page.goto("/api/auth/login");
  await expect(page).toHaveURL(/127\.0\.0\.1:8082\/realms\/litegate-sso\//);
  await page.locator("#username").fill(username);
  await page.locator("#password").fill(password);
  await page.locator("#kc-login").click();
  await expect(page).toHaveURL(/127\.0\.0\.1:4176\/(?:my-key)?$/, {
    timeout: 30_000,
  });
}

async function view(page: Page) {
  const response = await page.request.get("/api/v1/organization/budgets");
  expect(response.status()).toBe(200);
  return (await response.json()) as { revision: number; groups: Group[] };
}

async function patch(page: Page, path: string, amount: string | null) {
  const { revision } = await view(page);
  return page.request.patch(`/api/v1/organization/budgets${path}`, {
    headers,
    data: { revision, amount },
  });
}

test("nobody changes a configured team budget; owners set people's amounts", async ({
  browser,
}) => {
  const contexts = await Promise.all(
    [0, 1, 2, 3].map(() => browser.newContext({ baseURL: origin })),
  );
  const [system, member, teamAdmin, childAdmin] = await Promise.all(
    contexts.map((context) => context.newPage()),
  );
  try {
    await login(system, "system-admin");
    await login(member, "ordinary-user");
    await login(teamAdmin, "engineering-admin");
    await login(childAdmin, "child-admin");

    // Start without a manual amount for the ordinary user.
    const all = await view(system);
    const engineering = all.groups.find((g) => g.name === "Engineering")!;
    const core = all.groups.find((g) => g.name === "Core")!;
    const platform = all.groups.find((g) => g.name === "Platform")!;
    expect(
      (
        await patch(system, `/groups/${core.id}/users/${ordinaryUser}`, null)
      ).status(),
    ).toBe(200);
    expect([engineering, core, platform].map((g) => g.assigned)).toEqual([
      100, 60, 40,
    ]);

    // UI: every team budget is read-only, also for a system administrator.
    for (const page of [system, teamAdmin]) {
      await page.goto("/organization");
      for (const team of ["Engineering", "Platform"]) {
        const panel = await openGroup(page, team);
        await expect(panel.getByText(/^Set in configuration/)).toBeVisible();
        await expect(page.getByLabel(`${team} group budget`)).toHaveCount(0);
        await expect(
          panel.getByRole("button", { name: "Save changes" }),
        ).toHaveCount(0);
      }
    }

    // API: there is no endpoint that changes a team budget.
    for (const page of [system, teamAdmin, childAdmin])
      for (const group of [engineering, platform])
        expect((await patch(page, `/groups/${group.id}`, "500")).status()).toBe(
          404,
        );

    // The owner is one of Core's people and cannot raise their own amount.
    const selfRaise = await patch(
      teamAdmin,
      `/groups/${core.id}/users/${teamAdminUser}`,
      "60",
    );
    expect(selfRaise.status()).toBe(403);
    expect((await selfRaise.json()).detail).toMatch(/your personal allowance/);
    // Setting a teammate's amount does not change the owner's own share;
    // amounts may add up to more than Core's budget, but one person's may not
    // exceed it.
    const tooHigh = await patch(
      teamAdmin,
      `/groups/${core.id}/users/${ordinaryUser}`,
      "1000",
    );
    expect(tooHigh.status()).toBe(422);
    expect((await tooHigh.json()).detail).toMatch(
      /^\$1,000\.00 is more than the whole budget of Core, which is \$60\.00/,
    );
    for (const amount of ["30", "60", null]) {
      expect(
        (
          await patch(
            teamAdmin,
            `/groups/${core.id}/users/${ordinaryUser}`,
            amount,
          )
        ).status(),
      ).toBe(200);
    }

    // A child-team admin sees their own team's configured budget and cannot
    // reach the people of the parent team's other child teams.
    await childAdmin.goto("/organization");
    const ownPanel = await openGroup(childAdmin, "Platform");
    await expect(ownPanel.getByText(/^Set in configuration/)).toBeVisible();
    await expect(childAdmin.getByLabel("Platform group budget")).toHaveCount(0);
    expect(
      (
        await patch(childAdmin, `/groups/${core.id}/users/${ordinaryUser}`, "5")
      ).status(),
    ).toBe(404);

    // An ordinary member cannot use the budget API at all.
    expect(
      (await member.request.get("/api/v1/organization/budgets")).status(),
    ).toBe(403);

    // Nothing above changed the configured team budgets.
    const after = await view(system);
    expect(after.groups.find((g) => g.name === "Engineering")?.assigned).toBe(
      100,
    );
    expect(after.groups.find((g) => g.name === "Platform")?.assigned).toBe(40);
  } finally {
    await Promise.all(contexts.map((context) => context.close()));
  }
});
