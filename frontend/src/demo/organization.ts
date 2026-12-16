import type {
  OrganizationGroup,
  OrganizationChildren,
  OrganizationGroupDetail,
  OrganizationOverview,
  OrganizationUsage,
  OrganizationUserPage,
  UsageMetrics,
} from "../types/organization";
import type { TeamInfo } from "../types";

const groups: OrganizationGroup[] = [
  {
    id: "engineering",
    name: "Engineering",
    level: 0,
    path: ["Engineering"],
    parent_id: null,
    team_id: "demo-engineering",
    per_user: 50,
    duration: "30d",
    budget_source: "engineering",
    group_total: 1000,
    group_spend: 92.13,
    members: 3,
    sync_error: null,
  },
  {
    id: "marketing",
    name: "Marketing",
    level: 0,
    path: ["Marketing"],
    parent_id: null,
    team_id: "demo-marketing",
    per_user: 50,
    duration: "30d",
    budget_source: "marketing",
    group_total: 500,
    group_spend: 31.09,
    members: 1,
    sync_error: null,
  },
  {
    id: "infrastructure",
    name: "Infrastructure",
    level: 1,
    path: ["Engineering", "Infrastructure"],
    parent_id: "engineering",
    team_id: "demo-engineering",
    per_user: 50,
    duration: "30d",
    budget_source: "engineering",
    group_total: 1000,
    group_spend: 92.13,
    members: 2,
    sync_error: null,
  },
  {
    id: "applications",
    name: "Applications",
    level: 1,
    path: ["Engineering", "Applications"],
    parent_id: "engineering",
    team_id: "demo-engineering",
    per_user: 50,
    duration: "30d",
    budget_source: "engineering",
    group_total: 1000,
    group_spend: 92.13,
    members: 1,
    sync_error: null,
  },
  {
    id: "digital",
    name: "Digital",
    level: 1,
    path: ["Marketing", "Digital"],
    parent_id: "marketing",
    team_id: "demo-marketing",
    per_user: 50,
    duration: "30d",
    budget_source: "marketing",
    group_total: 500,
    group_spend: 31.09,
    members: 1,
    sync_error: null,
  },
  {
    id: "platform",
    name: "Platform",
    level: 2,
    path: ["Engineering", "Infrastructure", "Platform"],
    parent_id: "infrastructure",
    team_id: "demo-engineering",
    per_user: 100,
    duration: "30d",
    budget_source: "platform",
    group_total: 1000,
    group_spend: 92.13,
    members: 1,
    sync_error: null,
  },
  {
    id: "cloud",
    name: "Cloud",
    level: 2,
    path: ["Engineering", "Infrastructure", "Cloud"],
    parent_id: "infrastructure",
    team_id: "demo-engineering",
    per_user: 50,
    duration: "30d",
    budget_source: "engineering",
    group_total: 1000,
    group_spend: 92.13,
    members: 1,
    sync_error: null,
  },
  {
    id: "backend",
    name: "Backend",
    level: 2,
    path: ["Engineering", "Applications", "Backend"],
    parent_id: "applications",
    team_id: "demo-engineering",
    per_user: 50,
    duration: "30d",
    budget_source: "engineering",
    group_total: 1000,
    group_spend: 92.13,
    members: 1,
    sync_error: null,
  },
  {
    id: "social",
    name: "Social Media",
    level: 2,
    path: ["Marketing", "Digital", "Social Media"],
    parent_id: "digital",
    team_id: "demo-marketing",
    per_user: 50,
    duration: "30d",
    budget_source: "marketing",
    group_total: 500,
    group_spend: 31.09,
    members: 1,
    sync_error: null,
  },
];

const members = [
  {
    user_id: "demo-admin",
    email: "alex@example.com",
    node: "platform",
    budget_spend: 18.42,
  },
  // Platform's teammates, so its owner has a budget to split.
  {
    user_id: "noa",
    email: "noa@example.com",
    node: "platform",
    budget_spend: 12.4,
  },
  {
    user_id: "lee",
    email: "lee@example.com",
    node: "platform",
    budget_spend: 7.85,
  },
  {
    user_id: "priya",
    email: "priya@example.com",
    node: "cloud",
    budget_spend: 29.93,
  },
  {
    user_id: "maya",
    email: "maya@example.com",
    node: "backend",
    budget_spend: 43.78,
    // Synthetic example of keys made in LiteLLM before LiteGate.
    blocked_extra_keys: ["maya-notebook"],
  },
  {
    user_id: "sam",
    email: "sam@example.com",
    node: "social",
    budget_spend: 31.09,
    // Synthetic example of a key move that needs an administrator.
    sync_error:
      'Your key could not move to Marketing / Digital / Social Media: its current LiteLLM team "Campaigns" (demo-campaigns) is not managed by LiteGate and sets models, rpm_limit, which would stop applying after the move. An administrator should remove these settings from team "Campaigns" (demo-campaigns) in LiteLLM; the move then finishes on the next synchronization',
  },
];

