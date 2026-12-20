import type { BudgetGroup, BudgetView, PerUserLimit } from "../types/budgets";
import { demoGroups, demoMembers } from "./organization";

/**
 * Browser-only budget planning, following the backend's rules: a parent team's
 * budget is split among its child teams, and a team of people gives each
 * person their manual override or an equal share (budget / people), capped by
 * the per-user limit. People's amounts may add up to more than the budget,
 * child teams' may not. Delegated
 * owners redistribute inside their scope but cannot change their own team's
 * assigned total, raise their own allowance or set per-user limits.
 */

// Synthetic envelopes in cents: each team's share of its department.
const initialEnvelopes: Record<string, number> = {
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
  envelopes: { ...initialEnvelopes },
  overrides: {} as Record<string, number>,
  perUser: {} as Record<string, number | null>,
};

/** Restores the seeded budgets, for tests. */
export function resetDemoBudgets() {
  state = {
    revision: 1,
    envelopes: { ...initialEnvelopes },
    overrides: {},
    perUser: {},
  };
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

const perUserOf = (current: State, id: string) =>
  id in current.perUser
    ? current.perUser[id]
    : (demoGroups.find((group) => group.id === id)?.per_user ?? null);

function allocate(current: State) {
  const rows: Record<string, Row> = {};
  // A child team without a budget counts with the budgets below it.
  const inChildren = (id: string): number =>
    demoGroups
      .filter((child) => child.parent_id === id)
      .reduce(
        (sum, child) =>
          sum + (current.envelopes[child.id] ?? inChildren(child.id)),
        0,
      );
  for (const group of demoGroups) {
    const assigned = current.envelopes[group.id];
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

/** The allowance a member's key gets: the share, never above the cap. */
function displayed(current: State, groupId: string, value: number | null) {
  const cap = perUserOf(current, groupId);
  if (value === null) return cap;
  return cap === null ? value / 100 : Math.min(value / 100, cap);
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
        can_edit_envelope:
          actor.admin || (!!group.parent_id && actor.allows(group.parent_id)),
        per_user: perUserOf(state, group.id),
        per_user_config: group.per_user,
        per_user_override:
          group.id in state.perUser ? state.perUser[group.id] : null,
        can_edit_per_user: actor.admin,
        users: Object.entries(row.users).map(([userId, value]) => ({
          user_id: userId,
          email:
            demoMembers.find((member) => member.user_id === userId)?.email ??
            "",
          allocation: displayed(state, group.id, value),
          override:
            userId in state.overrides ? state.overrides[userId] / 100 : null,
          mode:
            userId in state.overrides
              ? "manual"
              : group.id in state.envelopes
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

/** Applies a change unless it raises the actor's own share or a budget above their key. */
function edit(
  actor: BudgetActor,
  revision: unknown,
  change: (next: State) => Result | void,
  check?: (before: Record<string, Row>) => Result | void,
): Result {
  if (revision !== state.revision)
    return fail(409, "Budget revision changed; reload and try again");
  const next: State = {
    ...state,
    envelopes: { ...state.envelopes },
    overrides: { ...state.overrides },
    perUser: { ...state.perUser },
  };
  const refused = change(next);
  if (refused) return refused;
  const before = allocate(state);
  const after = allocate(next);
  const own = demoMembers.find((member) => member.user_id === actor.userId);
  if (!actor.admin && own) {
    let group = demoGroups.find((item) => item.id === own.node);
    while (group) {
      const { id, parent_id } = group;
      if ((next.envelopes[id] ?? 0) > (state.envelopes[id] ?? 0))
        return fail(
          403,
          "A parent or system administrator must increase the budget of a team you belong to",
        );
      group = demoGroups.find((item) => item.id === parent_id);
    }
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
  const excess = (rows: Record<string, Row>, id: string) =>
    Math.max(0, -(rows[id].remainder ?? 0));
  const over = demoGroups.find(
    ({ id }) =>
      demoGroups.some((child) => child.parent_id === id) &&
      excess(after, id) > excess(before, id),
  );
  if (over) {
    if (!actor.allows(over.id))
      return fail(
        422,
        "A team above this one does not have enough budget for this amount; ask a system administrator",
      );
    return fail(
      422,
      `Child teams of ${over.name} would have ${usd(after[over.id].allocated)} in budgets, more than its ${usd(after[over.id].assigned)}. Lower a child budget or raise ${over.name}'s first`,
    );
  }
  state = { ...next, revision: state.revision + 1 };
  return { status: 200, body: budgetView(actor) };
}

export function setEnvelope(
  actor: BudgetActor,
  groupId: string,
  payload: Record<string, unknown>,
): Result {
  const group = demoGroups.find((item) => item.id === groupId);
  if (!group || !actor.allows(groupId))
    return fail(404, "Organization group not found");
  if (!actor.admin && !(group.parent_id && actor.allows(group.parent_id)))
    return fail(
      403,
      "Only a parent or system administrator can change this team's assigned budget; redistribute it among members or child teams",
    );
  const amount = toCents(payload.amount);
  if (!Number.isFinite(amount) || amount < 0)
    return fail(422, "Enter a budget of zero or more");
  return edit(actor, payload.revision, (next) => {
    next.envelopes[groupId] = amount;
  });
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

export function setPerUser(
  actor: BudgetActor,
  groupId: string,
  payload: Record<string, unknown>,
): Result {
  if (!actor.admin) return fail(403, "System administrator access required");
  const group = demoGroups.find((item) => item.id === groupId);
  if (!group) return fail(404, "Organization group not found");
  const amount = payload.amount == null ? null : Number(payload.amount);
  if (amount !== null && (!Number.isFinite(amount) || amount < 0))
    return fail(422, "Enter a limit of zero or more");
  if (amount === null) delete state.perUser[groupId];
  else state.perUser[groupId] = amount;
  const limit: PerUserLimit = {
    node_id: groupId,
    per_user: perUserOf(state, groupId),
    per_user_config: group.per_user,
    per_user_override: amount,
  };
  return { status: 200, body: limit };
}
