import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Clock } from "lucide-react";
import { api } from "../../api/client";
import type {
  BudgetGroup,
  BudgetUser,
  BudgetView,
  BudgetWindow,
  BudgetWindows,
} from "../../types/budgets";
import DismissibleMessage from "../DismissibleMessage";
import { plural, shortMoney } from "./orgModel";

const EVERY = "";
const dayNames: Record<string, string> = {
  mon: "Mon",
  tue: "Tue",
  wed: "Wed",
  thu: "Thu",
  fri: "Fri",
  sat: "Sat",
  sun: "Sun",
};

/** "Mon–Fri 08:00–13:00"; consecutive days become a range. */
export function windowHours(item: BudgetWindow) {
  const order = Object.keys(dayNames);
  const runs: string[][] = [];
  for (const day of item.days) {
    const run = runs[runs.length - 1];
    if (run && order.indexOf(day) === order.indexOf(run[run.length - 1]) + 1)
      run.push(day);
    else runs.push([day]);
  }
  const days =
    item.days.length === 7
      ? "Every day"
      : runs
          .map((run) =>
            run.length > 2
              ? `${dayNames[run[0]]}–${dayNames[run[run.length - 1]]}`
              : run.map((day) => dayNames[day]).join(", "),
          )
          .join(", ");
  const [start, end] = item.hours.split("-");
  return `${days} ${start === end && start === "00:00" ? "all day" : `${start}–${end}`}`;
}

/** A moment in the schedule's own timezone, such as "Mon 08:00". */
export function windowTime(value: string, timezone: string) {
  return new Intl.DateTimeFormat("en-GB", {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: timezone,
  })
    .format(new Date(value))
    .replace(",", "");
}

function status(windows: BudgetWindows) {
  if (windows.open)
    return `${windows.open} is open until ${windowTime(windows.until, windows.timezone)}`;
  const next = windows.items.find((item) => item.next_start === windows.until);
  return `No window is open, so nothing is limited. ${next ? `${next.name} opens ${windowTime(windows.until, windows.timezone)}` : ""}`;
}

/** The window a dollar amount for "every window" belongs to: the open one, else the next limited one. */
function reference(group: BudgetGroup, windows: BudgetWindows, name: string) {
  const budget = (item: string) =>
    group.windows?.find((value) => value.name === item)?.budget ?? null;
  const upcoming = [...windows.items]
    .sort((left, right) =>
      (left.next_start ?? "").localeCompare(right.next_start ?? ""),
    )
    .map((item) => item.name);
  const found = (
    name !== EVERY ? [name] : [windows.open ?? "", ...upcoming]
  ).find((item) => budget(item));
  return found ? { name: found, budget: budget(found)! } : null;
}

const rounded = (value: number) => String(Math.round(value * 100) / 100);

const quiet =
  "min-h-9 rounded-lg bg-ink/[0.06] px-3 text-[13px] font-medium text-ink hover:bg-ink/10 disabled:opacity-40";

function Segment({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { id: string; name: string; disabled?: boolean; title?: string }[];
  value: string;
  onChange: (id: string) => void;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className="flex flex-wrap gap-1 rounded-[10px] bg-well p-1"
    >
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          aria-pressed={option.id === value}
          disabled={option.disabled}
          title={option.title}
          onClick={() => onChange(option.id)}
          className={`min-h-8 rounded-[7px] px-3 text-[13px] font-medium disabled:opacity-40 ${
            option.id === value
              ? "bg-segment text-ink shadow-[0_1px_2px_rgb(0_0_0/0.12)]"
              : "text-ink-3 hover:text-ink"
          }`}
        >
          {option.name}
        </button>
      ))}
    </div>
  );
}

type Unit = "percent" | "dollars";

