import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import DismissibleMessage from "./DismissibleMessage";
import { LoadingBlock } from "./LoadingBlock";
import { windowSummary } from "./BudgetWindows";
import { money } from "./organization/orgModel";
import { buttonGhost, buttonPrimary, buttonSecondary, fieldInput } from "./ui";
import type { TeamWindowSplitView, WindowSplit } from "../types";

type Mode = WindowSplit["mode"];
type Values = Record<string, string>;
interface Draft {
  mode: Mode;
  default: Values;
  windows: Record<string, Values>;
}

const DEFAULT_TAB = "default";

function toStrings(values: Record<string, number>): Values {
  return Object.fromEntries(
    Object.entries(values).map(([user, value]) => [user, String(value)]),
  );
}

function toNumbers(values: Values): Record<string, number> {
  return Object.fromEntries(
    Object.entries(values)
      .filter(([, value]) => value.trim() !== "")
      .map(([user, value]) => [user, Number(value)]),
  );
}

function initialDraft(view: TeamWindowSplitView): Draft {
  const split = view.split;
  return {
    mode: split?.mode ?? "percent",
    default: toStrings(split?.default ?? {}),
    windows: Object.fromEntries(
      Object.entries(split?.windows ?? {}).map(([id, values]) => [
        id,
        toStrings(values),
      ]),
    ),
  };
}

export function toSplit(draft: Draft): WindowSplit {
  return {
    mode: draft.mode,
    default: toNumbers(draft.default),
    windows: Object.fromEntries(
      Object.entries(draft.windows).map(([id, values]) => [
        id,
        toNumbers(values),
      ]),
    ),
  };
}

/** A member's limit in one window, as the server computes it; null is no limit. */
export function allowance(
  split: WindowSplit,
  cap: number | null,
  windowId: string,
  user: string,
  members: number,
): number | null {
  if (cap === null) return null;
  const values = split.windows[windowId] ?? split.default;
  if (!(user in values)) return members ? cap / members : cap;
  return split.mode === "percent" ? (cap * values[user]) / 100 : values[user];
}

/**
 * Lets a team leader split each budget window's team budget among members,
 * as percentages or dollar amounts, with a default and optional per-window
 * splits. Values may add up to more than the window: the team still stops
 * at its window budget.
 */
