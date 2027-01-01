import {
  fireEvent,
  act,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import {
  organizationOverview,
  organizationChildren,
  organizationGroup,
  organizationUsage,
  organizationUsers,
} from "../demo/organization";
import AdminOrganization from "./AdminOrganization";
import { metricValue } from "./OrganizationCharts";

it("uses two decimal places for ordinary and sub-cent spend", () => {
  expect(metricValue(0.0024, "spend")).toBe("$0.00");
  expect(metricValue(0.000001, "spend")).toBe("$0.00");
  expect(metricValue(0, "spend")).toBe("$0.00");
  expect(metricValue(0.01, "spend")).toBe("$0.01");
  expect(metricValue(1.1, "spend")).toBe("$1.10");
});

vi.mock("../api/client", () => ({
  api: {
    organization: vi.fn(),
    organizationChildren: vi.fn(),
    organizationGroup: vi.fn(),
    organizationUsers: vi.fn(),
    organizationUsage: vi.fn(),
  },
}));

function CurrentLocation() {
  const { pathname, search } = useLocation();
  return <output data-testid="location">{pathname + search}</output>;
}

function renderOrganization() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AdminOrganization />
        <CurrentLocation />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

const groupList = () =>
  screen.findByRole("list", { name: "Organization groups" });
const panel = (name: string) => screen.findByRole("complementary", { name });

describe("organization dashboard contracts", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) =>
      organizationChildren(parent),
    );
    vi.mocked(api.organizationGroup).mockImplementation(async (id) =>
      organizationGroup(id),
    );
    vi.mocked(api.organization).mockResolvedValue(organizationOverview());
    vi.mocked(api.organizationUsers).mockImplementation(async (node, page) =>
      organizationUsers(node, page ?? 1),
    );
    vi.mocked(api.organizationUsage).mockImplementation(
      async (node, start, end) => organizationUsage(node, start, end),
    );
  });

  it("refreshes migration issues while open without loading an unselected report", async () => {
    vi.useFakeTimers();
    const issue = {
      user_id: "pending@example.com",
      error: "Migration pending",
    };
    vi.mocked(api.organizationChildren).mockResolvedValue({
      ...organizationChildren(),
      issues: [issue],
    });
    const { unmount, client } = renderOrganization();
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      const attention = screen.getByRole("region", { name: "Needs attention" });
      expect(attention).toHaveTextContent("1 person without a group");
      expect(attention).toHaveTextContent("Migration pending");
      vi.mocked(api.organizationChildren).mockResolvedValue(
        organizationChildren(),
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60000);
      });
      expect(
        screen.getByRole("region", { name: "Needs attention" }),
      ).not.toHaveTextContent("Migration pending");
      expect(api.organizationUsage).not.toHaveBeenCalled();
      expect(api.organizationUsers).not.toHaveBeenCalled();
    } finally {
      unmount();
      client.clear();
      vi.useRealTimers();
    }
  });

  it("lists people with blocked extra keys and opens them on the Keys page", async () => {
    renderOrganization();
    const attention = await screen.findByRole("region", {
      name: "Needs attention",
    });
    const open = await within(attention).findByRole("button", {
      name: "Open keys: 1 person with blocked extra keys",
    });
    expect(attention).toHaveTextContent("maya: maya-notebook");
    fireEvent.click(open);
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/keys?blocked=true",
    );
  });

  it("offers manual status refresh and uses deployment-neutral wording", async () => {
    renderOrganization();
    await groupList();
    expect(screen.queryByText(/managed through Helm/)).not.toBeInTheDocument();
    const refresh = screen.getByRole("button", {
      name: "Refresh organization",
    });
    await waitFor(() => expect(refresh).toBeEnabled());
    const calls = vi.mocked(api.organizationChildren).mock.calls.length;
    fireEvent.click(refresh);
    // The refetch is asynchronous; allow for slow CI runners.
    await waitFor(
      () =>
        expect(
          vi.mocked(api.organizationChildren).mock.calls.length,
        ).toBeGreaterThan(calls),
      { timeout: 5000 },
    );
    // Longer than the wait above, so slow CI runners fail on it, not the test.
  }, 10000);

  it("shows discovery conflicts even when no user could be adopted", async () => {
    vi.mocked(api.organizationChildren).mockResolvedValue({
      ...organizationChildren(),
      total_users: 0,
      issues: [
        {
          user_id: "unresolved@example.com",
          error: "Multiple LiteLLM users match; configure an exact user ID",
        },
      ],
    });
    renderOrganization();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Details: 1 person without a group",
      }),
    );
    const issue = await screen.findByRole("alert");
    expect(issue).toHaveTextContent("unresolved@example.com");
    expect(issue).toHaveTextContent("configure an exact user ID");
  });

  it("explains LiteLLM teams that need an administrator", async () => {
    vi.mocked(api.organizationChildren).mockResolvedValue({
      ...organizationChildren(),
      team_issues: [
        {
          team_id: "litegate-org-0123",
          name: "Engineering / Platform",
          error: "Remove them from the team in LiteLLM",
        },
      ],
    });
    renderOrganization();
    const toggle = await screen.findByRole("button", {
      name: "Details: 1 team to review in LiteLLM",
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Engineering / Platform (litegate-org-0123): Remove them from the team in LiteLLM",
    );
  });

  it("shows descendant spend and the budget split from one overview request", async () => {
    renderOrganization();
    const rows = await groupList();
    expect(
      await within(rows).findByRole("button", {
        name: "Infrastructure, 4 users",
      }),
    ).toBeVisible();
    expect(
      await screen.findByRole("region", { name: "Spend split" }),
    ).toHaveTextContent("Infrastructure");
    expect(screen.getByText("Spend this period")).toBeVisible();
    expect(api.organization).toHaveBeenCalledTimes(1);
  });

  it("does not call the organization healthy when only the root group fails", async () => {
    const overview = organizationOverview();
    vi.mocked(api.organization).mockResolvedValue({
      ...overview,
      groups: overview.groups.map((group) =>
        group.id === "engineering"
          ? { ...group, sync_error: "Could not read group status" }
          : group,
      ),
    });
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) => {
      const result = organizationChildren(parent);
      return {
        ...result,
        groups: result.groups.map((group) =>
          group.id === "engineering"
            ? { ...group, sync_error: "Could not read group status" }
            : group,
        ),
      };
    });
    renderOrganization();
    expect(
      await screen.findByText(/Some items need attention\./),
    ).toBeVisible();
    expect(screen.queryByText(/Everything is healthy/)).toBeNull();
  });

  it("returns focus to the opening row when the group panel closes", async () => {
    renderOrganization();
    const rows = await groupList();
    const row = await within(rows).findByRole("button", {
      name: "Infrastructure, 4 users",
    });
    row.focus();
    fireEvent.click(row);
    const edit = await panel("Edit Infrastructure");
    fireEvent.click(within(edit).getByRole("button", { name: /close/i }));
    await waitFor(() => expect(row).toHaveFocus());
  });

  it("returns focus to the latest row used when groups are switched", async () => {
    renderOrganization();
    const rows = await groupList();
    const first = await within(rows).findByRole("button", {
      name: "Infrastructure, 4 users",
    });
    first.focus();
    fireEvent.click(first);
    await panel("Edit Infrastructure");
    const second = await within(rows).findByRole("button", {
      name: /^Applications, /,
    });
    second.focus();
    fireEvent.click(second);
    const edit = await screen.findByRole("complementary", { name: /^Edit / });
    fireEvent.click(within(edit).getByRole("button", { name: /close/i }));
    await waitFor(() => expect(second).toHaveFocus());
  });

  it("keeps sync problems visible ahead of budget warnings", async () => {
    const overview = organizationOverview();
    // Every group is over its budget, and one group's policy is not synced.
    const groups = overview.groups.map((group) => ({
      ...group,
      group_total: 10,
      group_spend: 20,
      sync_error: group.id === "engineering" ? "Not synced" : null,
    }));
    vi.mocked(api.organization).mockResolvedValue({ ...overview, groups });
    renderOrganization();
    const attention = await screen.findByRole("region", {
      name: "Needs attention",
    });
    await waitFor(() =>
      expect(attention).toHaveTextContent("Engineering policy not synced"),
    );
    const more = within(attention).getByRole("button", {
      name: /Show \d+ more/,
    });
    fireEvent.click(more);
    expect(
      within(attention).getByRole("button", { name: "Show fewer" }),
    ).toBeVisible();
  });

  it("collapses Needs attention again after the list shrinks", async () => {
    const overview = organizationOverview();
    const overBudget = {
      ...overview,
      groups: overview.groups.map((group) => ({
        ...group,
        group_total: 10,
        group_spend: 20,
      })),
    };
    vi.mocked(api.organization).mockResolvedValue(overBudget);
    const { client } = renderOrganization();
    const attention = await screen.findByRole("region", {
      name: "Needs attention",
    });
    fireEvent.click(
      await within(attention).findByRole("button", { name: /Show \d+ more/ }),
    );
    expect(
      within(attention).getByRole("button", { name: "Show fewer" }),
    ).toBeVisible();
    vi.mocked(api.organization).mockResolvedValue(overview);
    await act(() =>
      client.invalidateQueries({ queryKey: ["organization-overview"] }),
    );
    await waitFor(() =>
      expect(
        within(attention).queryByRole("button", { name: "Show fewer" }),
      ).toBeNull(),
    );
    vi.mocked(api.organization).mockResolvedValue(overBudget);
    await act(() =>
      client.invalidateQueries({ queryKey: ["organization-overview"] }),
    );
    expect(
      await within(attention).findByRole("button", { name: /Show \d+ more/ }),
    ).toBeVisible();
  });

  it("narrows to one department when one is clicked after All", async () => {
    renderOrganization();
    fireEvent.click(await screen.findByRole("button", { name: "All" }));
    expect(
      await screen.findByRole("button", { name: "Engineering", pressed: true }),
    ).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", { name: "Marketing", pressed: true }),
    );
    expect(
      screen.getByRole("button", { name: "Marketing", pressed: true }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Engineering", pressed: false }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "All", pressed: false }),
    ).toBeVisible();
  });

  it("refreshes All groups reports without requesting a group with an empty ID", async () => {
    renderOrganization();
    fireEvent.click(await screen.findByRole("button", { name: "All" }));
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Usage report, all groups, 6 users",
      }),
    );
    await screen.findByRole("region", { name: "Spend history" });
    const refresh = screen.getByRole("button", {
      name: "Refresh organization",
    });
    await waitFor(() => expect(refresh).toBeEnabled());
    fireEvent.click(refresh);
    await waitFor(() => expect(api.organizationChildren).toHaveBeenCalled());
    expect(api.organizationGroup).not.toHaveBeenCalled();
    expect(api.organizationUsers).toHaveBeenLastCalledWith([], 1);
  });

  it("filters users, charts, and the edit panel together when selecting a squad", async () => {
    renderOrganization();
    const rows = await groupList();
    expect(
      within(rows).queryByRole("button", { name: "Platform, 3 users" }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      await within(rows).findByRole("button", {
        name: "Expand Engineering → Infrastructure",
      }),
    );
    fireEvent.click(
      await within(rows).findByRole("button", { name: "Platform, 3 users" }),
    );
    const edit = await panel("Edit Platform");
    expect(
      within(edit).getByRole("heading", { name: "Platform" }),
    ).toHaveFocus();
    expect(within(edit).getByText("$100")).toBeVisible();
    expect(within(edit).getByText(/^From configuration/)).toBeVisible();
    await waitFor(() =>
      expect(api.organizationUsage).toHaveBeenLastCalledWith(
        ["platform"],
        expect.any(String),
        expect.any(String),
      ),
    );
    await waitFor(() =>
      expect(api.organizationUsers).toHaveBeenLastCalledWith(["platform"], 1),
    );
    expect(
      await within(
        screen.getByRole("region", { name: "People in Platform" }),
      ).findByText("alex@example.com"),
    ).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByText("sam@example.com")).not.toBeInTheDocument(),
    );
    fireEvent.click(
      within(rows).getByRole("button", {
        name: "Collapse Engineering → Infrastructure",
      }),
    );
    expect(
      within(rows).queryByRole("button", { name: "Platform, 3 users" }),
    ).not.toBeInTheDocument();
    expect(within(edit).getByText("$100")).toBeVisible();
    expect(api.organizationUsers).toHaveBeenLastCalledWith(["platform"], 1);
  });

  it("shows no per-person limit a group does not configure, and the usage report cards", async () => {
    renderOrganization();
    const rows = await groupList();
    fireEvent.click(
      await screen.findByRole("button", { name: "Engineering, 5 users" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Infrastructure" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Cloud" }),
    );
    expect(
      await screen.findByText("Not set in configuration for this group"),
    ).toBeVisible();
    expect(
      await within(rows).findByRole("button", { name: "Cloud, 1 user" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(rows).getByRole("button", {
        name: "Collapse Engineering → Infrastructure",
      }),
    ).toHaveAttribute("aria-expanded", "true");
    // Small cards: weekly spend and requests, top token users and models.
    for (const name of [
      "Spend history",
      "Tokens by member",
      "Spend by model",
      "Requests history",
    ])
      expect(await screen.findByRole("region", { name })).toBeVisible();
    expect(
      screen.queryByRole("combobox", { name: "Chart metric" }),
    ).not.toBeInTheDocument();
  });

  it("changes the queried date range and surfaces upstream failures", async () => {
    renderOrganization();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Usage report, Engineering, 5 users",
      }),
    );
    await screen.findByRole("region", { name: "Spend history" });
    const start = await screen.findByLabelText("Usage start date");
    vi.mocked(api.organizationUsage).mockRejectedValue(
      new Error("Aggregate unavailable"),
    );
    fireEvent.change(start, { target: { value: "2026-01-01" } });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Aggregate unavailable",
    );
    expect(
      screen.queryByRole("region", { name: "Spend history" }),
    ).not.toBeInTheDocument();
  });

  it("drills into a group named Direct members using its ID", async () => {
    const rename = <T extends { id: string; name: string; path: string[] }>(
      group: T,
    ): T =>
      group.id === "platform"
        ? {
            ...group,
            name: "Direct members",
            path: ["Engineering", "Infrastructure", "Direct members"],
          }
        : group;
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) => ({
      ...organizationChildren(parent),
      groups: organizationChildren(parent).groups.map(rename),
    }));
    vi.mocked(api.organization).mockResolvedValue({
      ...organizationOverview(),
      groups: organizationOverview().groups.map(rename),
    });
    vi.mocked(api.organizationUsage).mockImplementation(
      async (node, start, end) => {
        const usage = organizationUsage(node, start, end);
        return String(node) === "infrastructure"
          ? {
              ...usage,
              by_group: [
                {
                  id: null,
                  name: "Direct members",
                  spend: 10,
                  tokens: 100,
                  requests: 2,
                },
                {
                  id: "platform",
                  name: "Direct members",
                  spend: 5,
                  tokens: 50,
                  requests: 1,
                },
              ],
            }
          : usage;
      },
    );
    renderOrganization();
    fireEvent.click(
      await screen.findByRole("button", { name: "Engineering, 5 users" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Infrastructure" }),
    );
    const chart = (
      await screen.findByRole("heading", { name: "Usage by Team" })
    ).closest("section")!;
    expect(within(chart).getByText("$10.00")).toBeVisible();
    expect(within(chart).getByText("$5.00")).toBeVisible();
    expect(within(chart).getAllByText("Direct members")).toHaveLength(2);
    fireEvent.click(
      within(chart).getByRole("button", { name: "Select Direct members" }),
    );
    await waitFor(() =>
      expect(api.organizationUsers).toHaveBeenLastCalledWith(["platform"], 1),
    );
    expect(
      await within(await groupList()).findByRole("button", {
        name: "Direct members, 3 users",
      }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("shows each leaf member's selected-period metrics without a Direct members bucket", async () => {
    renderOrganization();
    fireEvent.click(
      await screen.findByRole("button", { name: "Engineering, 5 users" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Infrastructure" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Cloud" }),
    );
    const chart = (
      await screen.findByRole("heading", { name: "Usage by member" })
    ).closest("section")!;
    expect(await within(chart).findByText("priya@example.com")).toBeVisible();
    expect(within(chart).getByText("$29.93")).toBeVisible();
    expect(within(chart).queryByText("Direct members")).not.toBeInTheDocument();
    const calls = vi.mocked(api.organizationUsage).mock.calls;
    const [node, start, end] = calls[calls.length - 1];
    const report = organizationUsage(node, start, end);
    expect(
      within(
        screen.getByRole("region", { name: "Requests history" }),
      ).getByText(metricValue(report.totals.requests, "requests")),
    ).toBeVisible();
    expect(
      screen.getByRole("columnheader", { name: "Per-key allowance" }),
    ).toBeVisible();
  });

  it("keeps group totals visible when an older report has no member breakdown", async () => {
    vi.mocked(api.organizationUsage).mockImplementation(
      async (node, start, end) => {
        const report = organizationUsage(node, start, end);
        Reflect.deleteProperty(report, "by_user");
        return report;
      },
    );
    renderOrganization();
    fireEvent.click(
      await screen.findByRole("button", { name: "Engineering, 5 users" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Infrastructure" }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Select Cloud" }),
    );
    expect(
      await screen.findByText(
        "Per-member usage is unavailable in this report. Showing group totals.",
      ),
    ).toBeVisible();
    const chart = screen
      .getByRole("heading", { name: "Usage in this group" })
      .closest("section")!;
    expect(within(chart).getByText("$29.93")).toBeVisible();
    expect(
      screen.queryByRole("heading", { name: "Usage by member" }),
    ).not.toBeInTheDocument();
  });

  it("does not query usage or users when the hierarchy is disabled", async () => {
    vi.mocked(api.organizationChildren).mockResolvedValue({
      enabled: false,
      groups: [],
      levels: [],
      total_users: 0,
      issues: [],
    });
    renderOrganization();
    expect(
      await screen.findByText(/Configure organizationHierarchy/),
    ).toBeVisible();
    expect(api.organization).not.toHaveBeenCalled();
    expect(api.organizationUsage).not.toHaveBeenCalled();
    expect(api.organizationUsers).not.toHaveBeenCalled();
  });

  it("shows roots before deferred child and detail responses, and caches expansion", async () => {
    const pending = new Map<
      string,
      (value: ReturnType<typeof organizationChildren>) => void
    >();
    let releaseDetail!: (value: ReturnType<typeof organizationGroup>) => void;
    vi.mocked(api.organizationChildren).mockImplementation((parent) =>
      parent
        ? new Promise((resolve) => {
            pending.set(parent, resolve);
          })
        : Promise.resolve(organizationChildren()),
    );
    vi.mocked(api.organizationGroup).mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseDetail = resolve;
        }),
    );
    renderOrganization();
    const engineering = await screen.findByRole("button", {
      name: "Engineering, 5 users",
    });
    expect(
      screen.getByRole("button", { name: "Marketing", pressed: false }),
    ).toBeVisible();
    expect(await screen.findByText("Loading child groups...")).toBeVisible();
    expect(api.organizationGroup).not.toHaveBeenCalled();
    expect(api.organizationUsers).not.toHaveBeenCalled();
    expect(api.organizationUsage).not.toHaveBeenCalled();
    fireEvent.click(engineering);
    expect(await screen.findByText("Loading team details...")).toBeVisible();
    await act(async () => {
      pending.get("engineering")!(organizationChildren("engineering"));
      releaseDetail(organizationGroup("engineering"));
    });
    const rows = await groupList();
    expect(
      await within(rows).findByRole("button", {
        name: "Infrastructure, 4 users",
      }),
    ).toBeVisible();
    expect(
      within(rows).queryByRole("button", { name: "Platform, 3 users" }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      within(rows).getByRole("button", {
        name: "Expand Engineering → Infrastructure",
      }),
    );
    await waitFor(() => expect(pending.has("infrastructure")).toBe(true));
    await act(async () => {
      pending.get("infrastructure")!(organizationChildren("infrastructure"));
    });
    expect(
      await within(rows).findByRole("button", { name: "Platform, 3 users" }),
    ).toBeVisible();
    fireEvent.click(
      within(rows).getByRole("button", {
        name: "Collapse Engineering → Infrastructure",
      }),
    );
    expect(
      within(rows).queryByRole("button", { name: "Platform, 3 users" }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      within(rows).getByRole("button", {
        name: "Expand Engineering → Infrastructure",
      }),
    );
    expect(
      await within(rows).findByRole("button", { name: "Platform, 3 users" }),
    ).toBeVisible();
    expect(
      vi
        .mocked(api.organizationChildren)
        .mock.calls.filter(([parent]) => parent === "infrastructure"),
    ).toHaveLength(1);
    expect(api.organizationGroup).toHaveBeenCalledExactlyOnceWith(
      "engineering",
    );
  });

  it("keeps roots usable after child failure and retries only that branch", async () => {
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) => {
      if (parent === "engineering") throw new Error("Children unavailable");
      return organizationChildren(parent);
    });
    renderOrganization();
    expect(await screen.findByText("Children unavailable")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Marketing", pressed: false }),
    ).toBeEnabled();
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) =>
      organizationChildren(parent),
    );
    fireEvent.click(screen.getByRole("button", { name: "Retry children" }));
    expect(
      await screen.findByRole("button", { name: "Infrastructure, 4 users" }),
    ).toBeVisible();
  });

  it("does not flash a previous branch report while the next branch is loading", async () => {
    renderOrganization();
    fireEvent.click(
      await screen.findByRole("button", { name: "Engineering, 5 users" }),
    );
    expect(
      await screen.findByRole("region", { name: "Spend history" }),
    ).toBeVisible();
    vi.mocked(api.organizationUsage).mockImplementation(
      () => new Promise(() => {}),
    );
    vi.mocked(api.organizationUsers).mockImplementation(
      () => new Promise(() => {}),
    );
    vi.mocked(api.organizationGroup).mockImplementation(
      () => new Promise(() => {}),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Marketing", pressed: false }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Marketing, 1 user" }),
    );
    expect(
      screen.queryByRole("region", { name: "Spend history" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("alex@example.com")).not.toBeInTheDocument();
    expect(screen.getByText("Loading team details...")).toBeVisible();
  });

  it("starts whole-organization reports only on explicit selection and preserves user pagination", async () => {
    vi.mocked(api.organizationUsers).mockImplementation(async (node, page) => ({
      ...organizationUsers(node, page ?? 1),
      total: 26,
      total_pages: 2,
    }));
    renderOrganization();
    expect(
      await screen.findByRole("button", {
        name: "Usage report, Engineering, 5 users",
      }),
    ).toBeVisible();
    expect(api.organizationUsage).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Usage report, all groups, 6 users",
      }),
    );
    expect(await screen.findByText("sam@example.com")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(api.organizationUsers).toHaveBeenLastCalledWith([], 2),
    );
    fireEvent.click(
      await within(await groupList()).findByRole("button", {
        name: "Marketing, 1 user",
      }),
    );
    await waitFor(() =>
      expect(api.organizationUsers).toHaveBeenLastCalledWith(["marketing"], 1),
    );
  });

  it("shows a team owner their team's budget instead of gateway status", async () => {
    renderOrganization();
    const card = (await screen.findByText("Team budget")).parentElement!;
    expect(card).toHaveTextContent("$1,000");
    expect(card).toHaveTextContent("No per-person limit");
    expect(screen.queryByText("LiteLLM gateway")).not.toBeInTheDocument();
  });

  it.each([
    [true, "No per-person limit"],
    [false, "$50 per person"],
  ])(
    "shows an owner a per-person limit only where it applies (sub-teams: %s)",
    async (hasChildren, expected) => {
      const limits = { group_total: null, per_user: 50 };
      vi.mocked(api.organizationChildren).mockImplementation(async (parent) => {
        const data = organizationChildren(parent);
        return {
          ...data,
          groups: data.groups.map((group) => ({
            ...group,
            ...limits,
            has_children: hasChildren,
          })),
        };
      });
      renderOrganization();
      const card = (await screen.findByText("Team budget")).parentElement!;
      expect(card).toHaveTextContent(expected);
    },
  );

  it("closes the usage report from its button or its close control", async () => {
    renderOrganization();
    const open = await screen.findByRole("button", {
      name: "Usage report, Engineering, 5 users",
    });
    fireEvent.click(open);
    expect(
      await screen.findByRole("region", { name: "Usage report" }),
    ).toBeVisible();
    // The same button hides it again.
    fireEvent.click(
      screen.getByRole("button", { name: "Hide report, Engineering, 5 users" }),
    );
    expect(
      screen.queryByRole("region", { name: "Usage report" }),
    ).not.toBeInTheDocument();
    // Or the report's own close control, which returns focus to the button.
    fireEvent.click(
      screen.getByRole("button", {
        name: "Usage report, Engineering, 5 users",
      }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Close usage report" }),
    );
    expect(
      screen.queryByRole("region", { name: "Usage report" }),
    ).not.toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole("button", {
          name: "Usage report, Engineering, 5 users",
        }),
      ).toHaveFocus(),
    );
    // A selected group's report closes with the group.
    fireEvent.click(
      await within(await groupList()).findByRole("button", {
        name: "Infrastructure, 4 users",
      }),
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "Close usage report" }),
    );
    expect(
      screen.queryByRole("region", { name: "Usage report" }),
    ).not.toBeInTheDocument();
  });

  it("expands and collapses every group that has sub-groups", async () => {
    renderOrganization();
    const rows = await groupList();
    fireEvent.click(await screen.findByRole("button", { name: "Expand all" }));
    expect(
      await within(rows).findByRole("button", { name: "Platform, 3 users" }),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Collapse all" }));
    expect(
      within(rows).queryByRole("button", { name: "Platform, 3 users" }),
    ).not.toBeInTheDocument();
  });

  it("hides Expand all when no listed group has sub-groups", async () => {
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) => {
      const data = organizationChildren(parent);
      return parent
        ? {
            ...data,
            groups: data.groups.map((group) => ({
              ...group,
              has_children: false,
            })),
          }
        : data;
    });
    renderOrganization();
    await within(await groupList()).findByRole("button", {
      name: "Infrastructure, 4 users",
    });
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /^(Expand|Collapse) all$/ }),
      ).not.toBeInTheDocument(),
    );
  });

  it("combines several departments in the cards, table and report", async () => {
    // A third department, so two selected ones are not "all groups".
    const overview = organizationOverview();
    const sales = {
      ...overview.groups.find((group) => group.id === "marketing")!,
      id: "sales",
      name: "Sales",
      path: ["Sales"],
      team_id: "demo-sales",
      members: 0,
    };
    vi.mocked(api.organization).mockResolvedValue({
      ...overview,
      groups: [...overview.groups, sales],
    });
    vi.mocked(api.organizationChildren).mockImplementation(async (parent) => {
      const children = organizationChildren(parent);
      return parent
        ? children
        : {
            ...children,
            groups: [
              ...children.groups,
              {
                ...sales,
                has_children: false,
              } as (typeof children.groups)[number],
            ],
          };
    });
    renderOrganization();
    const engineering = await screen.findByRole("button", {
      name: "Engineering",
      pressed: true,
    });
    // The last selected department cannot be switched off.
    fireEvent.click(engineering);
    expect(engineering).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(
      screen.getByRole("button", { name: "Marketing", pressed: false }),
    );
    expect(
      screen.getByRole("button", { name: "Marketing", pressed: true }),
    ).toBeVisible();
    expect(
      await screen.findByRole("heading", {
        name: "Groups in Engineering + Marketing",
      }),
    ).toBeVisible();
    const rows = await groupList();
    expect(
      within(rows).getByRole("button", { name: "Engineering, 5 users" }),
    ).toBeVisible();
    expect(
      within(rows).getByRole("button", { name: "Marketing, 1 user" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("img", {
        name: "Spend split across 2 departments",
      }),
    ).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", {
        name: "Usage report, Engineering + Marketing, 6 users",
      }),
    );
    await waitFor(() =>
      expect(api.organizationUsage).toHaveBeenLastCalledWith(
        ["engineering", "marketing"],
        expect.any(String),
        expect.any(String),
      ),
    );
    expect(
      await screen.findByRole("heading", {
        name: "Usage in Engineering + Marketing",
      }),
    ).toBeVisible();
    await waitFor(() =>
      expect(api.organizationUsers).toHaveBeenLastCalledWith(
        ["engineering", "marketing"],
        1,
      ),
    );
  });
});
