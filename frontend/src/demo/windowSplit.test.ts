import { beforeEach, expect, it } from "vitest";
import type { TeamInfo } from "../types";
import {
  demoResetSplit,
  demoSaveSplit,
  demoSplitTeams,
  demoSplitView,
  resetDemoWindowSplits,
} from "./windowSplit";

const team = {
  team_id: "t",
  team_alias: "Team",
  members_with_roles: [
    { user_id: "lead", user_email: "lead@example.com", role: "admin" },
    { user_id: "a", user_email: "a@example.com", role: "user" },
  ],
} as TeamInfo;

beforeEach(resetDemoWindowSplits);

it("lists and opens only the teams a user leads", () => {
  expect(demoSplitTeams([team], "lead").teams).toEqual([
    { team_id: "t", team_alias: "Team" },
  ]);
  expect(demoSplitTeams([team], "a").teams).toEqual([]);
  expect(demoSplitView(team, "a", false).status).toBe(403);
  expect(demoSplitView(team, "root", true).status).toBe(200);
});

it("follows the backend's rules for leaders", () => {
  const save = (payload: Record<string, unknown>) =>
    demoSaveSplit(team, "lead", false, payload).status;
  expect(save({ mode: "percent", default: { a: 101 } })).toBe(422);
  expect(save({ mode: "percent", default: { zed: 10 } })).toBe(422);
  expect(save({ mode: "percent", default: { a: 100, lead: 10 } })).toBe(200);
  expect(save({ mode: "percent", default: { a: 100, lead: 90 } })).toBe(403);
  // Reset would raise the leader's own lowered share.
  expect(demoResetSplit(team, "lead", false).status).toBe(403);
  const reset = demoResetSplit(team, "root", true);
  expect(reset.status).toBe(200);
  expect((reset.body as { split: unknown }).split).toEqual({
    mode: "percent",
    default: {},
    windows: {},
  });
});
