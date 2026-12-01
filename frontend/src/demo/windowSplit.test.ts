import { beforeEach, expect, it } from "vitest";
import type { TeamInfo } from "../types";
import {
  demoHasSplit,
  demoResetSplit,
  demoSaveSplit,
  demoSplitView,
  resetDemoWindowSplits,
  type SplitActor,
} from "./windowSplit";

const team = {
  team_id: "t",
  team_alias: "Team",
  members_with_roles: [
    { user_id: "lead", user_email: "lead@example.com", role: "admin" },
    { user_id: "a", user_email: "a@example.com", role: "user" },
  ],
} as TeamInfo;

const leader: SplitActor = { userId: "lead", admin: false, owned: [] };
const member: SplitActor = { userId: "a", admin: false, owned: [] };
const memberOwner: SplitActor = { userId: "a", admin: false, owned: ["t"] };
const admin: SplitActor = { userId: "root", admin: true, owned: [] };

beforeEach(resetDemoWindowSplits);

it("lets owners, team admins and admins split a team, their own share included", () => {
  expect(demoSplitView(team, member).status).toBe(403);
  expect(demoSaveSplit(team, member, { mode: "percent" }).status).toBe(403);
  expect(
    demoSaveSplit(team, leader, { mode: "percent", default: { lead: 100 } })
      .status,
  ).toBe(200);
  expect(
    demoSaveSplit(team, memberOwner, { mode: "dollars", default: { a: 80 } })
      .status,
  ).toBe(200);
  expect(demoSplitView(team, admin).status).toBe(200);
});

it("follows the backend's validation and reset", () => {
  const save = (payload: Record<string, unknown>) =>
    demoSaveSplit(team, leader, payload).status;
  expect(save({ mode: "percent", default: { a: 101 } })).toBe(422);
  expect(save({ mode: "percent", default: { zed: 10 } })).toBe(422);
  expect(save({ mode: "percent", default: { a: 100 } })).toBe(200);
  expect(demoHasSplit("t")).toBe(true);
  const reset = demoResetSplit(team, leader);
  expect((reset.body as { split: unknown }).split).toEqual({
    mode: "percent",
    default: {},
    windows: {},
  });
});
