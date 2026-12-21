import type { BudgetGroup, BudgetView } from "../types/budgets";
import { demoGroups, demoMembers } from "./organization";

/**
 * Browser-only budget planning, following the backend's rules: team budgets
 * come only from configuration, so nobody changes them here. A team of people
 * gives each person their manual amount or an equal share (budget / people);
 * the per-user limit applies only to people with neither. People's amounts may
 * add up to more than the budget. Owners set people's amounts inside their
 * scope but cannot raise their own allowance.
 */

// Synthetic configured team budgets in cents.
const envelopes: Record<string, number> = {
  engineering: 100000,
  marketing: 50000,
  infrastructure: 40000,
  applications: 30000,
  digital: 20000,
  platform: 25000,
  cloud: 12000,
  backend: 20000,
  social: 15000,
};

let state = {
  revision: 1,
  overrides: {} as Record<string, number>,
};

/** Restores the seeded budgets, for tests. */
export function resetDemoBudgets() {
  state = { revision: 1, overrides: {} };
}

export interface BudgetActor {
  admin: boolean;
  userId: string;
  /** Whether a group is inside the actor's organization scope. */
  allows: (groupId: string) => boolean;
}

type State = typeof state;
type Row = {
  assigned: number;
  allocated: number;
  remainder: number | null;
  users: Record<string, number | null>;
};

const toCents = (value: unknown) => Math.round(Number(value) * 100);
const usd = (cents: number) =>
  (cents / 100).toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
  });

const perUserOf = (id: string) =>
  demoGroups.find((group) => group.id === id)?.per_user ?? null;

function allocate(current: State) {
  const rows: Record<string, Row> = {};
  // A child team without a budget counts with the budgets below it.
  const inChildren = (id: string): number =>
    demoGroups
      .filter((child) => child.parent_id === id)
      .reduce(
        (sum, child) => sum + (envelopes[child.id] ?? inChildren(child.id)),
        0,
      );
  for (const group of demoGroups) {
    const assigned = envelopes[group.id];
    const hasChildren = demoGroups.some(
      (child) => child.parent_id === group.id,
    );
    const people = demoMembers
      .filter((member) => member.node === group.id)
      .map((member) => member.user_id)
      .sort();
    const share =
      assigned === undefined || !people.length
        ? null
        : Math.floor(assigned / people.length);
    const users = Object.fromEntries(
      people.map((user) => [user, current.overrides[user] ?? share]),
    );
    // Parents split among child teams, teams of people among people; people's
    // amounts may add up to more than the budget, which still stops spend.
    const allocated = hasChildren
      ? inChildren(group.id)
      : Object.values(users).reduce<number>(
          (sum, value) => sum + (value ?? 0),
          0,
        );
    rows[group.id] = {
      assigned: assigned ?? 0,
      allocated,
      remainder: assigned === undefined ? null : assigned - allocated,
      users,
    };
  }
  return rows;
}

/** The allowance a member's key gets: the share or manual amount, else the per-user limit. */
function displayed(groupId: string, value: number | null) {
  return value === null ? perUserOf(groupId) : value / 100;
}

export function budgetView(actor: BudgetActor): BudgetView {
  const rows = allocate(state);
  const groups: BudgetGroup[] = demoGroups
    .filter((group) => actor.allows(group.id))
    .map((group) => {
      const row = rows[group.id];
      const cents = (value: number | null) =>
        value === null ? null : value / 100;
      return {
        id: group.id,
        name: group.name,
        path: group.path,
        parent_id: group.parent_id,
        duration: group.duration,
        assigned: row.assigned / 100,
        allocated: row.allocated / 100,
        remainder: cents(row.remainder),
        overcommitted: row.remainder !== null && row.remainder < 0,
        used: null,
        remaining: null,
        per_user: perUserOf(group.id),
        users: Object.entries(row.users).map(([userId, value]) => ({
          user_id: userId,
          email:
            demoMembers.find((member) => member.user_id === userId)?.email ??
            "",
          allocation: displayed(group.id, value),
          override:
            userId in state.overrides ? state.overrides[userId] / 100 : null,
          mode:
            userId in state.overrides
              ? "manual"
              : group.id in envelopes
                ? "automatic"
                : "fixed",
          used: null,
          remaining: null,
          can_edit: actor.admin || userId !== actor.userId,
        })),
      };
    });
  return {
    revision: state.revision,
    // Like the backend, budgets are always enforced with a hierarchy.
    mode: "enforced",
    applied: true,
    pending: false,
    capability: {
      supported: false,
      version: null,
      reasons: ["Demo budgets are synthetic and never cap real keys."],
    },
    groups,
  };
}

type Result = { status: number; body: unknown };
const fail = (status: number, detail: string): Result => ({
  status,
  body: { detail },
});

/** Applies a change unless it raises the actor's own share. */
function edit(
  actor: BudgetActor,
  revision: unknown,
  change: (next: State) => Result | void,
  check?: (before: Record<string, Row>) => Result | void,
): Result {
  if (revision !== state.revision)
    return fail(409, "Budget revision changed; reload and try again");
  const next: State = { ...state, overrides: { ...state.overrides } };
  const refused = change(next);
  if (refused) return refused;
  const before = allocate(state);
  const after = allocate(next);
  const own = demoMembers.find((member) => member.user_id === actor.userId);
  if (!actor.admin && own) {
    const was = before[own.node].users[actor.userId] ?? 0;
    const now = after[own.node].users[actor.userId] ?? 0;
    if (now > was)
      return fail(
        403,
        "A parent or system administrator must increase your personal allowance",
      );
  }
  const denied = check?.(before);
  if (denied) return denied;
  state = { ...next, revision: state.revision + 1 };
  return { status: 200, body: budgetView(actor) };
}

export function setOverride(
  actor: BudgetActor,
  groupId: string,
  userId: string,
  payload: Record<string, unknown>,
): Result {
  if (!actor.allows(groupId)) return fail(404, "Organization group not found");
  const amount = payload.amount == null ? null : toCents(payload.amount);
  if (amount !== null && (!Number.isFinite(amount) || amount < 0))
    return fail(422, "Enter an allowance of zero or more");
  return edit(
    actor,
    payload.revision,
    (next) => {
      const member = demoMembers.find((item) => item.user_id === userId);
      if (member?.node !== groupId)
        return fail(404, "Direct organization member not found");
      if (amount === null) delete next.overrides[userId];
      else next.overrides[userId] = amount;
    },
    (before) => {
      // Amounts may add up to more than the team's budget, but one person's may
      // not exceed it; an amount already above may stay or be lowered.
      const row = before[groupId];
      if (
        amount === null ||
        row.remainder === null ||
        amount <= Math.max(row.assigned, row.users[userId] ?? 0)
      )
        return;
      const name = demoGroups.find((group) => group.id === groupId)!.name;
      const limit = usd(row.assigned);
      return fail(
        422,
        `${usd(amount)} is more than the whole budget of ${name}, which is ${limit}. Enter ${limit} or less`,
      );
    },
  );
}
