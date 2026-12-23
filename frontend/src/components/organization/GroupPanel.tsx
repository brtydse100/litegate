import { useEffect, useRef } from "react";
import { X } from "lucide-react";
import { durationLabel } from "../../keyBudget";
import type { BudgetGroup } from "../../types/budgets";
import {
  groupInitials,
  limitOrigin,
  money,
  overcommitWarning,
  percent,
  plural,
  pluralWord,
  shortMoney,
  type Group,
  type Hue,
} from "./orgModel";

const label = "flex flex-col gap-1.5 text-[13px] font-semibold text-ink-2";

interface Child {
  group: Group;
  hue: Hue;
}

/** Side panel for the selected group: usage, limits and its sub-groups. */
export default function GroupPanel({
  group,
  hue,
  levelName,
  childLevelName,
  subGroups,
  totalSpend,
  ownSpend,
  ownSpendState,
  budgetGroup,
  windowed = false,
  onClose,
  onSelect,
}: {
  group: Group;
  hue: Hue;
  levelName?: string;
  childLevelName?: string;
  subGroups: Child[];
  /** Spend including sub-groups, from the organization overview. */
  totalSpend: number | null | undefined;
  /** The group's own team spend, from the group detail. */
  ownSpend: number | null | undefined;
  ownSpendState: "loading" | "error" | "ready";
  budgetGroup?: BudgetGroup;
  /** Budget windows are on: the budget and spend are the open window's. */
  windowed?: boolean;
  onClose: () => void;
  onSelect: (id: string) => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  // Opening a group moves focus to its panel: beside the report from 1140px
  // (sidebar 236 + report 560 + panel 340), above it on narrower screens.
  useEffect(() => {
    heading.current?.focus();
  }, []);
  const total = group.group_total;
  const used = percent(totalSpend, total);
  const childNames = subGroups.map((child) => child.group.name);
  const segments = [
    ...(ownSpend != null && ownSpend > 0
      ? [{ name: "own", value: ownSpend, color: "rgb(var(--ink-3))" }]
      : []),
    ...subGroups
      .filter((child) => (child.group.group_spend ?? 0) > 0)
      .map((child) => ({
        name: child.group.name,
        value: child.group.group_spend ?? 0,
        color: child.hue.color,
      })),
  ];
  const scale = Math.max(total ?? 0, totalSpend ?? 0) || 1;

  return (
    <aside
      data-group-panel
      aria-label={`Edit ${group.name}`}
      className="flex basis-full flex-col gap-[18px] border-b border-line bg-card p-6 min-[1140px]:w-[340px] min-[1140px]:shrink-0 min-[1140px]:basis-auto min-[1140px]:sticky min-[1140px]:top-0 min-[1140px]:order-last min-[1140px]:max-h-screen min-[1140px]:overflow-y-auto min-[1140px]:border-b-0 min-[1140px]:border-l"
    >
      <div className="flex flex-col gap-2.5">
        <nav aria-label="Group path" className="text-xs text-ink-4">
          {group.path.slice(0, -1).map((name, index) => (
            <span key={index}>
              {name} <span aria-hidden="true">›</span>{" "}
            </span>
          ))}
          <strong className="text-ink-2">{group.name}</strong>
        </nav>
        <div className="flex items-start justify-between gap-2.5">
          <div className="flex items-center gap-3">
            <span
              aria-hidden="true"
              className={`inline-flex h-10 w-10 items-center justify-center rounded-[10px] font-semibold ${hue.tint} ${hue.ink}`}
            >
              {groupInitials(group.name)}
            </span>
            <div>
              <h2
                ref={heading}
                tabIndex={-1}
                className="text-lg font-semibold text-ink outline-none"
              >
                {group.name}
              </h2>
              <p className="mt-0.5 text-[13px] text-ink-4">
                {[
                  levelName,
                  subGroups.length && childLevelName
                    ? plural(subGroups.length, childLevelName)
                    : null,
                  plural(group.members, "person"),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            className="inline-flex h-10 w-10 items-center justify-center rounded-lg text-ink-4 hover:bg-ink/[0.06]"
          >
            <X size={16} />
          </button>
        </div>
      </div>

      <div className="flex flex-col gap-2.5 rounded-[10px] border border-line p-3.5">
        <span className="flex justify-between gap-3 text-[13px]">
          <span className="text-ink-2">
            {totalSpend === undefined
              ? "Loading spend…"
              : total == null
                ? `${money(totalSpend)} spent`
                : `${money(totalSpend)} of ${shortMoney(total)}`}
            {subGroups.length > 0 && childLevelName
              ? ` · incl. ${pluralWord(childLevelName)}`
              : ""}
          </span>
          {used != null && (
            <span
              className={`font-semibold ${used >= 80 ? "text-orange-ink" : "text-blue-ink"}`}
            >
              {used}%
            </span>
          )}
        </span>
        <span
          role="img"
          aria-label={`Spend split for ${group.name}`}
          className="flex h-2 gap-0.5 overflow-hidden rounded bg-line-soft"
        >
          {segments.map((segment) => (
            <span
              key={segment.name}
              style={{
                width: `${(segment.value / scale) * 100}%`,
                background: segment.color,
              }}
            />
          ))}
        </span>
        <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-3">
          {ownSpendState === "ready" ? (
            // A team with sub-teams has no people, so no spend of its own.
            subGroups.length > 0 ? null : (
              <span>
                <span
                  aria-hidden="true"
                  className="mr-1 inline-block h-2 w-2 rounded-sm"
                  style={{ background: "rgb(var(--ink-3))" }}
                />
                own {shortMoney(ownSpend)}
              </span>
            )
          ) : ownSpendState === "loading" ? (
            <span>Loading team details...</span>
          ) : (
            <span>Own spend unavailable</span>
          )}
          {subGroups.map((child) => (
            <span key={child.group.id}>
              <span
                aria-hidden="true"
                className="mr-1 inline-block h-2 w-2 rounded-sm"
                style={{ background: child.hue.color }}
              />
              {child.group.name} {shortMoney(child.group.group_spend)}
            </span>
          ))}
        </span>
      </div>

      {/* Team budgets come only from configuration: nobody edits them here. */}
      <div className={label}>
        {windowed ? "Budget in this window" : "Group budget"}
        <span className="text-sm font-normal text-ink-3">
          {total == null
            ? windowed
              ? "Unlimited"
              : "No budget"
            : shortMoney(total)}
        </span>
        {budgetGroup && (
          <span className="text-xs font-normal text-ink-4">
            {total == null
              ? windowed
                ? "No limit now. Budgets of teams above, if any, still stop spend."
                : "Not set in configuration. Budgets of teams above, if any, still stop spend."
              : windowed
                ? "Set in configuration. Owners split it among people."
                : "Set in configuration. Owners set people's amounts within it."}
          </span>
        )}
      </div>

      {!windowed && (
        <div className="grid grid-cols-2 gap-3">
          <div className={label}>
            Resets every
            <span className="text-sm font-normal text-ink-3">
              {durationLabel(group.duration) ?? "No automatic reset"}
            </span>
          </div>
          <div className={label}>
            Per-person limit
            <span className="text-sm font-normal text-ink-3">
              {(budgetGroup?.per_user ?? group.per_user) == null
                ? "No limit"
                : shortMoney(budgetGroup?.per_user ?? group.per_user)}
            </span>
          </div>
          <p className="col-span-2 -mt-1 text-xs text-ink-4">
            {limitOrigin(group, subGroups.length > 0).description}
          </p>
        </div>
      )}

      {subGroups.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <span className="text-[13px] font-semibold text-ink-2">
            {childLevelName
              ? pluralWord(childLevelName).replace(/^./, (c) => c.toUpperCase())
              : "Sub-groups"}
          </span>
          <span className="flex flex-wrap gap-x-1 text-[13px] text-ink-3">
            {childNames.map((name, index) => (
              <button
                key={subGroups[index].group.id}
                type="button"
                onClick={() => onSelect(subGroups[index].group.id)}
                className="text-blue-ink hover:underline"
              >
                {name}
                {index < childNames.length - 1 ? "," : ""}
              </button>
            ))}
          </span>
        </div>
      )}

      {!windowed && budgetGroup?.overcommitted && subGroups.length > 0 && (
        <p role="status" className="text-sm text-orange-ink">
          {overcommitWarning}
        </p>
      )}
      {group.sync_error && (
        <p role="alert" className="text-sm text-orange-ink">
          {group.sync_error}
        </p>
      )}
    </aside>
  );
}
