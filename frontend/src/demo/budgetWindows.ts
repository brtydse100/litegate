import type { KeyInfo } from "../types";
import type { BudgetView, BudgetWindow } from "../types/budgets";
import type { BudgetActor } from "./budgets";
import { demoGroups, demoMembers } from "./organization";

/**
 * Synthetic budget windows, following the backend's rules. The demo shows them
 * only when opened with `?windows=on`; otherwise it shows ordinary budgets.
 */
let on =
  typeof window !== "undefined" &&
  new URLSearchParams(window.location.search).get("windows") === "on";

type Split = {
  default: Record<string, number>;
  windows: Record<string, Record<string, number>>;
};
type Result = { status: number; body: unknown };

const HOUR = 3_600_000;
const week = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const workdays = ["mon", "tue", "wed", "thu", "fri"];
const schedule = [
  { name: "morning", days: workdays, from: 8, to: 13, budget: 40 },
  { name: "afternoon", days: workdays, from: 13, to: 18, budget: 40 },
  { name: "weekend", days: ["sat", "sun"], from: 0, to: 24, budget: 10 },
];
// Budgets some teams set for themselves; null is unlimited.
const own: Record<string, Record<string, number | null>> = {
  infrastructure: { morning: 60, afternoon: 60 },
  platform: { morning: 30, weekend: null },
};

const seed = (): Record<string, Split> => ({
  platform: { default: { "demo-admin": 50 }, windows: {} },
});
let splits = seed();
let revision = 1;

export const demoWindowsOn = () => on;

/** Restores the seeded splits, for tests. */
export function resetDemoWindows(enabled: boolean) {
  on = enabled;
  splits = seed();
  revision = 1;
}

const openAt = (time: number) => {
  const date = new Date(time);
  return (
    schedule.find(
      (item) =>
        item.days.includes(week[date.getUTCDay()]) &&
        date.getUTCHours() >= item.from &&
        date.getUTCHours() < item.to,
    ) ?? null
  );
};

/** The open window, the next moment one opens or closes, and each window's next start. */
function clock() {
  const now = Date.now();
  const open = openAt(now);
  const starts = new Map<string, string>();
  let until = "";
  for (let step = 1; step <= 8 * 24; step++) {
    const time = (Math.floor(now / HOUR) + step) * HOUR;
    const item = openAt(time);
    const begins = item && new Date(time).getUTCHours() === item.from;
    if (!until && (begins || item !== openAt(time - HOUR)))
      until = new Date(time).toISOString();
    if (begins && !starts.has(item.name))
      starts.set(item.name, new Date(time).toISOString());
  }
  return { open: open?.name ?? null, until, starts };
}

const isLeaf = (id: string) =>
  !demoGroups.some((group) => group.parent_id === id);

function budgetOf(id: string, name: string) {
  const amount = own[id]?.[name];
  if (amount !== undefined) return { budget: amount, source: "own" as const };
  return isLeaf(id)
    ? {
        budget: schedule.find((item) => item.name === name)!.budget,
        source: "default" as const,
      }
    : { budget: null, source: null };
}

const peopleOf = (id: string) =>
  demoMembers.filter((member) => member.node === id);

/** A person's amount in one window; null without a personal limit. */
function share(id: string, user: string, name: string, all = splits) {
  const { budget } = budgetOf(id, name);
  if (budget === null || !all[id]) return null;
  const percent = (all[id].windows[name] ?? all[id].default)[user];
  return percent === undefined
    ? budget / peopleOf(id).length
    : (budget * percent) / 100;
}

/** What someone spent in the open window: a small part of their period. */
const spentBy = (user: string) =>
  clock().open
    ? Math.round(
        (demoMembers.find((member) => member.user_id === user)?.budget_spend ??
          0) * 20,
      ) / 100
    : 0;

function spentIn(id: string): number {
  const people = peopleOf(id).reduce(
    (sum, member) => sum + spentBy(member.user_id),
    0,
  );
  const children = demoGroups.filter((group) => group.parent_id === id);
  return children.reduce((sum, child) => sum + spentIn(child.id), people);
}

/** The open window's budget, and what is given out below it. */
function assignedNow(id: string, open: string | null) {
  const budget = (item: string) => (open ? budgetOf(item, open).budget : null);
  const inChildren = (parent: string): number =>
    demoGroups
      .filter((group) => group.parent_id === parent)
      .reduce(
        (sum, group) => sum + (budget(group.id) ?? inChildren(group.id)),
        0,
      );
  const assigned = budget(id);
  const allocated = isLeaf(id)
    ? open
      ? peopleOf(id).reduce(
          (sum, member) => sum + (share(id, member.user_id, open) ?? 0),
          0,
        )
      : 0
    : inChildren(id);
  return {
    assigned: assigned ?? 0,
    allocated,
    remainder: assigned === null ? null : assigned - allocated,
    overcommitted: assigned !== null && allocated > assigned,
  };
}

