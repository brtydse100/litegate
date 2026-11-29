import { activeWindow } from "../components/BudgetWindows";
import { allowance } from "../components/WindowSplitEditor";
import type { TeamInfo, TeamWindowSplitView, WindowSplit } from "../types";
import { demoBudgetWindows, demoWindowUsage } from "./budgetWindows";

// Browser-only member splits for the demo, following the backend's rules.

let splits: Record<string, WindowSplit> = {};

/** Restores the seeded state, for tests. */
export function resetDemoWindowSplits() {
  splits = {};
}

type Result = { status: number; body: unknown };
const fail = (status: number, detail: string): Result => ({
  status,
  body: { detail },
});

const members = (team: TeamInfo) =>
  (team.members_with_roles ?? []).filter((member) => member.user_id);
const leads = (team: TeamInfo, userId: string) =>
  members(team).some(
    (member) => member.user_id === userId && member.role === "admin",
  );

export function demoSplitTeams(teams: TeamInfo[], userId: string) {
  return {
    teams: teams
      .filter((team) => leads(team, userId))
      .map((team) => ({
        team_id: team.team_id,
        team_alias: team.team_alias ?? null,
      })),
  };
}

function caps(team: TeamInfo): Record<string, number | null> {
  return Object.fromEntries(
    demoWindowUsage(team).windows.map((item) => [item.id, item.max_budget]),
  );
}

function view(team: TeamInfo, userId: string, admin: boolean) {
  const split = splits[team.team_id] ?? null;
  const limits = caps(team);
  const ids = members(team).map((member) => member.user_id!);
  const body: TeamWindowSplitView = {
    team_id: team.team_id,
    team_alias: team.team_alias ?? null,
    split,
    members: members(team).map((member) => ({
      user_id: member.user_id!,
      email: member.user_email ?? "",
      role: member.role ?? "user",
    })),
    windows: demoWindowUsage(team).windows.map((item) => ({
      id: item.id,
      days: item.days,
      start: item.start,
      end: item.end,
      label: item.label,
      cap: item.max_budget,
    })),
    allowances: Object.fromEntries(
      Object.entries(limits).map(([id, cap]) => [
        id,
        Object.fromEntries(
          ids.map((user) => [
            user,
            split ? allowance(split, cap, id, user, ids.length) : null,
          ]),
        ),
      ]),
    ),
    open_window: activeWindow(demoBudgetWindows, new Date())?.id ?? null,
    actor_user_id: userId,
    can_edit_own: admin,
  };
  return body;
}

export function demoSplitView(
  team: TeamInfo | undefined,
  userId: string,
  admin: boolean,
): Result {
  if (!team) return fail(404, "Team not found");
  if (!admin && !leads(team, userId))
    return fail(403, "Team admin access required");
  return { status: 200, body: view(team, userId, admin) };
}

function clean(payload: Record<string, unknown>): WindowSplit | string {
  const mode = payload.mode;
  if (mode !== "percent" && mode !== "dollars")
    return "Choose percent or dollars for the split";
  const values = (raw: unknown): Record<string, number> | string => {
    const result: Record<string, number> = {};
    for (const [user, value] of Object.entries(
      (raw ?? {}) as Record<string, unknown>,
    )) {
      if (typeof value !== "number" || !Number.isFinite(value) || value < 0)
        return "Split amounts must be zero or more";
      if (mode === "percent" && value > 100)
        return "A member's share cannot be more than 100% of a window";
      result[user] = value;
    }
    return result;
  };
  const base = values(payload.default);
  if (typeof base === "string") return base;
  const windows: Record<string, Record<string, number>> = {};
  for (const [id, raw] of Object.entries(
    (payload.windows ?? {}) as Record<string, unknown>,
  )) {
    const parsed = values(raw);
    if (typeof parsed === "string") return parsed;
    windows[id] = parsed;
  }
  return { mode, default: base, windows };
}

function store(
  team: TeamInfo | undefined,
  userId: string,
  admin: boolean,
  next: (before: WindowSplit | null) => WindowSplit | string,
): Result {
  const denied = demoSplitView(team, userId, admin);
  if (denied.status !== 200) return denied;
  const before = splits[team!.team_id] ?? null;
  const after = next(before);
  if (typeof after === "string") return fail(422, after);
  const ids = members(team!).map((member) => member.user_id!);
  const strangers = [after.default, ...Object.values(after.windows)]
    .flatMap((values) => Object.keys(values))
    .filter((user) => !ids.includes(user));
  if (strangers.length)
    return fail(422, `Not members of this team: ${strangers.join(", ")}`);
  if (!admin && ids.includes(userId)) {
    const raised = Object.entries(caps(team!)).some(([id, cap]) => {
      const old = before
        ? allowance(before, cap, id, userId, ids.length)
        : null;
      const now = allowance(after, cap, id, userId, ids.length);
      return (now ?? Infinity) > (old ?? Infinity) + 1e-9;
    });
    if (raised)
      return fail(
        403,
        "A team admin cannot raise their own window budget; ask a LiteGate administrator",
      );
  }
  splits[team!.team_id] = after;
  return { status: 200, body: view(team!, userId, admin) };
}

export function demoSaveSplit(
  team: TeamInfo | undefined,
  userId: string,
  admin: boolean,
  payload: Record<string, unknown>,
): Result {
  return store(team, userId, admin, () => clean(payload));
}

export function demoResetSplit(
  team: TeamInfo | undefined,
  userId: string,
  admin: boolean,
): Result {
  return store(team, userId, admin, (before) => ({
    mode: before?.mode ?? "percent",
    default: {},
    windows: {},
  }));
}