/** One team's people and their shares of its window budgets. */
function SplitEditor({
  group,
  view,
}: {
  group: BudgetGroup;
  view: BudgetView;
}) {
  const client = useQueryClient();
  const windows = view.windows!;
  const [name, setName] = useState(EVERY);
  const [unit, setUnit] = useState<Unit>("percent");
  // Unsaved input per window, so looking at another window loses nothing.
  const [drafts, setDrafts] = useState<Record<string, Record<string, string>>>(
    {},
  );
  const forget = (window: string) =>
    setDrafts((all) => {
      const next = { ...all };
      delete next[window];
      return next;
    });
  const options = {
    onSuccess: (next: BudgetView) => {
      client.setQueryData(["organization-budgets"], next);
    },
    // Someone else saved first: load their version and keep the input here.
    onError: () =>
      void client.invalidateQueries({ queryKey: ["organization-budgets"] }),
  };
  const save = useMutation({
    mutationFn: ({ shares }: { shares: Record<string, number> | null }) =>
      api.saveWindowSplit(group.id, {
        revision: view.revision,
        window: name || null,
        unit,
        shares,
      }),
    ...options,
  });
  const reset = useMutation({
    mutationFn: () => api.resetWindowSplit(group.id, view.revision),
    ...options,
  });
  const pending = save.isPending || reset.isPending;
  const error = save.error ?? reset.error;
  const base = reference(group, windows, name);

  if (!group.users.length)
    return (
      <p className="text-[13px] text-ink-4">
        Nobody in this team has signed in yet.
      </p>
    );
  if (!base)
    return (
      <p className="text-[13px] text-ink-4">
        Every window is unlimited for this team, so there is nothing to split.
      </p>
    );

  const own = group.split?.windows[name];
  const saved = own ?? group.split?.default ?? {};
  const shown = (percent: number | undefined, as: Unit = unit) =>
    percent === undefined
      ? ""
      : rounded(as === "percent" ? percent : (percent * base.budget) / 100);
  const draft = drafts[name] ?? {};
  const text = (user: BudgetUser) =>
    draft[user.user_id] ?? shown(saved[user.user_id]);
  const equal = 100 / group.users.length;
  const percentOf = (user: BudgetUser) => {
    // Untouched values keep their saved precision.
    const typed = draft[user.user_id];
    if (typed === undefined) return saved[user.user_id];
    if (typed === "") return undefined;
    return unit === "percent"
      ? Number(typed)
      : (Number(typed) / base.budget) * 100;
  };
  const total = group.users.reduce(
    (sum, user) => sum + (percentOf(user) ?? equal),
    0,
  );
  const dirty = Object.keys(draft).length > 0;

  function changeUnit(next: Unit) {
    if (next === unit) return;
    setDrafts((all) =>
      Object.fromEntries(
        Object.entries(all).map(([window, values]) => {
          const budget = reference(group, windows, window)?.budget ?? 0;
          return [
            window,
            Object.fromEntries(
              Object.entries(values).map(([user, value]) => [
                user,
                value === ""
                  ? ""
                  : rounded(
                      next === "percent"
                        ? (Number(value) / budget) * 100
                        : (Number(value) * budget) / 100,
                    ),
              ]),
            ),
          ];
        }),
      ),
    );
    setUnit(next);
  }
  function submit() {
    const shares: Record<string, number> = {};
    for (const user of group.users) {
      const typed = draft[user.user_id];
      const percent = saved[user.user_id];
      if (typed !== undefined) {
        if (typed !== "") shares[user.user_id] = Number(typed);
      } else if (percent !== undefined)
        shares[user.user_id] =
          unit === "percent" ? percent : roundedMicro(percent, base!.budget);
    }
    save.mutate({ shares }, { onSuccess: () => forget(name) });
  }

  return (
    <form
      aria-label={`Split for ${group.name}`}
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
      className="flex flex-col gap-3"
    >
      <div className="flex flex-wrap items-center gap-2.5">
        <Segment
          label="Window to split"
          value={name}
          onChange={setName}
          options={[
            { id: EVERY, name: "Every window" },
            ...(group.windows ?? []).map((item) => ({
              id: item.name,
              name: item.name,
              disabled: !item.budget,
              title: item.budget
                ? undefined
                : item.budget === 0
                  ? "This window's budget is $0"
                  : "Unlimited: nothing to split",
            })),
          ]}
        />
        <Segment
          label="Unit"
          value={unit}
          onChange={(next) => changeUnit(next as Unit)}
          options={[
            { id: "percent", name: "%" },
            { id: "dollars", name: "$" },
          ]}
        />
      </div>
      <p className="text-xs text-ink-4">
        {group.split === null
          ? "Nobody has a personal limit yet. Saving a split gives everyone one."
          : name !== EVERY && !own
            ? `${name} follows the split for every window. Saving here gives it its own.`
            : "Leave a share empty for an equal share."}
        {name === EVERY && unit === "dollars"
          ? ` Dollar amounts are for ${base.name} (${shortMoney(base.budget)}) and are saved as a share, so other windows scale with their budget.`
          : ""}
      </p>
      <ul className="divide-y divide-line-soft">
        {group.users.map((user) => {
          const label = user.email || user.user_id;
          const percent = percentOf(user);
          return (
            <li
              key={user.user_id}
              className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 py-2.5"
            >
              <span className="min-w-0 text-[13px] font-medium text-ink-2">
                <span className="break-all">{label}</span>
                {!user.can_edit && (
                  <span className="block font-normal text-ink-4">
                    Your own share is set by a parent team or a system
                    administrator
                  </span>
                )}
              </span>
              <span className="flex items-center gap-3">
                <span className="text-xs tabular-nums text-ink-4">
                  {group.split === null && !dirty
                    ? "No personal limit"
                    : `${shortMoney(
                        Math.round((percent ?? equal) * base.budget * 100) /
                          10000,
                      )} in ${base.name}`}
                </span>
                <span className="flex h-9 w-28 items-center rounded-lg border border-line-input bg-card px-2.5 focus-within:outline focus-within:outline-2 focus-within:outline-blue">
                  {unit === "dollars" && (
                    <span aria-hidden="true" className="text-xs text-ink-4">
                      $
                    </span>
                  )}
                  <input
                    aria-label={`Share for ${label}`}
                    type="number"
                    min="0"
                    max={unit === "percent" ? 100 : base.budget}
                    step="any"
                    placeholder="Equal"
                    disabled={!user.can_edit}
                    value={text(user)}
                    onChange={(event) => {
                      const value = event.target.value;
                      setDrafts((all) => ({
                        ...all,
                        [name]: { ...all[name], [user.user_id]: value },
                      }));
                    }}
                    className="w-full min-w-0 border-0 bg-transparent px-1 text-xs text-ink focus:outline-none disabled:opacity-60"
                  />
                  {unit === "percent" && (
                    <span aria-hidden="true" className="text-xs text-ink-4">
                      %
                    </span>
                  )}
                </span>
              </span>
            </li>
          );
        })}
      </ul>
      {(dirty || group.split !== null) && total > 100.005 && (
        <details className="rounded-lg bg-orange-tint px-3 py-2 text-[13px] text-orange-ink">
          <summary className="cursor-pointer font-medium">
            Shares add up to {rounded(total)}%
          </summary>
          <p className="mt-1.5">
            That is allowed. The team still stops at its own budget, so people
            who spend first can leave less for the others.
          </p>
        </details>
      )}
      {error && (
        <DismissibleMessage
          role="alert"
          messageKey={error.message}
          className="rounded-lg bg-danger-tint px-3 py-2 text-[13px] text-danger"
        >
          {error.message}
        </DismissibleMessage>
      )}
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          disabled={pending || !dirty}
          className="min-h-9 rounded-lg bg-blue-solid px-3.5 text-[13px] font-semibold text-paper hover:brightness-110 disabled:opacity-40"
        >
          Save split
        </button>
        <button
          type="button"
          disabled={pending}
          onClick={() =>
            reset.mutate(undefined, { onSuccess: () => setDrafts({}) })
          }
          className={quiet}
        >
          {group.split === null ? "Split equally" : "Reset to equal split"}
        </button>
        {name !== EVERY && own && (
          <button
            type="button"
            disabled={pending}
            onClick={() =>
              save.mutate({ shares: null }, { onSuccess: () => forget(name) })
            }
            className={quiet}
          >
            Use the split for every window
          </button>
        )}
        {dirty && (
          <button
            type="button"
            disabled={pending}
            onClick={() => forget(name)}
            className={quiet}
          >
            Discard changes
          </button>
        )}
      </div>
    </form>
  );
}

