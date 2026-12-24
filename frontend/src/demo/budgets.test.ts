import { beforeEach, expect, it } from "vitest";
import {
  budgetView,
  resetDemoBudgets,
  setOverride,
  type BudgetActor,
} from "./budgets";

const within = (root: string[]) => (id: string) =>
  root.includes(id) ||
  (root.includes("infrastructure") && ["platform", "cloud"].includes(id));
const admin: BudgetActor = { admin: true, userId: "admin", allows: () => true };
const teamsOwner: BudgetActor = {
  admin: false,
  userId: "priya",
  allows: within(["infrastructure"]),
};
const peopleOwner: BudgetActor = {
  admin: false,
  userId: "demo-admin",
  allows: within(["platform"]),
};
const group = (actor: BudgetActor, id: string) =>
  budgetView(actor).groups.find((item) => item.id === id)!;

beforeEach(resetDemoBudgets);

it("shares a team's budget equally; the per-user limit never caps a share or manual amount", () => {
  const platform = group(admin, "platform");
  expect(platform.assigned).toBe(250);
  expect(platform.users.map((user) => user.allocation)).toEqual([
    83.33, 83.33, 83.33,
  ]);
  expect(
    setOverride(admin, "platform", "noa", { revision: 1, amount: 150 }),
  ).toMatchObject({ status: 200 });
  const noa = group(admin, "platform").users.find(
    (user) => user.user_id === "noa",
  )!;
  // Platform's per-user limit is $100.
  expect(noa).toMatchObject({ mode: "manual", override: 150, allocation: 150 });
  // Everyone else keeps budget / people; the team is now overcommitted.
  const lee = group(admin, "platform").users.find(
    (user) => user.user_id === "lee",
  )!;
  expect(lee.allocation).toBe(83.33);
  expect(group(admin, "platform").overcommitted).toBe(true);
});

it("shows configured team budgets that nobody can change", () => {
  expect(budgetView(teamsOwner).groups.map((item) => item.id)).toEqual([
    "infrastructure",
    "platform",
    "cloud",
  ]);
  expect(group(teamsOwner, "infrastructure").assigned).toBe(400);
  expect(group(teamsOwner, "platform")).not.toHaveProperty("can_edit_envelope");
});

it("never lets an owner raise their own allowance", () => {
  const own = group(peopleOwner, "platform").users.find(
    (user) => user.user_id === "demo-admin",
  )!;
  expect(own.can_edit).toBe(false);
  // Even through the API, the owner cannot raise their own allowance.
  expect(
    setOverride(peopleOwner, "platform", "demo-admin", {
      revision: 1,
      amount: 500,
    }),
  ).toMatchObject({ status: 403 });
  // Teammates' amounts do not change the owner's own equal share.
  expect(
    setOverride(peopleOwner, "platform", "noa", { revision: 1, amount: 10 })
      .status,
  ).toBe(200);
});

it("rejects edits against an old revision", () => {
  expect(
    setOverride(admin, "platform", "noa", { revision: 1, amount: 50 }).status,
  ).toBe(200);
  expect(
    setOverride(admin, "platform", "lee", { revision: 1, amount: 50 }).status,
  ).toBe(409);
});

it("lets people's amounts exceed the team's budget together but not alone", () => {
  for (const [index, user] of ["noa", "lee"].entries())
    expect(
      setOverride(admin, "platform", user, {
        revision: 1 + index,
        amount: 200,
      }),
    ).toMatchObject({ status: 200 });
  const refused = setOverride(admin, "platform", "noa", {
    revision: 3,
    amount: 251,
  });
  expect(refused).toMatchObject({ status: 422 });
  expect(JSON.stringify(refused.body)).toContain(
    "$251.00 is more than the whole budget of",
  );
});