/** Read-only demo hierarchy and membership, for the budget emulation. */
export const demoGroups: readonly (typeof groups)[number][] = groups;
export const demoMembers: readonly (typeof members)[number][] = members;

export function organizationOverview(): OrganizationOverview {
  return {
    enabled: true,
    levels: ["Department", "Branch", "Team"],
    groups: groups.map((group) => ({
      ...group,
      team_id: `demo-${group.id}`,
      group_total: group.parent_id ? null : group.group_total,
      // Everyone in the group and its sub-groups.
      members: selectedMembers(group.id).length,
      group_spend: selectedMembers(group.id).reduce(
        (total, member) => total + member.budget_spend,
        0,
      ),
    })),
    total_users: members.length,
    issues: [],
    // Synthetic example of an old team LiteGate cannot delete by itself.
    team_issues: [
      {
        team_id: "litegate-engineering-legacy-tools",
        name: "Legacy Tools",
        error:
          'This LiteLLM team is no longer in organizationHierarchy, but it still has people ("build-bot"). Add them to organizationHierarchy, or remove them from the team in LiteLLM. First move or delete their keys in this team: LiteLLM deletes a removed member\'s keys there. LiteGate deletes the team once it is empty',
      },
    ],
    blocked_extra_keys: members.flatMap(
      ({ user_id, blocked_extra_keys: keys }) =>
        keys ? [{ user_id, keys }] : [],
    ),
  };
}

export function organizationKeyPolicy(userId: string) {
  const member = members.find((item) => item.user_id === userId);
  const group = groups.find((item) => item.id === member?.node);
  return group && member
    ? {
        team_id: `demo-${group.id}`,
        max_budget: group.per_user,
        budget_duration: group.duration,
        spend: member.budget_spend,
      }
    : null;
}

export function organizationTeams(): TeamInfo[] {
  return organizationOverview().groups.map((group) => ({
    team_id: `demo-${group.id}`,
    team_alias: group.path.join(" / "),
    max_budget: null,
    budget_duration: group.duration,
    spend: members
      .filter((member) => member.node === group.id)
      .reduce((total, member) => total + member.budget_spend, 0),
    models: [],
    blocked: false,
    organization_managed: true,
    members_with_roles: selectedMembers(group.id).map((member) => ({
      user_id: member.user_id,
      user_email: member.email,
      role: "user",
    })),
    mapped_groups: [],
    default_key_team: false,
  }));
}

/** Selected groups: one id, several ids (combined) or none for every group. */
type Selection = string | string[] | null;

function selectedGroups(nodeIds: Selection) {
  const ids = [nodeIds ?? []].flat().filter(Boolean);
  return groups.filter((group) => ids.includes(group.id));
}

function selectedMembers(nodeIds: Selection) {
  const ancestors = selectedGroups(nodeIds);
  return members.filter((member) => {
    const group = groups.find((value) => value.id === member.node)!;
    return (
      !ancestors.length ||
      ancestors.some((ancestor) =>
        ancestor.path.every((name, index) => group.path[index] === name),
      )
    );
  });
}

export function organizationUsers(
  nodeId: Selection,
  page: number,
): OrganizationUserPage {
  const selected = selectedMembers(nodeId);
  return {
    users: selected.slice((page - 1) * 25, page * 25).map((member) => {
      const group = groups.find((value) => value.id === member.node)!;
      return {
        ...member,
        path: group.path,
        per_user: group.per_user,
        duration: group.duration,
        sync_error: member.sync_error ?? null,
      };
    }),
    page,
    page_size: 25,
    total: selected.length,
    total_pages: Math.max(1, Math.ceil(selected.length / 25)),
  };
}

const zero = (): UsageMetrics => ({ spend: 0, requests: 0, tokens: 0 });
function add(target: UsageMetrics, value: UsageMetrics) {
  target.spend = Math.round((target.spend + value.spend) * 100) / 100;
  target.requests += value.requests;
  target.tokens += value.tokens;
}