/** Dollars at the backend's six decimal places. */
function roundedMicro(percent: number, budget: number) {
  return Math.round(percent * budget * 1e4) / 1e6;
}

/** Each window's budget for one team; configuration is the only place to change them. */
function WindowBudgets({
  group,
  windows,
}: {
  group: BudgetGroup;
  windows: BudgetWindows;
}) {
  return (
    <ul
      aria-label={`Window budgets of ${group.name}`}
      className="flex flex-wrap gap-2"
    >
      {windows.items.map((item) => {
        const budget = group.windows?.find((value) => value.name === item.name);
        const open = item.name === windows.open;
        return (
          <li
            key={item.name}
            className={`flex min-w-[9.5rem] flex-col gap-0.5 rounded-[10px] border px-3 py-2 text-xs text-ink-4 ${open ? "border-blue bg-blue-tint" : "border-line"}`}
          >
            <span className="flex justify-between gap-3 text-[13px] font-semibold text-ink">
              {item.name}
              {open && (
                <span className="font-medium text-blue-ink">Open now</span>
              )}
            </span>
            <span>{windowHours(item)}</span>
            <span className="text-[13px] tabular-nums text-ink-2">
              {budget?.budget == null
                ? "Unlimited"
                : open && group.used != null
                  ? `${shortMoney(group.used)} of ${shortMoney(budget.budget)}`
                  : shortMoney(budget.budget)}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function TeamSection({
  group,
  view,
  nested,
}: {
  group: BudgetGroup;
  view: BudgetView;
  nested: boolean;
}) {
  // Closed on every visit; once opened it stays mounted, so closing it again
  // keeps unsaved input.
  const [opened, setOpened] = useState(false);
  const children = view.groups.filter((item) => item.parent_id === group.id);
  const content = (
    <div className="flex flex-col gap-3.5">
      <WindowBudgets group={group} windows={view.windows!} />
      {children.length ? (
        <div className="overflow-hidden rounded-[10px] border border-line">
          {children.map((child) => (
            <TeamSection key={child.id} group={child} view={view} nested />
          ))}
        </div>
      ) : (
        <SplitEditor group={group} view={view} />
      )}
    </div>
  );
  if (!nested) return content;
  return (
    <details
      className="border-b border-line-soft last:border-b-0"
      onToggle={(event) => {
        // Toggle events of nested teams must not open this one.
        if (event.target === event.currentTarget && event.currentTarget.open)
          setOpened(true);
      }}
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3.5 py-3 text-sm hover:bg-ink/[0.03] [&::-webkit-details-marker]:hidden">
        <ChevronRight
          size={15}
          aria-hidden="true"
          className="shrink-0 text-ink-4 transition-transform [details[open]>summary>&]:rotate-90"
        />
        <span className="font-medium text-ink">{group.name}</span>
        <span className="text-xs text-ink-4">
          {children.length
            ? plural(children.length, "team")
            : `${plural(group.users.length, "person")} · ${group.split ? "Split saved" : "No personal limits"}`}
        </span>
      </summary>
      {opened && <div className="px-3.5 pb-4 pt-1">{content}</div>}
    </details>
  );
}

/** The shared schedule, and each team's window budgets and split. */
export default function WindowSplits({
  view,
  groupIds,
}: {
  view: BudgetView;
  groupIds: string[];
}) {
  const groups = view.groups.filter((group) => groupIds.includes(group.id));
  if (!view.windows || !groups.length) return null;
  return (
    <section
      aria-label="Budget windows"
      className="flex flex-col gap-3.5 rounded-xl border border-line-soft bg-card px-5 py-[18px]"
    >
      <div>
        <h2 className="flex items-center gap-2 text-base font-semibold text-ink">
          <Clock size={16} aria-hidden="true" /> Budget windows
          {groups.length === 1 && (
            <span className="font-normal text-ink-4">· {groups[0].name}</span>
          )}
        </h2>
        <p className="mt-1 text-[13px] text-ink-3">
          {status(view.windows)} ({view.windows.timezone}).
        </p>
        <p className="mt-0.5 text-xs text-ink-4">
          Window budgets are set in configuration. Splits apply within about a
          minute.
        </p>
      </div>
      {groups.length === 1 ? (
        <TeamSection
          key={groups[0].id}
          group={groups[0]}
          view={view}
          nested={false}
        />
      ) : (
        <div className="overflow-hidden rounded-[10px] border border-line">
          {groups.map((group) => (
            <TeamSection key={group.id} group={group} view={view} nested />
          ))}
        </div>
      )}
    </section>
  );
}
