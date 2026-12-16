/** A LiteLLM team an administrator must look at; owners never receive these. */
export interface OrganizationTeamIssue {
  team_id: string;
  name: string;
  error: string;
}

export interface OrganizationGroup {
  id: string;
  name: string;
  level: number;
  path: string[];
  parent_id: string | null;
  /** Null when the ID would name groups outside an owner's scope. */
  team_id: string | null;
  members: number;
  per_user: number | null;
  duration: string | null;
  budget_source: string | null;
  group_total: number | null;
  group_spend: number | null;
  sync_error: string | null;
}

export interface OrganizationOverview {
  enabled: boolean;
  levels: string[];
  groups: OrganizationGroup[];
  total_users: number;
  issues: Array<{ user_id: string; error: string }>;
  team_issues?: OrganizationTeamIssue[];
  /** Key names only, for system administrators; absent from older backends. */
  blocked_extra_keys?: Array<{ user_id: string; keys: string[] }>;
}

export interface OrganizationUserPage {
  users: Array<{
    user_id: string;
    email: string;
    path: string[];
    per_user: number | null;
    duration: string | null;
    budget_spend: number | null;
    blocked_extra_keys?: string[];
    sync_error: string | null;
  }>;
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface UsageMetrics {
  spend: number;
  tokens: number;
  requests: number;
}

export interface OrganizationUsage {
  start_date: string;
  end_date: string;
  totals: UsageMetrics;
  daily: Array<UsageMetrics & { date: string }>;
  by_group: Array<
    UsageMetrics & {
      id: string | null;
      name: string;
      /** Per-day usage of this group; absent from older backends. */
      daily?: Array<UsageMetrics & { date: string }>;
    }
  >;
  by_user: Array<UsageMetrics & { id: string; name: string }>;
  by_model: Array<UsageMetrics & { name: string }>;
  users: number;
  attribution: "current_membership";
  issues: Array<{ user_id: string; error: string }>;
}

export interface OrganizationNode extends Omit<
  OrganizationGroup,
  "group_spend" | "sync_error"
> {
  has_children: boolean;
}

export interface OrganizationChildren extends Omit<
  OrganizationOverview,
  "groups"
> {
  groups: OrganizationNode[];
}

export interface OrganizationGroupDetail extends OrganizationGroup {
  has_children: boolean;
  spend_scope: "team";
}
