import { beforeEach, expect, it } from "vitest";
import type { TeamInfo } from "../types";
import {
  demoResetSplit,
  demoSaveSplit,
  demoSplitTeams,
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
const sub = {
  team_id: "sub",
  team_alias: "Sub",
  members_with_roles: [{ user_id: "a", role: "user" }],
} as TeamInfo;

const leader: SplitActor = { userId: "lead", admin: false, owned: {} };
const member: SplitActor = { userId: "a", admin: false, owned: {} };
const admin: SplitActor = { userId: "root", admin: true, owned: {} };
const owner: SplitActor = {
  userId: "owner",
  admin: false,
  owned: { t: ["Team"], sub: ["Team", "Sub"] },
};

beforeEach(resetDemoWindowSplits);

it("lists and opens the teams a user leads or owns", () => {
  expect(
    demoSplitTeams([team, sub], leader).teams.map((row) => row.team_id),
  ).toEqual(["t"]);
  expect(demoSplitTeams([team, sub], member).teams).toEqual([]);
  const owned = demoSplitTeams([sub, team], owner).teams;
  expect(owned.map((row) => row.path)).toEqual([["Team"], ["Team", "Sub"]]);
  expect(owned[1]).toMatchObject({ members: 1, has_split: false });
  expect(demoSplitView(team, member).status).toBe(403);
  expect(demoSplitView(sub, owner).status).toBe(200);
  expect(demoSplitView(team, admin).status).toBe(200);
});

it("follows the backend's rules for leaders", () => {
  const save = (payload: Record<string, unknown>) =>
    demoSaveSplit(team, leader, payload).status;
  expect(save({ mode: "percent", default: { a: 101 } })).toBe(422);
  expect(save({ mode: "percent", default: { zed: 10 } })).toBe(422);
  expect(save({ mode: "percent", default: { a: 100, lead: 10 } })).toBe(200);
  expect(demoSplitTeams([team], leader).teams[0].has_split).toBe(true);
  expect(save({ mode: "percent", default: { a: 100, lead: 90 } })).toBe(403);
  // Reset would raise the leader's own lowered share.
  expect(demoResetSplit(team, leader).status).toBe(403);
  const reset = demoResetSplit(team, admin);
  expect(reset.status).toBe(200);
  expect((reset.body as { split: unknown }).split).toEqual({
    mode: "percent",
    default: {},
    windows: {},
  });
});