export default function WindowSplitEditor({ teamId }: { teamId: string }) {
  const client = useQueryClient();
  const view = useQuery({
    queryKey: ["window-split", teamId],
    queryFn: () => api.teamWindowSplit(teamId),
  });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [tab, setTab] = useState(DEFAULT_TAB);
  const [confirmReset, setConfirmReset] = useState(false);
  const done = (next: TeamWindowSplitView) => {
    client.setQueryData(["window-split", teamId], next);
    // The team list shows which teams have a split.
    void client.invalidateQueries({ queryKey: ["window-split-teams"] });
    setDraft(null);
    setConfirmReset(false);
  };
  const reload = () =>
    void client.invalidateQueries({ queryKey: ["window-split", teamId] });
  const save = useMutation({
    mutationFn: (split: WindowSplit) => api.saveWindowSplit(teamId, split),
    onSuccess: done,
    onError: reload,
  });
  const reset = useMutation({
    mutationFn: () => api.resetWindowSplit(teamId),
    onSuccess: done,
    onError: reload,
  });

  if (view.isPending)
    return <LoadingBlock label="Loading member split…" className="h-40" />;
  if (view.isError)
    return (
      <p role="alert" className="text-sm text-danger">
        {(view.error as Error).message}
      </p>
    );
  const data = view.data;
  const current = draft ?? initialDraft(data);
  const split = toSplit(current);
  const dirty = draft !== null;
  const members = data.members.map((member) => member.user_id);
  const window = data.windows.find((item) => item.id === tab);
  const custom = window ? current.windows[window.id] : undefined;
  const values = window ? (custom ?? current.default) : current.default;
  const editing = !window || custom !== undefined;
  const hasValues =
    Object.keys(split.default).length > 0 ||
    Object.keys(split.windows).length > 0;
  const error = (save.error ?? reset.error) as Error | null;
  const pending = save.isPending || reset.isPending;
  const shown = window ? [window] : data.windows;
  const readOnly = !data.can_edit;
  const over = shown.flatMap((item) => {
    if (item.cap === null) return [];
    const total = members.reduce(
      (sum, user) =>
        sum + (allowance(split, item.cap, item.id, user, members.length) ?? 0),
      0,
    );
    return total > item.cap + 1e-9
      ? [{ id: item.id, name: windowSummary(item), total, cap: item.cap }]
      : [];
  });

  function update(next: Draft) {
    setDraft(next);
    save.reset();
  }
  function setValue(user: string, value: string) {
    const nextValues = { ...values, [user]: value };
    update(
      window && custom !== undefined
        ? {
            ...current,
            windows: { ...current.windows, [window.id]: nextValues },
          }
        : { ...current, default: nextValues },
    );
  }
  function setMode(mode: Mode) {
    if (mode === current.mode) return;
    // Amounts mean something else in the other mode: start from equal shares.
    update({ mode, default: {}, windows: {} });
  }
  function customize(on: boolean) {
    if (!window) return;
    const windows = { ...current.windows };
    if (on) windows[window.id] = { ...current.default };
    else delete windows[window.id];
    update({ ...current, windows });
  }

  return (
    <div className="flex flex-col gap-4">
      {readOnly && (
        <p className="rounded-lg bg-ink/[0.05] px-3 py-2.5 text-sm text-ink-2">
          Your team: a parent team owner or administrator sets this split.
        </p>
      )}
      {data.split === null && !dirty && (
        <p className="rounded-lg bg-blue-tint px-3 py-2.5 text-sm text-ink-2">
          No member limits yet: only the team's window budget applies.
          {!readOnly &&
            " Save a split to give each member their own limit in every window."}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="radiogroup"
          aria-label="Split members by"
          className="inline-flex rounded-lg bg-ink/[0.06] p-0.5"
        >
          {(["percent", "dollars"] as const).map((mode) => (
            <button
              key={mode}
              type="button"
              role="radio"
              aria-checked={current.mode === mode}
              disabled={readOnly}
              onClick={() => setMode(mode)}
              className={`min-h-9 rounded-md px-3 text-sm font-medium ${
                current.mode === mode
                  ? "bg-card text-ink shadow-sm"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              {mode === "percent" ? "Percent of window" : "Dollar amount"}
            </button>
          ))}
        </div>
        {!readOnly && (
          <p className="text-xs text-ink-4">
            Leave a member empty for an equal share. Switching clears the
            amounts.
          </p>
        )}
      </div>

      <div
        role="tablist"
        aria-label="Split for"
        className="flex flex-wrap gap-1 border-b border-line-soft"
      >
        {[{ id: DEFAULT_TAB, label: "Every window" }, ...data.windows].map(
          (item) => {
            const isWindow = item.id !== DEFAULT_TAB;
            const name = isWindow
              ? windowSummary(item as (typeof data.windows)[number])
              : "Every window";
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={tab === item.id}
                onClick={() => setTab(item.id)}
                className={`-mb-px border-b-2 px-3 py-2 text-sm ${
                  tab === item.id
                    ? "border-blue font-semibold text-ink"
                    : "border-transparent text-ink-3 hover:text-ink"
                }`}
              >
                {name}
                {isWindow && item.id === data.open_window && (
                  <span className="ml-1.5 rounded bg-green-tint px-1.5 py-0.5 text-[11px] text-green-ink">
                    Open now
                  </span>
                )}
                {isWindow && item.id in current.windows && (
                  <span className="ml-1.5 text-[11px] text-ink-4">custom</span>
                )}
              </button>
            );
          },
        )}
      </div>

      {window && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-ink-3">
          <span>
            {window.cap === null
              ? "Unlimited window: members have no limits."
              : `Team budget in this window: ${money(window.cap)}.`}{" "}
            {custom === undefined
              ? "Uses the split for every window."
              : "Has its own split."}
          </span>
          {!readOnly && (
            <button
              type="button"
              onClick={() => customize(custom === undefined)}
              className={`${buttonGhost} px-2`}
            >
              {custom === undefined
                ? "Set a split for this window"
                : "Use the split for every window"}
            </button>
          )}
        </div>
      )}

      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="text-xs text-ink-4">
            <tr>
              <th className="py-2 pr-3 font-medium">Member</th>
              <th className="py-2 pr-3 font-medium">
                {current.mode === "percent" ? "Share" : "Amount"}
              </th>
              {shown.map((item) => (
                <th key={item.id} className="py-2 pr-3 font-medium">
                  Limit{window ? "" : ` · ${windowSummary(item)}`}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.members.map((member) => {
              const own = member.user_id === data.actor_user_id;
              return (
                <tr key={member.user_id} className="border-t border-line-soft">
                  <td className="py-2 pr-3">
                    <span className="text-ink">
                      {member.email || member.user_id}
                    </span>
                    {own && (
                      <span className="ml-1.5 text-xs text-ink-4">(you)</span>
                    )}
                    {member.role === "admin" && (
                      <span className="ml-1.5 text-xs text-ink-4">
                        team admin
                      </span>
                    )}
                  </td>
                  <td className="py-2 pr-3">
                    <span className="flex w-[9.5rem] items-center gap-1.5">
                      {current.mode === "dollars" && (
                        <span className="text-ink-4">$</span>
                      )}
                      <input
                        type="number"
                        min="0"
                        max={current.mode === "percent" ? 100 : undefined}
                        step="any"
                        aria-label={`${current.mode === "percent" ? "Share" : "Amount"} for ${member.email || member.user_id}`}
                        placeholder="Equal share"
                        disabled={readOnly || !editing || pending}
                        value={values[member.user_id] ?? ""}
                        onChange={(event) =>
                          setValue(member.user_id, event.target.value)
                        }
                        className={`${fieldInput} min-w-0`}
                      />
                      {current.mode === "percent" && (
                        <span className="text-ink-4">%</span>
                      )}
                    </span>
                  </td>
                  {shown.map((item) => {
                    const limit = allowance(
                      split,
                      item.cap,
                      item.id,
                      member.user_id,
                      members.length,
                    );
                    return (
                      <td key={item.id} className="py-2 pr-3 text-ink-2">
                        {limit === null ? "No limit" : money(limit)}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <OvercommitNotice items={over} single={!!window} />

      {error && (
        <DismissibleMessage
          role="alert"
          messageKey={error.message}
          className="text-sm text-danger"
        >
          {error.message}
        </DismissibleMessage>
      )}

      {readOnly ? null : confirmReset ? (
        <div
          role="group"
          aria-label="Confirm split reset"
          className="rounded-lg bg-orange-tint p-3"
        >
          <p className="text-sm font-semibold text-ink">
            Reset everyone to an equal split?
          </p>
          <p className="mt-1 text-xs text-ink-3">
            Every amount, including the per-window splits, is removed. Each
            member gets an equal share of every window.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={pending}
              onClick={() => reset.mutate()}
              className={buttonPrimary}
            >
              {reset.isPending ? "Resetting…" : "Reset split"}
            </button>
            <button
              type="button"
              disabled={pending}
              onClick={() => {
                setConfirmReset(false);
                reset.reset();
              }}
              className={buttonSecondary}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 border-t border-line-soft pt-3">
          <button
            type="button"
            disabled={(!dirty && data.split !== null) || pending}
            onClick={() => save.mutate(split)}
            className={buttonPrimary}
          >
            {save.isPending ? "Saving…" : "Save split"}
          </button>
          <button
            type="button"
            disabled={!dirty || pending}
            onClick={() => {
              setDraft(null);
              save.reset();
            }}
            className={buttonSecondary}
          >
            Cancel
          </button>
          {data.split !== null && (hasValues || dirty) && (
            <button
              type="button"
              disabled={pending}
              onClick={() => setConfirmReset(true)}
              className={`${buttonGhost} ml-auto`}
            >
              Reset to equal split
            </button>
          )}
        </div>
      )}
    </div>
  );
}

const WARNINGS_OPEN = "litegate-split-warnings-open";

/** One line when limits exceed a window's team budget; details open on request (remembered). */
function OvercommitNotice({
  items,
  single,
}: {
  items: { id: string; name: string; total: number; cap: number }[];
  single: boolean;
}) {
  const [open, setOpen] = useState(
    () => localStorage.getItem(WARNINGS_OPEN) === "true",
  );
  if (!items.length) return null;
  function toggle() {
    localStorage.setItem(WARNINGS_OPEN, String(!open));
    setOpen(!open);
  }
  return (
    <div className="rounded-lg bg-orange-tint px-3 py-2 text-xs text-ink-2">
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex w-full items-center justify-between gap-2 text-left"
      >
        <span className="font-semibold text-ink">
          ⚠ Limits exceed the team budget
          {single
            ? ""
            : ` in ${items.length} ${items.length === 1 ? "window" : "windows"}`}
        </span>
        <span className="text-blue-ink">
          {open ? "Hide details" : "Show details"}
        </span>
      </button>
      {open && (
        <ul className="mt-2 flex flex-col gap-1">
          {items.map((item) => (
            <li key={item.id}>
              {single ? "Limits add up to" : `${item.name}: limits add up to`}{" "}
              {money(item.total)} of {money(item.cap)}.
            </li>
          ))}
          <li className="text-ink-3">
            The team stops at its budget, so whoever spends first can use it.
          </li>
        </ul>
      )}
    </div>
  );
}
