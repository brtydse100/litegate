import { useEffect, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { BarChart3, Network } from "lucide-react";
import { api } from "../api/client";
import DismissibleMessage from "./DismissibleMessage";
import Breadcrumb from "./organization/Breadcrumb";
import GroupPanel from "./organization/GroupPanel";
import OrgReport from "./organization/OrgReport";
import PeopleTable from "./organization/PeopleTable";
import WindowSplits from "./organization/WindowSplits";
import { LoadingBlock } from "./LoadingBlock";
import {
  groupInitials,
  hueFor,
  palette,
  limitOrigin,
  percent,
  plural,
  reached,
  shortMoney,
  type Group,
} from "./organization/orgModel";
import type { OrganizationGroup } from "../types/organization";

const NEAR = 80;
const ATTENTION = 85;
/** Rows indent up to this many levels before the table re-roots. */
const MAX_DEPTH = 3;
const columns =
  "grid min-w-[700px] grid-cols-[minmax(0,2fr)_minmax(0,0.7fr)_minmax(0,1.9fr)_minmax(0,0.8fr)] items-center gap-4";

function greeting(email?: string) {
  const hour = new Date().getHours();
  const part = hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening";
  const local = email?.split("@")[0]?.split(/[._-]/)[0] ?? "";
  const name = local ? local[0].toUpperCase() + local.slice(1) : "";
  return `Good ${part}${name ? `, ${name}` : ""}`;
}

function within(group: Pick<Group, "path">, ancestor: Pick<Group, "path">) {
  return (
    group.path.length > ancestor.path.length &&
    ancestor.path.every((name, index) => group.path[index] === name)
  );
}

function treeOrder(
  groups: Group[],
  expanded: (id: string) => boolean,
  parent: string | null,
): Group[] {
  return groups
    .filter((group) => group.parent_id === parent)
    .flatMap((group) => [
      group,
      ...(expanded(group.id) ? treeOrder(groups, expanded, group.id) : []),
    ]);
}

function Metric({
  caption,
  children,
  sub,
  bar,
}: {
  caption: string;
  children: React.ReactNode;
  sub: string;
  bar?: number | null;
}) {
  return (
    // Phones: one grouped list, label left and figure right. Wider: tiles.
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 px-4 py-3 sm:flex sm:flex-col sm:items-stretch sm:gap-1 sm:rounded-xl sm:border sm:border-line-soft sm:bg-card sm:px-[18px] sm:py-4">
      <span className="col-start-1 row-start-1 text-sm font-medium text-ink sm:text-[13px] sm:text-ink-4">
        {caption}
      </span>
      <span className="col-start-2 row-span-2 row-start-1 inline-flex items-center gap-2 text-[17px] font-semibold tabular-nums text-ink sm:gap-2.5 sm:text-[26px] sm:tracking-[-0.01em]">
        {children}
      </span>
      <span className="col-start-1 row-start-2 text-[13px] text-ink-4">
        {sub}
      </span>
      {bar != null && (
        <span className="col-span-2 mt-2 block h-1.5 rounded-full bg-well">
          <span
            className="block h-1.5 rounded-full bg-blue"
            style={{ width: `${Math.min(100, bar)}%` }}
          />
        </span>
      )}
    </div>
  );
}

export default function AdminOrganization({
  email,
  isAdmin = false,
}: {
  email?: string;
  /** Global administrators also see gateway readiness. */
  isAdmin?: boolean;
}) {
  const navigate = useNavigate();
  // Selected top-level departments; empty means the first one.
  const [rootChoices, setRootChoices] = useState<string[]>([]);
  const [tableChoice, setTableChoice] = useState<string | null>(null);
  const [nodeId, setNodeId] = useState<string | null>(null);
  const [allGroupsReport, setAllGroupsReport] = useState(false);
  const [requestedParents, setRequestedParents] = useState<Set<string>>(
    () => new Set(),
  );
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [expandAll, setExpandAll] = useState(false);
  const [showIssues, setShowIssues] = useState(false);
  const [showTeamIssues, setShowTeamIssues] = useState(false);
  const [showAllAttention, setShowAllAttention] = useState(false);
  const opener = useRef<HTMLElement | null>(null);
  const reportButton = useRef<HTMLButtonElement | null>(null);

  const rootsQuery = useQuery({
    queryKey: ["organization-children", ""],
    queryFn: () => api.organizationChildren(),
    staleTime: 60000,
    refetchInterval: 60000,
  });
  const enabled = rootsQuery.data?.enabled === true;
  const childQueries = useQueries({
    queries: [...requestedParents].map((parent) => ({
      queryKey: ["organization-children", parent],
      queryFn: () => api.organizationChildren(parent),
      staleTime: 60000,
      refetchInterval: expanded.has(parent) ? 60000 : (false as const),
    })),
  });
  // Descendant spend totals from the server's shared, minute-old team listing.
  const totals = useQuery({
    queryKey: ["organization-overview"],
    queryFn: api.organization,
    enabled,
    // Once per page open (and on Refresh); served from the shared team listing.
    staleTime: 60000,
    refetchOnWindowFocus: false,
  });
  const status = useQuery({
    queryKey: ["system-status"],
    queryFn: api.getSystemStatus,
    enabled: enabled && isAdmin,
    refetchInterval: 30_000,
  });
  const budgets = useQuery({
    queryKey: ["organization-budgets"],
    queryFn: api.organizationBudgets,
    enabled,
    retry: false,
    // An open window changes on its own: keep its spend and name current.
    refetchInterval: (query) => (query.state.data?.windows ? 60000 : false),
  });
  const windowed = !!budgets.data?.windows;
  // Group and people reports show the open window: load them again when it changes.
  const client = useQueryClient();
  const openWindow = budgets.data?.windows?.open;
  const shownWindow = useRef(openWindow);
  useEffect(() => {
    if (![undefined, openWindow].includes(shownWindow.current))
      for (const name of ["overview", "children", "group", "users"])
        void client.invalidateQueries({ queryKey: [`organization-${name}`] });
    shownWindow.current = openWindow;
  }, [client, openWindow]);

  const levels = rootsQuery.data?.levels ?? [];
  const roots = rootsQuery.data?.groups ?? [];
  const loaded = new Map<string, Group>();
  for (const group of [
    ...roots,
    ...childQueries.flatMap((query) => query.data?.groups ?? []),
  ])
    loaded.set(group.id, group);
  const full = new Map<string, OrganizationGroup>(
    (totals.data?.groups ?? []).map((group) => [group.id, group]),
  );
  // Overview groups fill in rows that were not expanded yet (e.g. from
  // "Needs attention"); loaded nodes keep their own has_children flag.
  for (const group of full.values())
    if (!loaded.has(group.id))
      loaded.set(group.id, {
        ...group,
        has_children: [...full.values()].some(
          (other) => other.parent_id === group.id,
        ),
      });
  const withSpend = (group: Group): Group => ({
    ...group,
    group_spend: full.get(group.id)?.group_spend ?? group.group_spend,
    sync_error: full.get(group.id)?.sync_error ?? group.sync_error,
  });
  const groups = [...loaded.values()].map(withSpend);
  const byId = new Map(groups.map((group) => [group.id, group]));

  const chosen = roots.filter((item) => rootChoices.includes(item.id));
  const activeRoots = (chosen.length ? chosen : roots.slice(0, 1)).map(
    (item): Group => byId.get(item.id) ?? item,
  );
  const activeIds = activeRoots.map((item) => item.id);
  const multi = activeRoots.length > 1;
  const allActive = activeRoots.length === roots.length;
  // With one department the page works inside it; with several it combines them.
  const root = multi ? undefined : activeRoots[0];
  const ownerOf = (group: Group) =>
    activeRoots.find((item) => item.id === group.id || within(group, item));
  const drilled = byId.get(tableChoice ?? "");
  const tableRoot = drilled && ownerOf(drilled) ? drilled : root;
  // Rows indent from the table base; several departments start one level up.
  const baseLevel = tableRoot
    ? tableRoot.level
    : (activeRoots[0]?.level ?? 0) - 1;
  const rootChildren = groups
    .filter((group) => group.parent_id === root?.id)
    .map((group) => group.id);
  const hue = (group: Group) =>
    multi || group.id === root?.id
      ? hueFor(
          group,
          null,
          byId,
          roots.map((item) => item.id),
        )
      : hueFor(group, root?.id ?? null, byId, rootChildren);
  const depth = (group: Group) => group.level - baseLevel - 1;
  const isExpanded = (id: string) => {
    const group = byId.get(id);
    if (!group?.has_children) return false;
    return expanded.has(id) || (expandAll && depth(group) < MAX_DEPTH - 1);
  };
  const rows = tableRoot
    ? treeOrder(groups, isExpanded, tableRoot.id)
    : activeRoots.flatMap((item) => [
        item,
        ...(isExpanded(item.id) ? treeOrder(groups, isExpanded, item.id) : []),
      ]);

  const canExpand = rows.some(
    (group) => group.has_children && depth(group) < MAX_DEPTH - 1,
  );

  // Load the table root's children and, in expand-all mode, every visible branch.
  const wanted = [
    tableRoot?.has_children ? tableRoot.id : null,
    ...rows
      .filter((group) => group.has_children && isExpanded(group.id))
      .map((group) => group.id),
  ]
    .filter((id): id is string => !!id && !requestedParents.has(id))
    .join("\n");
  useEffect(() => {
    if (wanted)
      setRequestedParents(
        (current) => new Set([...current, ...wanted.split("\n")]),
      );
  }, [wanted]);

  const selected = nodeId ? byId.get(nodeId) : undefined;
  const trail: Group[] = [];
  for (
    let step = selected;
    step;
    step = step.parent_id ? byId.get(step.parent_id) : undefined
  )
    trail.unshift(step);
  if (nodeId && rootsQuery.data && !selected && !totals.isPending)
    setNodeId(null);
  const detail = useQuery({
    queryKey: ["organization-group", nodeId],
    queryFn: () => api.organizationGroup(nodeId!),
    enabled: enabled && !!selected,
    staleTime: 60000,
  });

  function request(id: string) {
    if (byId.get(id)?.has_children)
      setRequestedParents((current) => new Set(current).add(id));
  }
  function closeGroup() {
    setNodeId(null);
    // The panel unmounts; put focus back where the user started.
    requestAnimationFrame(() => {
      if (opener.current?.isConnected) opener.current.focus();
      opener.current = null;
    });
  }
  function closeAllGroupsReport() {
    setAllGroupsReport(false);
    requestAnimationFrame(() => reportButton.current?.focus());
  }
  function select(id: string) {
    const group = byId.get(id);
    if (!group) return;
    const active = document.activeElement;
    if (active instanceof HTMLElement && !active.closest("[data-group-panel]"))
      opener.current = active;
    setNodeId(id);
    setAllGroupsReport(false);
    request(id);
    const owner = roots.find((item) => item.id === id || within(group, item));
    const combined = multi && !!owner;
    if (owner && !activeIds.includes(owner.id))
      setRootChoices(multi ? [...activeIds, owner.id] : [owner.id]);
    // Reveal the row: expand its ancestors, re-rooting when it sits too deep.
    // In a combined view the department row itself must be open too.
    const chain: Group[] = combined && owner && owner.id !== id ? [owner] : [];
    let parent = group.parent_id ? byId.get(group.parent_id) : undefined;
    while (parent && parent.id !== (owner?.id ?? null)) {
      chain.splice(combined ? 1 : 0, 0, parent);
      parent = parent.parent_id ? byId.get(parent.parent_id) : undefined;
    }
    const base = owner ?? root;
    const relative = group.level - (base?.level ?? 0) - (combined ? 0 : 1);
    const anchor =
      relative >= MAX_DEPTH && group.parent_id
        ? byId.get(group.parent_id)
        : undefined;
    setTableChoice(anchor?.id ?? null);
    setExpanded((current) => {
      const next = new Set(current);
      chain.forEach((item) => next.add(item.id));
      return next;
    });
    chain.forEach((item) => request(item.id));
  }
  function toggle(group: Group) {
    if (depth(group) >= MAX_DEPTH - 1) {
      setTableChoice(group.id);
      request(group.id);
      return;
    }
    const open = isExpanded(group.id);
    setExpandAll(false);
    setExpanded((current) => {
      const next = new Set(current);
      if (expandAll)
        rows
          .filter((row) => isExpanded(row.id))
          .forEach((row) => next.add(row.id));
      if (open) next.delete(group.id);
      else next.add(group.id);
      return next;
    });
    if (!open) request(group.id);
  }
  function chooseRoots(ids: string[]) {
    if (!ids.length) return;
    // Keep configuration order, and open each department in a combined view.
    const next = roots.map((item) => item.id).filter((id) => ids.includes(id));
    setRootChoices(next);
    setTableChoice(null);
    setNodeId(null);
    setShowAllAttention(false);
    if (next.length > 1) {
      setExpanded((current) => new Set([...current, ...next]));
      next.forEach(request);
    }
  }
  const toggleRoot = (id: string) =>
    chooseRoots(
      activeIds.includes(id)
        ? activeIds.filter((item) => item !== id)
        : [...activeIds, id],
    );

  const refreshing =
    rootsQuery.isFetching ||
    totals.isFetching ||
    childQueries.some((query) => query.isFetching);
  const refreshButton = (
    <button
      type="button"
      disabled={refreshing}
      onClick={() => {
        void rootsQuery.refetch();
        void totals.refetch();
        void budgets.refetch();
        childQueries.forEach((query) => {
          void query.refetch();
        });
        if (selected) void detail.refetch();
      }}
      className="min-h-10 rounded-lg bg-ink/[0.06] px-3 text-sm text-ink hover:bg-ink/10 disabled:opacity-50"
    >
      Refresh organization
    </button>
  );

  if (rootsQuery.isPending)
    return (
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-7 sm:px-8">
        <LoadingBlock label="Loading organization…" className="h-28" />
        <LoadingBlock label="Loading groups…" className="h-72" />
      </div>
    );
  if (rootsQuery.error)
    return (
      <div className="flex flex-col items-start gap-3 p-8">
        <p
          role="alert"
          className="rounded-lg border border-transparent bg-danger-tint p-4 text-sm text-danger"
        >
          {rootsQuery.error.message}
        </p>
        {refreshButton}
      </div>
    );
  if (!enabled)
    return (
      <div className="p-8">
        <section className="rounded-xl border border-line-soft bg-card p-8">
          <Network className="text-blue" aria-hidden="true" />
          <h1 className="mt-4 text-lg font-semibold text-ink">Organization</h1>
          <p className="mt-2 text-sm text-ink-4">
            Configure organizationHierarchy in your deployment configuration to
            organize users and manage their budgets.
          </p>
          <div className="mt-4">{refreshButton}</div>
        </section>
      </div>
    );

  const rootTotals = activeRoots
    .map((item) => full.get(item.id))
    .filter((item): item is OrganizationGroup => !!item);
  const subtree = [...full.values()].filter((group) =>
    activeRoots.some((item) => within(group, item)),
  );
  // Health checks cover the selected departments themselves, not only their
  // descendants: their own LiteLLM teams can fail or near budget too.
  const checked = [...rootTotals, ...subtree];
  const spendKnown =
    rootTotals.length === activeRoots.length &&
    rootTotals.every((item) => item.group_spend != null);
  const combinedSpend = spendKnown
    ? rootTotals.reduce((sum, item) => sum + (item.group_spend ?? 0), 0)
    : undefined;
  const combinedTarget = activeRoots.every((item) => item.group_total != null)
    ? activeRoots.reduce((sum, item) => sum + (item.group_total ?? 0), 0)
    : null;
  const combinedMembers = activeRoots.reduce(
    (sum, item) => sum + item.members,
    0,
  );
  const scopeName = activeRoots.map((item) => item.name).join(" + ");
  const near = checked.filter((group) =>
    reached(group.group_spend, group.group_total, NEAR),
  );
  const issues = rootsQuery.data?.issues ?? [];
  const teamIssues = rootsQuery.data?.team_issues ?? [];
  const extraKeys = rootsQuery.data?.blocked_extra_keys ?? [];
  const syncErrors = checked.filter((group) => group.sync_error);
  const attention: Array<{
    key: string;
    tone: string;
    title: string;
    sub: string;
    action: string;
    button: string;
    onClick: () => void;
  }> = [
    ...(issues.length
      ? [
          {
            key: "issues",
            tone: "bg-blue",
            title: `${plural(issues.length, "person")} without a group`,
            sub: issues[0].error,
            action: showIssues ? "Hide" : "Details",
            button: "bg-blue-tint text-blue-ink",
            onClick: () => setShowIssues((value) => !value),
          },
        ]
      : []),
    ...(teamIssues.length
      ? [
          {
            key: "team-issues",
            tone: "bg-blue",
            title: `${plural(teamIssues.length, "team")} to review in LiteLLM`,
            sub: `${teamIssues[0].name}: ${teamIssues[0].error}`,
            action: showTeamIssues ? "Hide" : "Details",
            button: "bg-blue-tint text-blue-ink",
            onClick: () => setShowTeamIssues((value) => !value),
          },
        ]
      : []),
    ...syncErrors.map((group) => ({
      key: `sync-${group.id}`,
      tone: "bg-orange",
      title: `${group.name} policy not synced`,
      sub: group.sync_error ?? "",
      action: "View",
      button: "bg-orange-tint text-orange-ink",
      onClick: () => select(group.id),
    })),
    ...(extraKeys.length
      ? [
          {
            key: "extra-keys",
            tone: "bg-blue",
            title: `${plural(extraKeys.length, "person")} with blocked extra keys`,
            sub: extraKeys
              .map((item) => `${item.user_id}: ${item.keys.join(", ")}`)
              .join("; "),
            action: "Open keys",
            button: "bg-blue-tint text-blue-ink",
            onClick: () => void navigate("/keys?blocked=true"),
          },
        ]
      : []),
    // Budget warnings come last so they never push problems out of view.
    ...checked
      .filter((group) =>
        reached(group.group_spend, group.group_total, ATTENTION),
      )
      .map((group) => ({
        group,
        used: percent(group.group_spend, group.group_total) ?? 0,
      }))
      .sort((left, right) => right.used - left.used)
      .map(({ group, used }) => ({
        key: `budget-${group.id}`,
        tone: "bg-orange",
        title: `${group.name} at ${used}%`,
        sub: group.path.join(" › "),
        action: "Review",
        button: "bg-orange-tint text-orange-ink",
        onClick: () => select(group.id),
      })),
  ];
  const attentionExpanded = showAllAttention && attention.length > 3;
  // A list that shrinks to three or fewer starts collapsed when it grows again.
  if (showAllAttention && attention.length <= 3) setShowAllAttention(false);
  const shownAttention = attentionExpanded ? attention : attention.slice(0, 3);
  // Only claim health once every signal shown here has actually loaded.
  const gatewayReady = isAdmin ? status.data?.ready === true : true;
  const healthy =
    gatewayReady &&
    !totals.isPending &&
    !totals.isError &&
    !issues.length &&
    !teamIssues.length &&
    !syncErrors.length;
  // A single department splits by its children; several by department.
  const directChildren = multi
    ? activeRoots
    : groups.filter((group) => group.parent_id === root?.id);
  const splitTotal = directChildren.reduce(
    (sum, group) => sum + (group.group_spend ?? 0),
    0,
  );
  const rootLevel = activeRoots[0] ? levels[activeRoots[0].level] : undefined;
  const childLevel = (group: Group) => levels[group.level + 1];
  const splitLevel = multi ? rootLevel : root && childLevel(root);
  const chainRoot = tableRoot ? ownerOf(tableRoot) : undefined;
  const tableChain: Group[] = [];
  for (
    let item: Group | undefined = tableRoot;
    item && chainRoot && item.id !== chainRoot.id;
    item = item.parent_id ? byId.get(item.parent_id) : undefined
  )
    tableChain.unshift(item);
  const childCount = (group: Group) =>
    groups.filter((item) => item.parent_id === group.id).length;
  // A single team without sub-teams has nothing to drill into.
  const leafScope = !multi && !!root && !root.has_children;
  // Every department selected reports on all groups; otherwise the selection.
  const reportNodes = selected
    ? [selected.id]
    : allGroupsReport
      ? allActive
        ? []
        : activeIds
      : null;
  // "All groups" only when several departments are combined; a single one
  // (for example a team owner's own team) is named.
  const reportScope = allActive && roots.length > 1 ? "all groups" : scopeName;
  // Owners see their team's budget plan in place of the admin-only gateway.
  const plannedRows =
    budgets.data?.groups.filter((group) => activeIds.includes(group.id)) ?? [];
  const planned =
    plannedRows.length === activeRoots.length &&
    plannedRows.length > 0 &&
    // Without a budget there is no remainder: show no target, not $0.
    plannedRows.every((group) => group.remainder !== null)
      ? {
          assigned: plannedRows.reduce((sum, group) => sum + group.assigned, 0),
          allocated: plannedRows.reduce(
            (sum, group) => sum + group.allocated,
            0,
          ),
        }
      : null;
  // A planned budget is the team's effective target.
  const spendTarget = planned ? planned.assigned : combinedTarget;
  const reportUsers = allActive
    ? (rootsQuery.data?.total_users ?? 0)
    : combinedMembers;
  const reportToggle = (
    <button
      type="button"
      ref={reportButton}
      onClick={() => setAllGroupsReport((open) => !open)}
      aria-label={`${allGroupsReport ? "Hide report" : "Usage report"}, ${reportScope}, ${plural(reportUsers, "user")}`}
      className="inline-flex min-h-10 items-center gap-1.5 rounded-lg bg-blue-solid px-3.5 text-sm font-semibold text-paper hover:brightness-110"
    >
      <BarChart3 size={15} aria-hidden="true" />
      {allGroupsReport ? "Hide report" : "Usage report"}
    </button>
  );

  return (
    <div className="flex flex-wrap content-start min-[1140px]:flex-nowrap">
      {/* First in the page so narrow screens show it above the report;
          wide screens move it beside the report. */}
      {selected && (
        <GroupPanel
          key={selected.id}
          group={selected}
          hue={hue(selected)}
          levelName={levels[selected.level]}
          childLevelName={childLevel(selected)}
          subGroups={groups
            .filter((group) => group.parent_id === selected.id)
            // Descendants share their branch colour in the table; in the
            // panel each sub-group needs its own to tell segments apart.
            .map((group, index) => ({
              group,
              hue: palette[index % palette.length],
            }))}
          totalSpend={totals.isPending ? undefined : selected.group_spend}
          ownSpend={detail.data?.group_spend}
          ownSpendState={
            detail.isPending ? "loading" : detail.error ? "error" : "ready"
          }
          windowed={windowed}
          budgetGroup={budgets.data?.groups.find(
            (group) => group.id === selected.id,
          )}
          onClose={closeGroup}
          onSelect={select}
        />
      )}
      <div className="flex min-w-0 flex-[999_1_560px] flex-col gap-[22px] px-4 py-7 sm:px-8">
        <Breadcrumb trail={trail} onOpen={select} onClose={closeGroup} />
        <div className="flex flex-wrap items-end justify-between gap-3.5">
          <div>
            <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-ink">
              Organization
            </h1>
            <p className="mt-1 text-[15px] font-medium text-ink-2">
              {greeting(email)}
            </p>
            <p className="text-[15px] text-ink-4">
              {status.data && !status.data.ready
                ? "The gateway is not ready."
                : healthy
                  ? "Everything is healthy."
                  : issues.length || teamIssues.length || syncErrors.length
                    ? "Some items need attention."
                    : isAdmin && status.isError
                      ? "Gateway status is unavailable."
                      : totals.isError
                        ? "Group spend is unavailable."
                        : "Checking status…"}
              {near.length > 0 && (
                <>
                  {" "}
                  <span className="font-semibold text-orange-ink">
                    {plural(near.length, "group")}
                  </span>{" "}
                  {near.length === 1 ? "is" : "are"} at {NEAR}% or more of their
                  budget
                </>
              )}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            {roots.length === 1 && rootLevel && (
              // One team (a team owner's): name it where the picker would be.
              <>
                <span className="text-xs font-medium text-ink-4">
                  {rootLevel}
                </span>
                <span className="flex rounded-[10px] bg-well p-1">
                  <span className="flex min-h-9 items-center rounded-[7px] bg-segment px-3.5 text-sm font-medium text-ink shadow-[0_1px_2px_rgb(0_0_0/0.12)]">
                    {roots[0].name}
                  </span>
                </span>
              </>
            )}
            {roots.length > 1 && (
              <>
                {rootLevel && (
                  <span className="text-xs font-medium text-ink-4">
                    {rootLevel}
                  </span>
                )}
                <div
                  role="group"
                  aria-label={rootLevel ?? "Organization root"}
                  className="flex flex-wrap gap-1 rounded-[10px] bg-well p-1"
                >
                  {[
                    {
                      id: "all",
                      name: "All",
                      pressed: allActive,
                      onClick: () => chooseRoots(roots.map((item) => item.id)),
                    },
                    ...roots.map((item) => ({
                      id: item.id,
                      name: item.name,
                      pressed: activeIds.includes(item.id),
                      // From "All", a click narrows to that one; otherwise
                      // clicks add or remove teams from the combination.
                      onClick: () =>
                        allActive
                          ? chooseRoots([item.id])
                          : toggleRoot(item.id),
                    })),
                  ].map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      aria-pressed={item.pressed}
                      onClick={item.onClick}
                      className={`min-h-9 rounded-[7px] px-3.5 text-sm font-medium transition-colors duration-150 ${
                        item.pressed
                          ? "bg-segment text-ink shadow-[0_1px_2px_rgb(0_0_0/0.12)]"
                          : "text-ink-3 hover:text-ink"
                      }`}
                    >
                      {item.name}
                    </button>
                  ))}
                </div>
              </>
            )}
            {refreshButton}
          </div>
        </div>

        {activeRoots.length > 0 && (
          <div className="divide-y divide-line-soft overflow-hidden rounded-xl border border-line-soft bg-card sm:grid sm:grid-cols-2 sm:gap-3.5 sm:divide-y-0 sm:overflow-visible sm:rounded-none sm:border-0 sm:bg-transparent xl:grid-cols-4">
            <Metric
              caption={windowed ? "Spend this window" : "Spend this period"}
              sub={`of ${spendTarget == null ? "no target" : shortMoney(spendTarget)} · ${scopeName}${leafScope ? "" : " + all sub-groups"}`}
              bar={percent(combinedSpend, spendTarget)}
            >
              {totals.isPending ? (
                <span className="h-8 w-24 animate-pulse rounded bg-line-soft" />
              ) : (
                shortMoney(combinedSpend)
              )}
            </Metric>
            <Metric
              caption="People"
              sub={
                leafScope
                  ? `in ${scopeName}`
                  : `across ${plural(subtree.length || activeRoots.reduce((sum, item) => sum + childCount(item), 0), "group")}`
              }
            >
              {combinedMembers.toLocaleString()}
            </Metric>
            <Metric
              caption="Near budget"
              sub={`groups at ${NEAR}% or more used`}
            >
              {totals.isPending ? "—" : near.length}
            </Metric>
            {isAdmin && (
              <Metric
                caption="LiteLLM gateway"
                sub={
                  status.data
                    ? `DB ${status.data.dependencies?.database?.ok ? "ok" : "not ok"} · LiteLLM ${status.data.dependencies?.litellm?.ok ? "ok" : "not ok"}`
                    : status.isError
                      ? "Status unavailable"
                      : "Checking…"
                }
              >
                <span
                  aria-hidden="true"
                  className={`h-2 w-2 rounded-full ${
                    !status.data
                      ? "bg-ink-5"
                      : status.data.ready
                        ? "bg-green"
                        : "bg-danger"
                  }`}
                />
                {status.data
                  ? status.data.ready
                    ? "Ready"
                    : "Not ready"
                  : "—"}
              </Metric>
            )}
            {!isAdmin && (
              <Metric
                caption="Team budget"
                sub={
                  planned
                    ? windowed
                      ? "in the open window"
                      : `${shortMoney(planned.allocated)} split out · ${
                          planned.allocated > planned.assigned
                            ? `${shortMoney(planned.allocated - planned.assigned)} over`
                            : `${shortMoney(planned.assigned - planned.allocated)} left`
                        }`
                    : leafScope && root.per_user != null
                      ? `${shortMoney(root.per_user)} per person`
                      : windowed
                        ? "No limit right now"
                        : "No per-person limit"
                }
              >
                {planned
                  ? shortMoney(planned.assigned)
                  : combinedTarget == null
                    ? "No target"
                    : shortMoney(combinedTarget)}
              </Metric>
            )}
          </div>
        )}

        <div className="flex flex-wrap gap-4">
          {activeRoots.length > 0 && directChildren.length > 0 && (
            <section
              aria-label="Spend split"
              className="flex min-w-0 flex-[999_1_420px] flex-col gap-3.5 rounded-xl border border-line-soft bg-card px-5 py-[18px]"
            >
              <div className="flex flex-wrap justify-between gap-2 text-sm">
                <span className="font-semibold text-ink">
                  Where {scopeName}’s budget goes{" "}
                  <span className="font-normal text-ink-4">
                    · by {splitLevel?.toLowerCase() ?? "group"}, incl.
                    sub-groups
                  </span>
                </span>
                <span className="text-ink-4">
                  {totals.isPending
                    ? "Loading…"
                    : `${shortMoney(combinedSpend)} spent`}
                </span>
              </div>
              {totals.isPending ? (
                <span className="h-3.5 animate-pulse rounded-[7px] bg-line-soft" />
              ) : splitTotal > 0 ? (
                <div
                  role="img"
                  aria-label={`Spend split across ${plural(directChildren.length, splitLevel ?? "group")}`}
                  className="flex h-3.5 gap-0.5 overflow-hidden rounded-[7px]"
                >
                  {directChildren
                    .filter((group) => (group.group_spend ?? 0) > 0)
                    .map((group) => (
                      <span
                        key={group.id}
                        className={hue(group).bar}
                        style={{ flex: `${group.group_spend} 1 0` }}
                      />
                    ))}
                </div>
              ) : (
                <p className="text-sm text-ink-4">
                  {windowed
                    ? "No spend in this window yet."
                    : "No spend this period yet."}
                </p>
              )}
              <div className="flex flex-wrap gap-x-[18px] gap-y-2 text-[13px] text-ink-2">
                {directChildren.map((group) => (
                  <span
                    key={group.id}
                    className="inline-flex items-center gap-1.5"
                  >
                    <span
                      aria-hidden="true"
                      className={`h-[9px] w-[9px] rounded-[3px] ${hue(group).bar}`}
                    />
                    {group.name}{" "}
                    <span className="text-ink-4">
                      {shortMoney(group.group_spend)}
                    </span>
                  </span>
                ))}
              </div>
            </section>
          )}

          <section
            aria-label="Needs attention"
            className="flex min-w-0 flex-[1_1_300px] flex-col rounded-xl border border-line-soft bg-card px-5 py-4"
          >
            <h2 className="mb-1.5 text-sm font-semibold text-ink">
              Needs attention
            </h2>
            {attention.length ? (
              shownAttention.map((item) => (
                <div
                  key={item.key}
                  className="flex items-center justify-between gap-2.5 border-t border-line-soft py-2.5"
                >
                  <span className="inline-flex min-w-0 items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className={`h-2 w-2 shrink-0 rounded-full ${item.tone}`}
                    />
                    <span className="min-w-0">
                      <span className="block text-sm font-semibold text-ink">
                        {item.title}
                      </span>
                      <span className="block truncate text-xs text-ink-4">
                        {item.sub}
                      </span>
                    </span>
                  </span>
                  <button
                    type="button"
                    onClick={item.onClick}
                    aria-label={`${item.action}: ${item.title}`}
                    className={`min-h-9 shrink-0 rounded-lg px-3 text-[13px] font-semibold ${item.button}`}
                  >
                    {item.action}
                  </button>
                </div>
              ))
            ) : (
              <p className="border-t border-line-soft py-2.5 text-sm text-ink-4">
                {totals.isPending ? "Checking…" : "Nothing needs attention."}
              </p>
            )}
            {attention.length > 3 && (
              <button
                type="button"
                onClick={() => setShowAllAttention(!attentionExpanded)}
                aria-expanded={attentionExpanded}
                className="mt-1 self-start rounded-lg px-1 py-1.5 text-[13px] font-semibold text-blue-ink hover:underline"
              >
                {attentionExpanded
                  ? "Show fewer"
                  : `Show ${attention.length - 3} more`}
              </button>
            )}
          </section>
        </div>

        {showIssues && issues.length > 0 && (
          <DismissibleMessage
            role="alert"
            messageKey={issues
              .map((issue) => `${issue.user_id}:${issue.error}`)
              .join("|")}
            className="rounded-xl border border-transparent bg-orange-tint p-4 text-sm text-orange-ink"
          >
            <p className="font-medium">Some memberships need attention</p>
            <ul className="mt-2 space-y-1">
              {issues.map((issue, index) => (
                <li key={`${issue.user_id}-${index}`}>
                  {issue.user_id}: {issue.error}
                </li>
              ))}
            </ul>
          </DismissibleMessage>
        )}

        {showTeamIssues && teamIssues.length > 0 && (
          <DismissibleMessage
            role="alert"
            messageKey={teamIssues
              .map((issue) => `${issue.team_id}:${issue.error}`)
              .join("|")}
            className="rounded-xl border border-transparent bg-orange-tint p-4 text-sm text-orange-ink"
          >
            <p className="font-medium">Some LiteLLM teams need attention</p>
            <ul className="mt-2 space-y-1">
              {teamIssues.map((issue) => (
                <li key={`${issue.team_id}-${issue.error}`}>
                  <span className="break-words">
                    {issue.name} ({issue.team_id}): {issue.error}
                  </span>
                </li>
              ))}
            </ul>
          </DismissibleMessage>
        )}

        {budgets.data?.windows && (
          <WindowSplits
            key={`windows:${selected?.id ?? activeIds.join(",")}`}
            view={budgets.data}
            groupIds={selected ? [selected.id] : activeIds}
          />
        )}

        {leafScope && (
          // A team of people starts on its people, for quick budget edits.
          <PeopleTable
            standalone
            nodeIds={[root.id]}
            title={`People in ${root.name}`}
            totalUsers={root.members}
            budgets={budgets.data}
            actions={
              <>
                <button
                  type="button"
                  aria-pressed={nodeId === root.id}
                  onClick={() => select(root.id)}
                  className="min-h-10 rounded-lg bg-ink/[0.06] px-3 text-sm text-ink hover:bg-ink/10"
                >
                  Team details
                </button>
                {!selected && reportToggle}
              </>
            }
          />
        )}

        {activeRoots.length > 0 && !leafScope && (
          <section
            aria-label="Groups"
            className="overflow-hidden rounded-xl border border-line-soft bg-card"
          >
            <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-line px-5 py-3.5">
              <div className="flex flex-wrap items-center gap-3">
                <h2 className="text-base font-semibold text-ink">
                  Groups in {tableRoot ? tableRoot.name : scopeName}
                </h2>
                {tableRoot && (
                  <button
                    type="button"
                    aria-pressed={nodeId === tableRoot.id}
                    aria-label={`${tableRoot.name}, ${plural(tableRoot.members, "user")}`}
                    onClick={() => select(tableRoot.id)}
                    className="min-h-8 rounded-lg px-2 text-[13px] font-semibold text-blue-ink hover:bg-blue-tint"
                  >
                    Open {tableRoot.name}
                  </button>
                )}
                <nav
                  aria-label={tableChain.length ? "Table path" : "Levels"}
                  className="inline-flex flex-wrap items-center gap-1.5 text-xs text-ink-3"
                >
                  {tableChain.length
                    ? [chainRoot!, ...tableChain].map((item, index, all) => (
                        <span key={item.id} className="inline-flex gap-1.5">
                          {index > 0 && <span aria-hidden="true">›</span>}
                          {index < all.length - 1 ? (
                            <button
                              type="button"
                              onClick={() =>
                                setTableChoice(
                                  item.id === chainRoot!.id ? null : item.id,
                                )
                              }
                              className="rounded-md bg-line-soft px-2 py-[3px] text-blue-ink hover:underline"
                            >
                              {item.name}
                            </button>
                          ) : (
                            <span
                              aria-current="location"
                              className="rounded-md bg-line-soft px-2 py-[3px]"
                            >
                              {item.name}
                            </span>
                          )}
                        </span>
                      ))
                    : levels.slice(baseLevel + 1).map((level, index) => (
                        <span key={level} className="inline-flex gap-1.5">
                          {index > 0 && <span aria-hidden="true">›</span>}
                          <span className="rounded-md bg-line-soft px-2 py-[3px]">
                            {level}
                          </span>
                        </span>
                      ))}
                </nav>
              </div>
              <div className="flex gap-2">
                {canExpand && (
                  <button
                    type="button"
                    onClick={() => {
                      if (expandAll) setExpanded(new Set());
                      setExpandAll((value) => !value);
                    }}
                    className="min-h-10 rounded-lg bg-ink/[0.06] px-3 text-sm text-ink hover:bg-ink/10"
                  >
                    {expandAll ? "Collapse all" : "Expand all"}
                  </button>
                )}
                {!selected && reportToggle}
              </div>
            </div>
            <div className="overflow-x-auto">
              <div
                className={`${columns} border-b border-line-soft px-5 py-2.5 text-xs font-medium text-ink-4`}
              >
                <span>Group</span>
                <span>People</span>
                <span>Spend · incl. sub-groups</span>
                <span>{windowed ? "Personal limits" : "Per person"}</span>
              </div>
              <div role="list" aria-label="Organization groups">
                {rows.map((group) => {
                  const level = levels[group.level];
                  const children = childLevel(group);
                  const count = childCount(group);
                  const used = percent(group.group_spend, group.group_total);
                  const tag = limitOrigin(group).tag;
                  const color = hue(group);
                  const active = group.id === nodeId;
                  const open = isExpanded(group.id);
                  return (
                    <div
                      role="listitem"
                      key={group.id}
                      className={`relative ${columns} border-b border-line-soft px-5 py-[11px] text-sm text-ink ${
                        active ? "bg-blue-tint" : "hover:bg-ink/[0.03]"
                      }`}
                    >
                      <button
                        type="button"
                        aria-pressed={active}
                        aria-label={`${group.name}, ${plural(group.members, "user")}`}
                        onClick={() => select(group.id)}
                        className="absolute inset-0 z-0 w-full"
                      />
                      <span
                        className="pointer-events-none relative inline-flex min-w-0 items-center gap-2"
                        style={{
                          paddingLeft: Math.max(0, depth(group)) * 34,
                        }}
                      >
                        {group.has_children ? (
                          <button
                            type="button"
                            aria-expanded={open}
                            aria-label={`${open ? "Collapse" : "Expand"} ${group.path.join(" → ")}`}
                            onClick={() => toggle(group)}
                            className="pointer-events-auto relative z-10 -ml-1.5 inline-flex h-7 w-7 items-center justify-center rounded text-sm text-ink-3 hover:bg-ink/[0.06]"
                          >
                            <span aria-hidden="true">{open ? "▾" : "▸"}</span>
                          </button>
                        ) : (
                          <span className="w-4" />
                        )}
                        <span
                          aria-hidden="true"
                          className={`inline-flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-[7px] text-xs font-semibold ${
                            depth(group) === 0
                              ? `${color.tint} ${color.ink}`
                              : `bg-well ${color.ink}`
                          }`}
                        >
                          {groupInitials(group.name)}
                        </span>
                        <span className="min-w-0">
                          <span
                            className={`block truncate ${group.has_children ? "font-semibold" : "font-medium"}`}
                          >
                            {group.name}
                          </span>
                          <span className="block text-xs text-ink-4">
                            {[
                              level,
                              group.has_children && children && count
                                ? plural(count, children)
                                : null,
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </span>
                        </span>
                      </span>
                      <span className="pointer-events-none relative text-ink-3">
                        {group.members}
                      </span>
                      <span className="pointer-events-none relative flex flex-col gap-[5px]">
                        {totals.isPending ? (
                          <>
                            <span className="h-3.5 w-28 animate-pulse rounded bg-line-soft" />
                            <span className="h-[5px] animate-pulse rounded-[3px] bg-line-soft" />
                          </>
                        ) : (
                          <>
                            <span className="flex justify-between text-[13px]">
                              <span>
                                {shortMoney(group.group_spend)}{" "}
                                <span className="text-ink-4">
                                  /{" "}
                                  {group.group_total == null
                                    ? "no target"
                                    : shortMoney(group.group_total)}
                                </span>
                              </span>
                              {used != null && (
                                <span
                                  className={`font-semibold ${used >= NEAR ? "text-orange-ink" : "text-ink-3"}`}
                                >
                                  {used}%
                                </span>
                              )}
                            </span>
                            <span className="block h-[5px] rounded-[3px] bg-line-soft">
                              <span
                                className={`block h-[5px] rounded-[3px] ${color.bar}`}
                                style={{
                                  width: `${Math.min(100, used ?? 0)}%`,
                                }}
                              />
                            </span>
                          </>
                        )}
                      </span>
                      <span className="pointer-events-none relative text-[13px] text-ink-3">
                        {windowed ? (
                          group.has_children ? (
                            "—"
                          ) : budgets.data?.groups.find(
                              (item) => item.id === group.id,
                            )?.split ? (
                            "Split saved"
                          ) : (
                            "None"
                          )
                        ) : (
                          <>
                            {group.per_user == null
                              ? "No limit"
                              : shortMoney(group.per_user)}{" "}
                            <span className="text-xs text-ink-4">{tag}</span>
                          </>
                        )}
                      </span>
                    </div>
                  );
                })}
              </div>
              {childQueries.map((query, index) =>
                query.error ? (
                  <p
                    key={[...requestedParents][index]}
                    role="alert"
                    className="px-5 py-2.5 text-[13px] text-danger"
                  >
                    {query.error.message}{" "}
                    <button
                      type="button"
                      className="font-semibold underline"
                      onClick={() => void query.refetch()}
                    >
                      Retry children
                    </button>
                  </p>
                ) : query.isPending ? (
                  <p
                    key={[...requestedParents][index]}
                    className="px-5 py-2.5 text-[13px] text-ink-4"
                  >
                    Loading child groups...
                  </p>
                ) : null,
              )}
              {totals.error && (
                <p role="alert" className="px-5 py-2.5 text-[13px] text-danger">
                  Spend totals are unavailable: {totals.error.message}
                </p>
              )}
              {levels.length - baseLevel - 2 > MAX_DEPTH && (
                <p className="px-5 pb-3 pt-2.5 text-[13px] text-ink-4">
                  Deeper levels open in their own view
                </p>
              )}
            </div>
          </section>
        )}

        {selected && !leafScope && (
          // A chosen team shows everyone in it, sub-teams included.
          <PeopleTable
            standalone
            // Distinct from the report's key, which can be the same group id.
            key={`people-${selected.id}`}
            nodeIds={[selected.id]}
            title={`People in ${selected.name}`}
            totalUsers={selected.members}
            budgets={budgets.data}
          />
        )}

        {reportNodes !== null && (
          <OrgReport
            key={reportNodes.join(",") || "all"}
            nodeIds={reportNodes}
            title={selected?.name ?? reportScope}
            selected={selected ?? (leafScope ? root : undefined)}
            nextLevel={
              selected
                ? childLevel(selected)
                : multi || allActive
                  ? rootLevel
                  : root && childLevel(root)
            }
            totalUsers={reportUsers}
            onSelectChild={select}
            hidePeople={!!selected || leafScope}
            onClose={
              selected
                ? closeGroup
                : allGroupsReport
                  ? closeAllGroupsReport
                  : undefined
            }
          />
        )}
      </div>
    </div>
  );
}
