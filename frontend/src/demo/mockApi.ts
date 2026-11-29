import type { AuditEvent, KeyInfo, LocalUser, TeamInfo, User } from "../types";
import { demoAdvancedSettings, demoPolicySchemas } from "./policySchemas";
import {
  applyWindowBudgets,
  demoAdminBudgetWindows,
  demoOverrides,
  demoBudgetWindows,
  demoWindowUsage,
} from "./budgetWindows";
import {
  demoResetSplit,
  demoSaveSplit,
  demoSplitTeams,
  demoSplitView,
} from "./windowSplit";
import {
  organizationOverview,
  organizationChildren,
  organizationGroup,
  organizationUsers,
  organizationUsage,
  organizationKeyPolicy,
  organizationTeams,
} from "./organization";
import {
  budgetView,
  setEnvelope,
  setOverride,
  setPerUser,
  type BudgetActor,
} from "./budgets";

let demoUser: User = {
  user_id: "demo-admin",
  email: "alex@example.com",
  role: "admin",
  auth_source: "oidc",
  team_ids: ["platform-engineering"],
};

let signedIn = true;

/** Synthetic budget reset 12 days from now, so the demo always looks current. */
function demoResetAt() {
  return new Date(Date.now() + 12 * 86_400_000).toISOString();
}
let personalKeys: KeyInfo[] = [
  {
    token: "sk-litegate-demo-key-7f3a",
    key_alias: "alex-primary",
    key_name: "sk-...7f3a",
    spend: 18.42,
    max_budget: 100,
    budget_duration: "30d",
    budget_reset_at: demoResetAt(),
    expires: "2026-12-31T23:59:59Z",
    models: ["gpt-5", "claude-sonnet-4", "gemini-2.5-pro"],
    rpm_limit: 120,
    tpm_limit: 120000,
    team_id: "platform-engineering",
    user_id: "demo-admin",
    user_email: "alex@example.com",
  },
];

let installationKeys: KeyInfo[] = [
  ...personalKeys,
  {
    token: "key-product-01",
    key_alias: "product-research",
    spend: 63.78,
    max_budget: 250,
    models: ["gpt-5", "claude-sonnet-4"],
    rpm_limit: 240,
    team_id: "product",
    user_id: "maya",
    user_email: "maya@example.com",
  },
  {
    token: "key-support-01",
    key_alias: "support-assistant",
    spend: 31.09,
    max_budget: 80,
    models: ["gpt-5-mini"],
    rpm_limit: 90,
    team_id: "customer-support",
    user_id: "sam",
    user_email: "sam@example.com",
  },
  {
    token: "key-data-01",
    key_alias: "analytics-pipeline",
    spend: 146.21,
    max_budget: 500,
    models: ["gemini-2.5-pro"],
    rpm_limit: 300,
    team_id: "data-platform",
    user_id: "priya",
    user_email: "priya@example.com",
  },
];

for (const key of installationKeys)
  Object.assign(key, organizationKeyPolicy(key.user_id ?? ""));
demoUser.team_ids = [organizationKeyPolicy(demoUser.user_id)!.team_id];

// Demo team owners: one owns a team of people, one a team of teams.
const demoOwners: Record<string, string> = {
  "platform-owner": "platform",
  "infrastructure-owner": "infrastructure",
};
let demoOwnerOf: string | null = null;

type ScopedGroup = {
  id: string;
  path: string[];
  level: number;
  parent_id: string | null;
  budget_source?: string | null;
};
const groupById = (id: string | null) =>
  organizationOverview().groups.find((group) => group.id === id);
const ownedGroup = () => (demoOwnerOf ? groupById(demoOwnerOf) : undefined);
function inOwnedScope(group?: Pick<ScopedGroup, "path">) {
  const owned = ownedGroup();
  if (!group) return false;
  return (
    !owned || owned.path.every((name, index) => group.path[index] === name)
  );
}
/** What a delegated owner sees: paths and levels start at their own team. */
function scoped<T extends ScopedGroup>(group: T): T {
  const owned = ownedGroup();
  if (!owned) return group;
  const source = group.budget_source ? groupById(group.budget_source) : null;
  return {
    ...group,
    path: group.path.slice(owned.level),
    level: group.level - owned.level,
    parent_id: group.id === owned.id ? null : group.parent_id,
    budget_source: source && inOwnedScope(source) ? source.id : null,
  };
}

