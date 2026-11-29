import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Users } from "lucide-react";
import { api } from "../../api/client";
import WindowSplitEditor, { allowance } from "../WindowSplitEditor";
import { money, type Group } from "./orgModel";
import type { TeamWindowSplitView } from "../../types";

const count = (value: number, one: string, many = `${one}s`) =>
  `${value} ${value === 1 ? one : many}`;

/** One team's split, shared by its section header and its editor. */
function useSplit(teamId: string) {
  return useQuery({
    queryKey: ["window-split", teamId],
    queryFn: () => api.teamWindowSplit(teamId),
  });
}

function summary(view: TeamWindowSplitView) {
  const open = view.windows.find((item) => item.id === view.open_window);
  const members = view.members.length;
  const ids = view.members.map((member) => member.user_id);
  const over =
    view.split !== null &&
    view.windows.some(
      (item) =>
        item.cap !== null &&
        ids.reduce(
          (sum, user) =>
            sum +
            (allowance(view.split!, item.cap, item.id, user, ids.length) ?? 0),
          0,
        ) >
          item.cap + 1e-9,
    );
  return {
    text: [
      `${members} ${members === 1 ? "member" : "members"}`,
      !open
        ? "no window open"
        : open.cap === null
          ? "open window unlimited"
          : `${money(open.cap)} this window`,
    ].join(" · "),
    badge: view.split === null ? "Team cap only" : "Split saved",
    over,
  };
}

/**
 * A team section: closed by default; opening it shows the team's editor, or
 * for a group with sub-teams its own members and each sub-team as nested
 * sections. Once opened the content stays mounted, so unsaved changes survive
 * closing it again.
 */
function TeamSection({
  group,
  groups,
  label,
  direct,
}: {
  group: Group;
  groups: Group[];
  label?: string;
  /** The group's own members only, not its sub-teams. */
  direct?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState(false);
  const view = useSplit(group.team_id);
  const nested = !direct && group.has_children;
  const info = view.data && !nested ? summary(view.data) : null;
  return (
    <li>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          setOpen(!open);
          setSeen(true);
        }}
        className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-ink/[0.03]"
      >
        <ChevronRight
          size={16}
          aria-hidden="true"
          className={`shrink-0 text-ink-4 transition-transform ${open ? "rotate-90" : ""}`}
        />
        <span className="min-w-0 flex-1">
          <span className="block font-medium text-ink">
            {label ?? group.name}
          </span>
          <span className="block text-xs text-ink-4">
            {nested
              ? `${count(groups.filter((item) => item.parent_id === group.id).length, "team")} · ${count(group.members, "person", "people")}`
              : info
                ? info.text
                : view.isError
                  ? "Split unavailable"
                  : "Loading…"}
          </span>
        </span>
        {info?.over && (
          <span
            className="text-xs text-orange-ink"
            title="Limits exceed the team budget"
          >
            ⚠
          </span>
        )}
        {info && (
          <span
            className={`rounded px-2 py-0.5 text-xs ${
              info.badge === "Split saved"
                ? "bg-blue-tint text-blue-ink"
                : "bg-ink/[0.06] text-ink-3"
            }`}
          >
            {info.badge}
          </span>
        )}
        {view.data && !view.data.can_edit && !nested && (
          <span className="rounded bg-ink/[0.06] px-2 py-0.5 text-xs text-ink-3">
            View only
          </span>
        )}
      </button>
      {seen && (
        <div hidden={!open} className="border-t border-line-soft pl-6">
          {nested ? (
            <BranchSections group={group} groups={groups} />
          ) : (
            <div className="p-4">
              <WindowSplitEditor teamId={group.team_id} />
            </div>
          )}
        </div>
      )}
    </li>
  );
}

/** A group's own members (when it has any) and each sub-team, all closed. */
function BranchSections({ group, groups }: { group: Group; groups: Group[] }) {
  const own = useSplit(group.team_id);
  const children = groups.filter((item) => item.parent_id === group.id);
  return (
    <ul className="divide-y divide-line-soft">
      {!!own.data?.members.length && (
        <TeamSection
          group={group}
          groups={groups}
          label={`${group.name} · direct members`}
          direct
        />
      )}
      {children.map((child) => (
        <TeamSection key={child.id} group={child} groups={groups} />
      ))}
    </ul>
  );
}

/**
 * The Organization page's people card while budget windows are on: a team of
 * people shows its split editor directly; a group with sub-teams lists them
 * as collapsed sections, nested down to the people.
 */
export default function SplitPeople({
  group,
  groups,
  actions,
}: {
  group: Group;
  groups: Group[];
  actions?: ReactNode;
}) {
  return (
    <section className="rounded-xl border border-line-soft bg-card">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line-soft px-4 py-3">
        <h2 className="flex items-center gap-2 text-[15px] font-semibold text-ink">
          <Users size={16} aria-hidden="true" className="text-ink-4" />
          People in {group.name}
        </h2>
        {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
      </div>
      <p className="border-b border-line-soft px-4 py-2.5 text-xs text-ink-4">
        Budget windows are on: each team's window budget is split among its
        members. Limits can add up to more than the team's budget; the team
        stops once it reaches it.
      </p>
      {group.has_children ? (
        <BranchSections group={group} groups={groups} />
      ) : (
        <div className="p-4">
          <WindowSplitEditor teamId={group.team_id} />
        </div>
      )}
    </section>
  );
}