function memberDailyUsage(
  member: (typeof members)[number],
  time: number,
): UsageMetrics {
  const today = Date.parse(new Date().toISOString().slice(0, 10));
  const index = (time - today) / 86400000 + 29;
  if (index < 0 || index >= 30) return zero();
  const cents = Math.round(member.budget_spend * 100);
  const dailyCents = Math.floor(cents / 30) + (index < cents % 30 ? 1 : 0);
  const requests = Math.round(dailyCents / 6.5);
  return { spend: dailyCents / 100, requests, tokens: requests * 1240 };
}

export function organizationUsage(
  nodeId: Selection,
  start: string,
  end: string,
): OrganizationUsage {
  const ancestors = selectedGroups(nodeId);
  // One group breaks down by its children; several by the groups themselves.
  const breakdownLevel =
    ancestors.length === 1
      ? ancestors[0].level + 1
      : ancestors.length
        ? Math.min(...ancestors.map((group) => group.level))
        : 0;
  const selected = selectedMembers(nodeId);
  const totals = zero();
  const byGroup = new Map<
    string | null,
    OrganizationUsage["by_group"][number]
  >();
  const daily: OrganizationUsage["daily"] = [];
  const byUser = selected.map((member) => ({
    id: member.user_id,
    name: member.email || member.user_id,
    ...zero(),
  }));
  const byModel = [
    { name: "gpt-5-mini", ...zero() },
    { name: "claude-sonnet-4", ...zero() },
  ];
  for (
    let time = Date.parse(start);
    time <= Date.parse(end);
    time += 86400000
  ) {
    const metrics = zero();
    selected.forEach((member, memberIndex) => {
      const group = groups.find((value) => value.id === member.node)!;
      const depth = breakdownLevel;
      const child = groups.find(
        (candidate) =>
          candidate.level === depth &&
          candidate.path.every((name, index) => group.path[index] === name),
      );
      const id = child?.id ?? null;
      const value = memberDailyUsage(member, time);
      const primary = {
        spend: Math.round(value.spend * 65) / 100,
        tokens: Math.round(value.tokens * 0.65),
        requests: Math.round(value.requests * 0.65),
      };
      add(byModel[0], primary);
      add(byModel[1], {
        spend: Math.round((value.spend - primary.spend) * 100) / 100,
        tokens: value.tokens - primary.tokens,
        requests: value.requests - primary.requests,
      });
      add(metrics, value);
      add(byUser[memberIndex], value);
      const bucket = byGroup.get(id) ?? {
        id,
        name: child?.name ?? "Direct members",
        ...zero(),
        daily: [],
      };
      add(bucket, value);
      // Each group keeps its own days, like the real report.
      const date = new Date(time).toISOString().slice(0, 10);
      let day = bucket.daily!.find((entry) => entry.date === date);
      if (!day) {
        day = { date, ...zero() };
        bucket.daily!.push(day);
      }
      add(day, value);
      byGroup.set(id, bucket);
    });
    add(totals, metrics);
    daily.push({ date: new Date(time).toISOString().slice(0, 10), ...metrics });
  }
  return {
    start_date: start,
    end_date: end,
    totals,
    daily,
    by_group: [...byGroup.values()],
    by_user: byUser,
    by_model: byModel,
    users: selected.length,
    attribution: "current_membership",
    issues: [],
  };
}

export function organizationChildren(
  parent?: string | null,
): OrganizationChildren {
  const overview = organizationOverview();
  return {
    ...overview,
    groups: overview.groups
      .filter((group) => group.parent_id === (parent ?? null))
      .map((group) => {
        const metadata = { ...group };
        Reflect.deleteProperty(metadata, "group_spend");
        Reflect.deleteProperty(metadata, "sync_error");
        return {
          ...metadata,
          has_children: groups.some((child) => child.parent_id === group.id),
        };
      }),
  };
}

export function organizationGroup(nodeId: string): OrganizationGroupDetail {
  const group = organizationOverview().groups.find(
    (value) => value.id === nodeId,
  );
  if (!group) throw new Error("Organization group not found");
  return {
    ...group,
    has_children: groups.some((child) => child.parent_id === group.id),
    spend_scope: "team",
    group_spend: members
      .filter((member) => member.node === nodeId)
      .reduce((sum, member) => sum + member.budget_spend, 0),
  };
}
