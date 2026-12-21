import { formatUsd } from "../../formatUsd";
import type {
  OrganizationGroup,
  OrganizationNode,
} from "../../types/organization";

export interface Hue {
  name: string;
  bar: string;
  tint: string;
  ink: string;
  color: string;
}

/** Group colours cycle blue → indigo → teal → cyan → green → orange. */
export const palette: Hue[] = [
  {
    name: "blue",
    bar: "bg-blue",
    tint: "bg-blue-tint",
    ink: "text-blue-ink",
    color: "rgb(var(--blue))",
  },
  {
    name: "indigo",
    bar: "bg-indigo",
    tint: "bg-indigo-tint",
    ink: "text-indigo-ink",
    color: "rgb(var(--indigo))",
  },
  {
    name: "teal",
    bar: "bg-teal",
    tint: "bg-teal-tint",
    ink: "text-teal-ink",
    color: "rgb(var(--teal))",
  },
  {
    name: "cyan",
    bar: "bg-cyan",
    tint: "bg-cyan-tint",
    ink: "text-cyan-ink",
    color: "rgb(var(--cyan))",
  },
  {
    name: "green",
    bar: "bg-green",
    tint: "bg-green-tint",
    ink: "text-green-ink",
    color: "rgb(var(--green))",
  },
  {
    name: "orange",
    bar: "bg-orange",
    tint: "bg-orange-tint",
    ink: "text-orange-ink",
    color: "rgb(var(--orange))",
  },
];

export type Group = OrganizationNode &
  Partial<Pick<OrganizationGroup, "group_spend" | "sync_error">>;

export function groupInitials(name: string) {
  const words = name.split(/[\s_-]+/).filter(Boolean);
  if (words.length > 1) return (words[0][0] + words[1][0]).toUpperCase();
  const match = name.match(/^([a-z]+)(\d+)$/i);
  if (match) return (match[1][0] + match[2][0]).toUpperCase();
  return name.slice(0, 2).toUpperCase();
}

/**
 * Colour of a group: each direct child of the selected root gets the next
 * palette colour in configuration order, and its descendants share it.
 */
export function hueFor(
  group: Pick<Group, "id" | "parent_id">,
  rootId: string | null,
  byId: Map<string, Pick<Group, "id" | "parent_id">>,
  siblings: string[],
): Hue {
  let branch = group;
  while (branch.parent_id && branch.parent_id !== rootId) {
    const parent = byId.get(branch.parent_id);
    if (!parent) break;
    branch = parent;
  }
  const index = siblings.indexOf(branch.id);
  return palette[(index < 0 ? 0 : index) % palette.length];
}

export const percent = (
  spend: number | null | undefined,
  total: number | null,
) => (spend == null || !total ? null : Math.round((spend / total) * 100));

/** True when spend has reached `threshold` percent of a set total (unrounded). */
export const reached = (
  spend: number | null | undefined,
  total: number | null,
  threshold: number,
) => spend != null && !!total && spend * 100 >= total * threshold;

/**
 * Where a group's per-person limit comes from: only its own configuration.
 * Groups never inherit it from the group above.
 */
export function limitOrigin(
  group: Pick<Group, "id" | "budget_source">,
  hasSubGroups = false,
): {
  tag: string;
  description: string;
} {
  return group.budget_source === group.id
    ? {
        tag: "set here",
        description: hasSubGroups
          ? "From configuration, but it limits nobody here: sub-groups do not inherit it"
          : "From configuration. Only for people without their own amount or a share of a team budget",
      }
    : { tag: "", description: "Not set in configuration for this group" };
}

export const money = (value: number | null | undefined) =>
  value == null ? "—" : formatUsd(value);

/** Whole-dollar amounts drop their cents to keep dense tables readable. */
/** Allocations may exceed a team's budget; key caps still stop spend at it. */
// People's allowances may add up to more than their team's budget: they share it.
export const overcommitWarning =
  "Child budgets add up to more than this team's budget. Lower them or raise this team's budget in configuration; until then, spend stops at this team's budget.";

export const shortMoney = (value: number | null | undefined): string =>
  value == null
    ? "—"
    : value < 0
      ? `-${shortMoney(-value)}`
      : Number.isInteger(value)
        ? `$${value.toLocaleString()}`
        : formatUsd(value);

export function pluralWord(word: string) {
  const lower = word.toLowerCase();
  if (lower === "person") return "people";
  if (lower.endsWith("s")) return lower;
  // "branch" → "branches", "box" → "boxes".
  return /(ch|sh|x|z)$/.test(lower) ? `${lower}es` : `${lower}s`;
}

export function plural(count: number, word: string) {
  return `${count} ${count === 1 ? word.toLowerCase() : pluralWord(word)}`;
}
