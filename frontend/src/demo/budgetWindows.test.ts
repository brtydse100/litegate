import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { KeyInfo } from "../types";
import { budgetView } from "./budgets";
import {
  changeSplit,
  resetDemoWindows,
  windowGroup,
  windowKey,
  withWindows,
} from "./budgetWindows";

const admin = { admin: true, userId: "root", allows: () => true };
const alex = { admin: false, userId: "demo-admin", allows: () => true };
const key = { user_id: "demo-admin", spend: 5, max_budget: 100 } as KeyInfo;
const at = (time: string) => vi.setSystemTime(new Date(time));
const view = () => withWindows(budgetView(admin));
const platform = () => view().groups.find((group) => group.id === "platform")!;

beforeEach(() => {
  vi.useFakeTimers();
  resetDemoWindows(true);
});
afterEach(() => {
  vi.useRealTimers();
  resetDemoWindows(false);
});

test("nothing changes while the demo shows ordinary budgets", () => {
  resetDemoWindows(false);
  expect(view().windows).toBeUndefined();
  expect(windowKey(key)).toBe(key);
});

test("follows the clock through windows, gaps and weekends", () => {
  at("2027-01-04T09:30:00Z");
  expect(view().windows).toMatchObject({
    open: "morning",
    until: "2027-01-04T13:00:00.000Z",
  });
  expect(windowGroup({ id: "platform", group_total: 0 }).group_total).toBe(30);
  expect(windowKey(key)).toMatchObject({
    user_budget: 15,
    budget_window: { name: "morning", team_budget: 30 },
  });
  at("2027-01-04T20:00:00Z");
  expect(view().windows).toMatchObject({
    open: null,
    until: "2027-01-05T08:00:00.000Z",
  });
  at("2027-01-09T10:00:00Z");
  expect(view().windows).toMatchObject({
    open: "weekend",
    until: "2027-01-10T00:00:00.000Z",
  });
  // This team is unlimited on weekends.
  expect(windowKey(key)).toMatchObject({
    user_budget: null,
    budget_window: { team_budget: null },
  });
});

test("saves dollars as a share, and resets", () => {
  at("2027-01-04T09:30:00Z");
  const change = (payload: object, reset = false, actor = admin) =>
    changeSplit(
      actor,
      "platform",
      { revision: view().revision, ...payload },
      reset,
    ).status;
  expect(change({ window: null, unit: "dollars", shares: { noa: 7.5 } })).toBe(
    200,
  );
  expect(platform().split!.default).toEqual({ noa: 25 });
  expect(
    platform().users.find((user) => user.user_id === "noa")!.windows,
  ).toEqual({ morning: 7.5, afternoon: 10, weekend: null });
  expect(change({ revision: 1, shares: {} })).toBe(409);
  expect(change({ window: null, unit: "percent", shares: { noa: 101 } })).toBe(
    422,
  );
  expect(
    change(
      { window: null, unit: "percent", shares: { "demo-admin": 90 } },
      false,
      alex,
    ),
  ).toBe(403);
  expect(change({}, true)).toBe(200);
  expect(platform().split).toEqual({ default: {}, windows: {} });
});