/** The demo user for member splits: owners manage every team in their scope. */
function splitActor() {
  const admin = demoUser.role === "admin";
  const owned: Record<string, string[]> = {};
  if (!admin && demoOwnerOf)
    for (const group of organizationOverview().groups)
      if (inOwnedScope(group)) owned[group.team_id] = scoped(group).path;
  return { userId: demoUser.user_id, admin, owned };
}

let users: LocalUser[] = [
  {
    username: "contractor",
    user_id: "local-contractor",
    email: "contractor@example.com",
    role: "user",
    active: true,
    created_at: "2026-07-14T08:20:00Z",
    updated_at: "2026-08-18T10:05:00Z",
  },
  {
    username: "backup-admin",
    user_id: "local-backup-admin",
    email: "ops@example.com",
    role: "admin",
    active: true,
    created_at: "2026-05-02T13:30:00Z",
    updated_at: "2026-08-20T16:10:00Z",
  },
  {
    username: "former-vendor",
    user_id: "local-former-vendor",
    email: "vendor@example.com",
    role: "user",
    active: false,
    created_at: "2026-03-11T09:00:00Z",
    updated_at: "2026-06-30T17:45:00Z",
  },
];

let teams: TeamInfo[] = [
  ...organizationTeams(),
  {
    team_id: "platform-engineering",
    team_alias: "Platform Engineering",
    spend: 182.6,
    max_budget: 600,
    window_budgets: demoOverrides([]),
    tpm_limit: 300000,
    rpm_limit: 500,
    models: ["gpt-5", "claude-sonnet-4", "gemini-2.5-pro"],
    blocked: false,
    members_count: 4,
    keys_count: 6,
    members_with_roles: [
      { user_id: "demo-admin", user_email: "alex@example.com", role: "admin" },
      { user_id: "priya", user_email: "priya@example.com", role: "user" },
      { user_id: "noa", user_email: "noa@example.com", role: "user" },
      { user_id: "lee", user_email: "lee@example.com", role: "user" },
    ],
    mapped_groups: ["engineering-platform"],
    default_key_team: true,
  },
  {
    team_id: "product",
    team_alias: "Product",
    spend: 96.4,
    max_budget: 300,
    window_budgets: demoOverrides([15, 15, 5]),
    tpm_limit: 180000,
    rpm_limit: 300,
    models: ["gpt-5", "claude-sonnet-4"],
    blocked: false,
    members_count: 7,
    keys_count: 5,
    members_with_roles: [
      { user_id: "maya", user_email: "maya@example.com", role: "admin" },
    ],
    mapped_groups: ["product-team"],
    default_key_team: false,
  },
  {
    team_id: "customer-support",
    team_alias: "Customer Support",
    spend: 44.15,
    max_budget: 120,
    // As if team_budget_overrides in TEAM_BUDGET_WINDOWS overrode these two windows.
    window_config: demoOverrides([10, 10]),
    budget_duration: "monthly",
    tpm_limit: 90000,
    rpm_limit: 150,
    models: ["gpt-5-mini"],
    blocked: false,
    members_count: 12,
    keys_count: 8,
    members_with_roles: [
      { user_id: "sam", user_email: "sam@example.com", role: "admin" },
    ],
    mapped_groups: ["support"],
    default_key_team: false,
  },
];

const auditEvents: AuditEvent[] = [
  {
    id: 3,
    occurred_at: "2026-08-23T14:32:00Z",
    actor_id: "demo-admin",
    actor_email: "alex@example.com",
    action: "key.regenerate",
    target: "personal key",
    outcome: "success",
    details: { spend_carried_forward: true },
  },
  {
    id: 2,
    occurred_at: "2026-08-22T11:08:00Z",
    actor_id: "local-backup-admin",
    actor_email: "ops@example.com",
    action: "keys.bulk_update",
    target: "matching keys",
    outcome: "success",
    details: { updated: 3, failed: 0 },
  },
  {
    id: 1,
    occurred_at: "2026-08-20T09:15:00Z",
    actor_id: "demo-admin",
    actor_email: "alex@example.com",
    action: "user.update",
    target: "former-vendor",
    outcome: "success",
    details: { active: false },
  },
];

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function body(request: Request): Promise<Record<string, unknown>> {
  try {
    return (await request.json()) as Record<string, unknown>;
  } catch {
    return {};
  }
}

