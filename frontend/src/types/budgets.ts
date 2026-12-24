export interface BudgetUser {
  user_id: string;
  email: string;
  allocation: number | null;
  override: number | null;
  mode: "automatic" | "manual" | "fixed";
  used: number | null;
  remaining: number | null;
  can_edit: boolean;
  /** This person's share in each budget window; null without a personal limit. */
  windows?: Record<string, number | null>;
}
/** People's percentages of a window budget; a window without its own entry follows the default. */
export interface WindowSplit {
  default: Record<string, number>;
  windows: Record<string, Record<string, number>>;
}
export interface BudgetWindow {
  name: string;
  days: string[];
  /** Local times in the schedule's timezone, such as "08:00-13:00". */
  hours: string;
  next_start: string | null;
}
export interface BudgetWindows {
  timezone: string;
  /** The window open now, if any. */
  open: string | null;
  /** When a window next opens or closes. */
  until: string;
  items: BudgetWindow[];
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
  /** Only while budget windows are on. A null budget is unlimited. */
  windows?: Array<{
    name: string;
    budget: number | null;
    source: "own" | "default" | null;
  }>;
  split?: WindowSplit | null;
}
export interface BudgetView {
  revision: number;
  mode: string;
  applied: boolean;
  pending: boolean;
  capability: { supported: boolean; version: string | null; reasons: string[] };
  groups: BudgetGroup[];
  /** The installation's budget windows; null while they are off. */
  windows?: BudgetWindows | null;
}
