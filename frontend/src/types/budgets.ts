export interface BudgetUser {
  user_id: string;
  email: string;
  allocation: number | null;
  override: number | null;
  mode: "automatic" | "manual" | "fixed";
  used: number | null;
  remaining: number | null;
  can_edit: boolean;
}
export interface BudgetGroup {
  id: string;
  name: string;
  path: string[];
  parent_id: string | null;
  duration: string | null;
  assigned: number;
  /** Child teams' budgets, or in a team of people the sum of their shares. */
  allocated: number;
  /** Budget minus allocated (negative when overcommitted); null without a budget. */
  remainder: number | null;
  /** Allocations add up to more than the budget; spend still stops at it. */
  overcommitted: boolean;
  used: number | null;
  remaining: number | null;
  /** The group's configured perUser: only for people without their own amount or share. */
  per_user: number | null;
  users: BudgetUser[];
}
export interface BudgetView {
  revision: number;
  mode: string;
  applied: boolean;
  pending: boolean;
  capability: { supported: boolean; version: string | null; reasons: string[] };
  groups: BudgetGroup[];
}