function matchesKey(key: KeyInfo, search: string, teamId: string) {
  const haystack = [key.key_alias, key.user_email, key.user_id, key.team_id]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return (
    (!search || haystack.includes(search.toLowerCase())) &&
    (!teamId || key.team_id === teamId)
  );
}

async function bodyIfPatch(request: Request) {
  return request.method === "PATCH" ? body(request) : {};
}

/** Budget planning, scoped like the rest of the organization API. */
function budgetRoute(
  path: string,
  method: string,
  payload: Record<string, unknown>,
): Response | null {
  const actor: BudgetActor = {
    admin: demoUser.role === "admin",
    userId: demoUser.user_id,
    allows: (id) => inOwnedScope(groupById(id)),
    // The demo always has budget windows (demoBudgetWindows).
    windows: true,
  };
  const view = (data: ReturnType<typeof budgetView>) => ({
    ...data,
    // Owners see paths from their own team, like every organization view.
    groups: data.groups.map((group) => {
      const shown = scoped({ ...group, level: groupById(group.id)!.level });
      return { ...group, path: shown.path, parent_id: shown.parent_id };
    }),
  });
  const reply = ({ status, body }: { status: number; body: unknown }) =>
    json(
      status === 200 && body && typeof body === "object" && "groups" in body
        ? view(body as ReturnType<typeof budgetView>)
        : body,
      status,
    );
  const parts = path.split("/").map(decodeURIComponent);
  // /api/v1/organization/budgets[/groups/{id}[/users/{user}]]
  if (parts[4] === "budgets") {
    if (parts.length === 5 && method === "GET")
      return json(view(budgetView(actor)));
    if (method !== "PATCH") return json({ detail: "Method not allowed" }, 405);
    if (parts.length === 7) return reply(setEnvelope(actor, parts[6], payload));
    if (parts.length === 9)
      return reply(setOverride(actor, parts[6], parts[8], payload));
    return json({ detail: "Not found" }, 404);
  }
  // /api/v1/organization/groups/{id}/per-user
  if (parts[4] === "groups" && parts[6] === "per-user" && method === "PATCH")
    return reply(setPerUser(actor, parts[5], payload));
  return null;
}

