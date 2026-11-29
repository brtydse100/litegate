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
const parentOwner: SplitActor = { userId: "boss", admin: false, owned: ["t"] };
const admin: SplitActor = { userId: "a", admin: true, owned: [] };

beforeEach(resetDemoWindowSplits);

const canEdit = (actor: SplitActor) =>
  (demoSplitView(team, actor).body as { can_edit: boolean }).can_edit;

it("lets parent owners and admins edit, and shows a member's own team read-only", () => {
  expect(demoSplitView(team, member).status).toBe(403);
  expect(canEdit(leader)).toBe(false);
  expect(canEdit(memberOwner)).toBe(false);
  expect(canEdit(parentOwner)).toBe(true);
  expect(canEdit(admin)).toBe(true);
  expect(demoSaveSplit(team, leader, { mode: "percent" }).status).toBe(403);
  expect(demoResetSplit(team, memberOwner).status).toBe(403);
});

it("follows the backend's validation and reset", () => {
  const save = (payload: Record<string, unknown>) =>
    demoSaveSplit(team, parentOwner, payload).status;
  expect(save({ mode: "percent", default: { a: 101 } })).toBe(422);
  expect(save({ mode: "percent", default: { zed: 10 } })).toBe(422);
  expect(save({ mode: "percent", default: { a: 100 } })).toBe(200);
  expect(demoHasSplit("t")).toBe(true);
  const reset = demoResetSplit(team, parentOwner);
  expect((reset.body as { split: unknown }).split).toEqual({
    mode: "percent",
    default: {},
    windows: {},
  });
});