/** The budget view of `budgets.ts`, with the windows added. */
export function withWindows(view: BudgetView): BudgetView {
  if (!on) return view;
  const { open, until, starts } = clock();
  const pad = (hour: number) => `${String(hour % 24).padStart(2, "0")}:00`;
  const items: BudgetWindow[] = schedule.map((item) => ({
    name: item.name,
    days: item.days,
    hours: `${pad(item.from)}-${pad(item.to)}`,
    next_start: starts.get(item.name) ?? null,
  }));
  return {
    ...view,
    revision,
    windows: { timezone: "UTC", open, until, items },
    groups: view.groups.map((group) => ({
      ...group,
      ...assignedNow(group.id, open),
      windows: schedule.map(({ name }) => ({
        name,
        ...budgetOf(group.id, name),
      })),
      split: splits[group.id] ?? null,
      used: open ? spentIn(group.id) : null,
      users: group.users.map((user) => ({
        ...user,
        windows: Object.fromEntries(
          schedule.map(({ name }) => [
            name,
            share(group.id, user.user_id, name),
          ]),
        ),
        used: open ? spentBy(user.user_id) : null,
      })),
    })),
  };
}

/** Groups in reports show the open window's budget and spend. */
export function windowGroup<T extends { id: string }>(group: T): T {
  if (!on) return group;
  const { open } = clock();
  return {
    ...group,
    group_total: open ? budgetOf(group.id, open).budget : null,
    ...("group_spend" in group ? { group_spend: spentIn(group.id) } : {}),
  };
}

export function windowUser<T extends { user_id: string }>(user: T): T {
  return on ? { ...user, budget_spend: spentBy(user.user_id) } : user;
}

/** A person's key: their share of the open window, or the team's budget they draw on. */
export function windowKey(key: KeyInfo): KeyInfo {
  const node = demoMembers.find((item) => item.user_id === key.user_id)?.node;
  if (!on || !node || key.blocked) return key;
  const { open, until } = clock();
  return {
    ...key,
    organization_managed: true,
    max_budget: null,
    budget_duration: null,
    budget_reset_at: null,
    user_budget: open ? share(node, key.user_id!, open) : null,
    user_spend: open ? spentBy(key.user_id!) : key.spend,
    budget_window: {
      name: open,
      until,
      team_budget: open ? budgetOf(node, open).budget : null,
    },
  };
}

const fail = (status: number, detail: string): Result => ({
  status,
  body: { detail },
});

/** Saves or resets a team's split; `shares` in the payload decides which. */
export function changeSplit(
  actor: BudgetActor,
  id: string,
  payload: Record<string, unknown>,
  reset: boolean,
): Result {
  if (!on || !isLeaf(id) || !actor.allows(id))
    return fail(404, "Organization group not found");
  if (payload.revision !== revision)
    return fail(409, "Budget revision changed; reload and try again");
  const before = splits[id] ?? { default: {}, windows: {} };
  const name = (payload.window as string | null) ?? null;
  let next: Split = { default: {}, windows: {} };
  if (!reset) {
    const windows = { ...before.windows };
    if (name) delete windows[name];
    let shares = payload.shares as Record<string, number> | null;
    if (shares && payload.unit === "dollars") {
      const { open, starts } = clock();
      const upcoming = [...starts].sort((left, right) =>
        left[1].localeCompare(right[1]),
      );
      const total = (name ? [name] : [open, ...upcoming.map(([item]) => item)])
        .map((item) => item && budgetOf(id, item).budget)
        .find(Boolean) as number;
      shares = Object.fromEntries(
        Object.entries(shares).map(([user, value]) => [
          user,
          (value / total) * 100,
        ]),
      );
    }
    if (shares && Object.values(shares).some((value) => value > 100.0001))
      return fail(422, "One person's share cannot be more than 100%");
    next = name
      ? {
          default: before.default,
          windows: shares ? { ...windows, [name]: shares } : windows,
        }
      : { default: shares ?? {}, windows };
  }
  const after = { ...splits, [id]: next };
  const raised = (item: string) =>
    (share(id, actor.userId, item, after) ?? Infinity) >
    (share(id, actor.userId, item) ?? Infinity);
  if (
    !actor.admin &&
    peopleOf(id).some((member) => member.user_id === actor.userId) &&
    schedule.some((item) => raised(item.name))
  )
    return fail(
      403,
      "A parent team or system administrator must increase your own share",
    );
  splits = after;
  revision += 1;
  return { status: 200, body: null };
}