async function mockResponse(request: Request): Promise<Response> {
  await new Promise((resolve) => window.setTimeout(resolve, 120));
  const url = new URL(request.url);
  const path = url.pathname;
  const method = request.method.toUpperCase();
  if (path === "/api/analytics") {
    if (!signedIn) return json({ detail: "Not signed in" }, 401);
    const day = new Date().toISOString().slice(0, 10);
    const metrics = {
      requests: 42,
      tokens: 18000,
      input_tokens: 12000,
      output_tokens: 6000,
      cost: 0.0642,
    };
    return json({
      totals: metrics,
      daily: [{ date: day, ...metrics }],
      models: [{ model: "demo-model", ...metrics }],
      budgets: [],
      last_refreshed_at: new Date().toISOString(),
      stale: false,
      available: true,
      coverage_start: day,
      coverage_end: day,
    });
  }
  if (path === "/api/v1/organization/access") {
    if (!signedIn) return json({ detail: "Not signed in" }, 401);
    return json({
      organization: demoUser.role === "admin" || !!demoOwnerOf,
      global_admin: demoUser.role === "admin",
      roots: demoOwnerOf ? [demoOwnerOf] : [],
    });
  }
  if (path === "/api/v1/policy-schemas") {
    if (!signedIn) return json({ detail: "Not signed in" }, 401);
    if (demoUser.role !== "admin")
      return json({ detail: "Administrator access required" }, 403);
    return method === "GET"
      ? json(demoPolicySchemas)
      : json({ detail: "Method not allowed" }, 405);
  }
  if (path.startsWith("/api/v1/organization")) {
    if (!signedIn) return json({ detail: "Not signed in" }, 401);
    if (demoUser.role !== "admin" && !demoOwnerOf)
      return json({ detail: "Administrator access required" }, 403);
    const budgets = budgetRoute(path, method, await bodyIfPatch(request));
    if (budgets) return budgets;
    if (method !== "GET") return json({ detail: "Method not allowed" }, 405);
    const owned = ownedGroup();
    const notFound = () =>
      json({ detail: "Organization group not found" }, 404);
    if (path === "/api/v1/organization") {
      const overview = organizationOverview();
      return json(
        owned
          ? {
              ...overview,
              levels: overview.levels.slice(owned.level),
              groups: overview.groups.filter(inOwnedScope).map(scoped),
              total_users: organizationUsers([owned.id], 1).total,
            }
          : overview,
      );
    }
    if (path === "/api/v1/organization/children") {
      const parent = url.searchParams.get("parent");
      if (!owned) return json(organizationChildren(parent));
      if (parent && !inOwnedScope(groupById(parent))) return notFound();
      // An owner's top level is the team they own.
      const children = organizationChildren(parent ?? owned.parent_id);
      return json({
        ...children,
        levels: children.levels.slice(owned.level),
        groups: children.groups
          .filter((group) => (parent ? true : group.id === owned.id))
          .map(scoped),
        total_users: organizationUsers([owned.id], 1).total,
      });
    }
    if (path.startsWith("/api/v1/organization/groups/")) {
      const group = organizationGroup(
        decodeURIComponent(path.split("/").pop() ?? ""),
      );
      return group && inOwnedScope(group) ? json(scoped(group)) : notFound();
    }
    // Owners report on their own team unless they pick groups inside it.
    const nodes = url.searchParams.getAll("node");
    if (owned && nodes.some((id) => !inOwnedScope(groupById(id))))
      return notFound();
    const selection = owned && !nodes.length ? [owned.id] : nodes;
    if (path.endsWith("/users")) {
      const page = organizationUsers(
        selection,
        Number(url.searchParams.get("page") ?? 1),
      );
      // Owners see paths from their own team, like every organization view.
      return json({
        ...page,
        users: page.users.map((user) => ({
          ...user,
          path: owned ? user.path.slice(owned.level) : user.path,
        })),
      });
    }
    if (path.endsWith("/usage")) {
      const start = url.searchParams.get("start_date") ?? "";
      const end = url.searchParams.get("end_date") ?? "";
      if (
        !Number.isFinite(Date.parse(start)) ||
        !Number.isFinite(Date.parse(end)) ||
        Date.parse(end) < Date.parse(start) ||
        (Date.parse(end) - Date.parse(start)) / 86400000 > 90
      )
        return json(
          { detail: "Select a valid date range of at most 90 days" },
          422,
        );
      return json(organizationUsage(selection, start, end));
    }
    return json({ detail: "Not found" }, 404);
  }

  if (path === "/api/auth/config")
    return json({
      sso_enabled: false,
      local_enabled: true,
      login_text: "",
      logo_url: "",
    });
  if (path === "/api/demo/role" && method === "POST") {
    const payload = await body(request);
    const owned = demoOwners[payload.role as string];
    if (payload.role !== "admin" && payload.role !== "user" && !owned)
      return json({ detail: "Unknown demo role" }, 400);
    // Team owners are ordinary users with delegated organization access.
    demoUser = {
      ...demoUser,
      role: payload.role === "admin" ? "admin" : "user",
    };
    demoOwnerOf = owned ?? null;
    return json(demoUser);
  }
  if (path === "/api/auth/local" && method === "POST") {
    signedIn = true;
    return json({ authenticated: true });
  }
  if (path === "/api/auth/me")
    return signedIn ? json(demoUser) : json({ detail: "Not signed in" }, 401);
  if (path === "/api/auth/logout" && method === "POST") {
    signedIn = false;
    return json({ signed_out: true });
  }
  if (path === "/api/portal-config")
    return json({
      support_ticket_url: "https://github.com/brtydse100/litegate/issues",
      my_key_text: "",
      logo_url: "",
      litellm_ui_url: "",
      api_docs_url: "https://github.com/brtydse100/litegate/blob/main/API.md",
      setup_guide_url:
        "https://github.com/brtydse100/litegate/blob/main/docs/features.md",
      local_users_enabled: true,
      analytics_enabled: true,
      organization_delegation_enabled: true,
      hierarchical_budgets_enabled: true,
      // Synthetic budgets only; demo mode never connects to a LiteLLM proxy.
      litellm_enterprise_enabled: true,
      team_budget_windows: demoBudgetWindows,
    });
  if (path === "/api/keys/operation-limit")
    return json({ limit: 10, remaining: 10, retry_after: 0 });
  if (path === "/api/keys" && method === "GET")
    return json({ keys: personalKeys });
  if (path === "/api/keys" && method === "POST") {
    const key = "sk-litegate-demo-created-9b2c";
    const created: KeyInfo = {
      token: key,
      key_alias: "alex-primary",
      key_name: "sk-...9b2c",
      max_budget: 100,
      budget_duration: "30d",
      budget_reset_at: demoResetAt(),
      models: ["gpt-5", "claude-sonnet-4", "gemini-2.5-pro"],
      rpm_limit: 120,
      team_id: "platform-engineering",
      user_email: demoUser.email,
      user_id: demoUser.user_id,
      ...organizationKeyPolicy(demoUser.user_id),
      spend: 0,
    };
    personalKeys = [created];
    installationKeys = [
      created,
      ...installationKeys.filter((item) => item.user_id !== demoUser.user_id),
    ];
    return json({ key, user_id: demoUser.user_id, expires: null });
  }
  if (path === "/api/keys/regenerate" && method === "POST") {
    const key = "sk-litegate-demo-rotated-4d8e";
    const previousTokens = new Set(
      personalKeys.map((item) => item.token ?? item.key ?? ""),
    );
    personalKeys = personalKeys.map((item) => ({ ...item, token: key }));
    installationKeys = installationKeys.map((item) =>
      previousTokens.has(item.token ?? item.key ?? "")
        ? { ...item, token: key }
        : item,
    );
    return json({
      key,
      user_id: demoUser.user_id,
      expires: personalKeys[0]?.expires ?? null,
    });
  }
  if (path === "/api/v1/models" && method === "GET") {
    if (demoUser.role !== "admin")
      return json({ detail: "Administrator access required" }, 403);
    return json({ models: ["gpt-5", "claude-sonnet-4", "gemini-2.5-pro"] });
  }
  if (path === "/api/v1/keys" && method === "GET") {
    const page = Number(url.searchParams.get("page") ?? 1);
    const size = Number(url.searchParams.get("size") ?? 25);
    const filtered = installationKeys.filter((key) =>
      matchesKey(
        key,
        url.searchParams.get("search") ?? "",
        url.searchParams.get("team_id") ?? "",
      ),
    );
    return json({
      keys: filtered.slice((page - 1) * size, page * size),
      page,
      size,
      total: filtered.length,
      total_pages: Math.max(1, Math.ceil(filtered.length / size)),
    });
  }
  if (path === "/api/v1/keys/identifiers") {
    const filtered = installationKeys.filter((key) =>
      matchesKey(
        key,
        url.searchParams.get("search") ?? "",
        url.searchParams.get("team_id") ?? "",
      ),
    );
    return json({
      keys: filtered.map((key) => key.token ?? key.key ?? "").filter(Boolean),
      total: filtered.length,
    });
  }
  if (path === "/api/v1/keys/bulk" && method === "PATCH") {
    const payload = await body(request);
    const targetKeys = (payload.keys as string[]) ?? [];
    const settings = demoAdvancedSettings(
      (payload.settings as Record<string, unknown>) ?? {},
    );
    installationKeys = installationKeys.map((key) =>
      targetKeys.includes(key.token ?? key.key ?? "")
        ? { ...key, ...settings }
        : key,
    );
    return json({
      updated: targetKeys.length,
      failed: 0,
      results: targetKeys.map((key) => ({ key, updated: true })),
    });
  }
  if (path === "/api/v1/keys/reset-spend" && method === "POST") {
    if (demoUser.role !== "admin")
      return json({ detail: "Administrator access required" }, 403);
    const payload = await body(request);
    const targetKeys = Array.isArray(payload.keys)
      ? payload.keys.map((key) => String(key))
      : [];
    const knownKeys = new Set(
      installationKeys
        .map((key) => key.token ?? key.api_key ?? key.key ?? "")
        .filter(Boolean),
    );
    const results = targetKeys.map((key) =>
      knownKeys.has(key)
        ? { key, reset: true }
        : { key, reset: false, error: "Key not found" },
    );
    const successfulKeys = new Set(
      results.filter((result) => result.reset).map((result) => result.key),
    );
    installationKeys = installationKeys.map((key) =>
      successfulKeys.has(key.token ?? key.api_key ?? key.key ?? "")
        ? { ...key, spend: 0 }
        : key,
    );
    personalKeys = personalKeys.map((key) =>
      successfulKeys.has(key.token ?? key.api_key ?? key.key ?? "")
        ? { ...key, spend: 0 }
        : key,
    );
    const reset = successfulKeys.size;
    const failed = results.length - reset;
    auditEvents.unshift({
      id: Math.max(0, ...auditEvents.map((event) => event.id)) + 1,
      occurred_at: new Date().toISOString(),
      actor_id: demoUser.user_id,
      actor_email: demoUser.email,
      action: "keys.spend_reset",
      target: "installation-keys",
      outcome: failed ? "failure" : "success",
      details: { key_count: targetKeys.length, reset, failed },
    });
    return json({ reset, failed, results });
  }
  if (path === "/api/v1/people" && method === "GET") {
    const search = (url.searchParams.get("search") ?? "").trim().toLowerCase();
    const page = Math.max(1, Number(url.searchParams.get("page")) || 1);
    const size = Math.min(
      100,
      Math.max(1, Number(url.searchParams.get("size")) || 25),
    );
    const people = [
      {
        user_id: demoUser.user_id,
        email: demoUser.email,
        upstream_role: "proxy_admin",
      },
      {
        user_id: "demo-sso-no-key",
        email: "no-key@example.com",
        upstream_role: "internal_user",
      },
      ...users.map((user) => ({
        user_id: user.user_id,
        email: user.email,
        upstream_role: "internal_user",
      })),
    ].filter((person) => person.email.toLowerCase().includes(search));
    return json({
      users: people.slice((page - 1) * size, page * size),
      page,
      size,
      total: people.length,
      total_pages: Math.ceil(people.length / size),
    });
  }
  if (path === "/api/v1/users" && method === "GET") return json(users);
  if (path === "/api/v1/users" && method === "POST") {
    const payload = await body(request);
    const now = new Date().toISOString();
    const created: LocalUser = {
      username: String(payload.username),
      user_id: `local-${String(payload.username)}`,
      email: String(payload.email),
      role: payload.role === "admin" ? "admin" : "user",
      active: true,
      created_at: now,
      updated_at: now,
    };
    users = [...users, created];
    return json(created, 201);
  }
  if (path.startsWith("/api/v1/users/") && method === "PATCH") {
    const username = decodeURIComponent(path.split("/").pop() ?? "");
    const payload = await body(request);
    let updated = users.find((user) => user.username === username);
    users = users.map((user) => {
      if (user.username !== username) return user;
      updated = {
        ...user,
        ...payload,
        updated_at: new Date().toISOString(),
      } as LocalUser;
      return updated;
    });
    return updated ? json(updated) : json({ detail: "User not found" }, 404);
  }
  if (path === "/api/v1/teams" && method === "GET") {
    const page = Number(url.searchParams.get("page") ?? 1);
    const pageSize = Number(url.searchParams.get("size") ?? 25);
    const search = (url.searchParams.get("search") ?? "").toLowerCase();
    const filtered = teams.filter((team) =>
      `${team.team_id} ${team.team_alias ?? ""}`.toLowerCase().includes(search),
    );
    return json({
      teams: filtered.slice((page - 1) * pageSize, page * pageSize),
      total: filtered.length,
      page,
      page_size: pageSize,
      total_pages: Math.max(1, Math.ceil(filtered.length / pageSize)),
    });
  }
  if (path === "/api/v1/teams" && method === "POST") {
    const payload = await body(request);
    const created: TeamInfo = {
      ...demoAdvancedSettings({ advanced_settings: payload.advanced_settings }),
      team_id: String(payload.team_id || payload.team_alias)
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-"),
      team_alias: String(payload.team_alias),
      models: Array.isArray(payload.models)
        ? payload.models.map((model) => String(model))
        : [],
      blocked: Boolean(payload.blocked),
      members_with_roles: [],
      mapped_groups: [],
      default_key_team: false,
      members_count: 0,
      keys_count: 0,
    };
    created.window_budgets = applyWindowBudgets(
      created,
      payload.window_budgets,
    );
    teams = [...teams, created];
    return json(created, 201);
  }
  if (
    path.startsWith("/api/v1/teams/") &&
    path.endsWith("/members/move") &&
    method === "POST"
  ) {
    const sourceTeamId = decodeURIComponent(path.split("/")[4]);
    const payload = await body(request);
    return json({
      moved: true,
      user_id: payload.user_id,
      source_team_id: sourceTeamId,
      destination_team_id: payload.destination_team_id,
      keys_moved: 1,
      destination_membership_existed: false,
    });
  }
  if (path === "/api/v1/window-split/teams")
    return json(demoSplitTeams(teams, splitActor()));
  if (path.startsWith("/api/v1/teams/") && path.includes("/window-split")) {
    const team = teams.find(
      (item) => item.team_id === decodeURIComponent(path.split("/")[4]),
    );
    const result = path.endsWith("/reset")
      ? demoResetSplit(team, splitActor())
      : method === "PUT"
        ? demoSaveSplit(team, splitActor(), await body(request))
        : demoSplitView(team, splitActor());
    return json(result.body, result.status);
  }
  if (path === "/api/v1/budget-windows") return json(demoAdminBudgetWindows);
  if (path.startsWith("/api/v1/teams/") && path.endsWith("/budget-windows")) {
    const team = teams.find(
      (item) => item.team_id === decodeURIComponent(path.split("/")[4]),
    );
    return team
      ? json(demoWindowUsage(team))
      : json({ detail: "Team not found" }, 404);
  }
  if (path.startsWith("/api/v1/teams/")) {
    const teamId = decodeURIComponent(path.split("/").pop() ?? "");
    if (method === "PATCH") {
      const { window_budgets: windowBudgets, ...payload } =
        demoAdvancedSettings(await body(request));
      let updated = teams.find((team) => team.team_id === teamId);
      teams = teams.map((team) => {
        if (team.team_id !== teamId) return team;
        updated = {
          ...team,
          ...payload,
          window_budgets: applyWindowBudgets(team, windowBudgets),
        } as TeamInfo;
        return updated;
      });
      return updated ? json(updated) : json({ detail: "Team not found" }, 404);
    }
    if (method === "DELETE") {
      teams = teams.filter((team) => team.team_id !== teamId);
      return json({ deleted: true, team_id: teamId });
    }
  }
  if (path === "/api/v1/status")
    return json({
      ready: true,
      dependencies: {
        litellm: { ok: true, detail: "Connected to LiteLLM demo service" },
        database: { ok: true, detail: "Local account database is available" },
      },
      storage_mode: "SQLite (demo)",
      security_warnings: [],
    });
  if (path === "/api/v1/audit-events") return json({ events: auditEvents });

  return json({ detail: `No demo response for ${method} ${path}` }, 404);
}

export function installDemoApi() {
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(
      typeof input === "string"
        ? new URL(input, window.location.origin)
        : input,
      init,
    );
    const url = new URL(request.url);
    return url.origin === window.location.origin &&
      url.pathname.startsWith("/api/")
      ? mockResponse(request)
      : nativeFetch(input, init);
  };
}
