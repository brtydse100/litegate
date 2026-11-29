import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { TeamWindowSplitView } from "../../types";
import type { Group } from "./orgModel";
import SplitPeople from "./SplitPeople";

vi.mock("../../api/client", () => ({
  api: { teamWindowSplit: vi.fn() },
}));
vi.mock("../WindowSplitEditor", async (original) => ({
  ...(await original<typeof import("../WindowSplitEditor")>()),
  default: ({ teamId }: { teamId: string }) => <p>Editor for {teamId}</p>,
}));

const group = (id: string, parent: string | null, children = false): Group => ({
  id,
  name: id[0].toUpperCase() + id.slice(1),
  level: parent ? 1 : 0,
  path: [id],
  parent_id: parent,
  team_id: `team-${id}`,
  members: 3,
  per_user: null,
  duration: null,
  budget_source: null,
  group_total: null,
  has_children: children,
});

// infra > (apps > backend), cloud
const groups = [
  group("infra", null, true),
  group("apps", "infra", true),
  group("backend", "apps"),
  group("cloud", "infra"),
];

function view(
  teamId: string,
  members: number,
  extra: Partial<TeamWindowSplitView> = {},
): TeamWindowSplitView {
  return {
    team_id: teamId,
    team_alias: null,
    split: null,
    members: Array.from({ length: members }, (_, index) => ({
      user_id: `${teamId}-${index}`,
      email: "",
      role: "user",
    })),
    windows: [
      {
        id: "morning",
        days: ["mon"],
        start: "08:00",
        end: "13:00",
        label: "",
        cap: 40,
      },
    ],
    allowances: {},
    open_window: "morning",
    actor_user_id: "owner",
    can_edit: true,
    ...extra,
  };
}

function setup(root: Group) {
  vi.mocked(api.teamWindowSplit).mockImplementation(async (teamId) =>
    teamId === "team-infra"
      ? view(teamId, 0)
      : teamId === "team-cloud"
        ? view(teamId, 1, {
            can_edit: false,
            split: { mode: "percent", default: {}, windows: {} },
          })
        : view(teamId, 2),
  );
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <SplitPeople group={root} groups={groups} />
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());

it("lists a branch's teams as closed sections, nested down to the people", async () => {
  setup(groups[0]);
  const cloud = await screen.findByRole("button", { name: /Cloud/ });
  const apps = screen.getByRole("button", { name: /Apps/ });
  expect(cloud).toHaveAttribute("aria-expanded", "false");
  expect(apps).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText(/Editor for/)).not.toBeInTheDocument();
  // No section for the branch's own team: it has no direct members.
  expect(screen.queryByText(/direct members/)).not.toBeInTheDocument();
  expect(
    await within(cloud).findByText("1 member · $40.00 this window"),
  ).toBeInTheDocument();
  expect(within(cloud).getByText("Split saved")).toBeInTheDocument();
  expect(within(cloud).getByText("View only")).toBeInTheDocument();
  fireEvent.click(apps);
  const backend = await screen.findByRole("button", { name: /Backend/ });
  expect(backend).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(backend);
  expect(
    await screen.findByText("Editor for team-backend"),
  ).toBeInTheDocument();
  // Closing keeps the editor mounted (unsaved changes survive) but hidden.
  fireEvent.click(backend);
  expect(screen.getByText("Editor for team-backend")).not.toBeVisible();
});

it("shows a team of people's editor directly, without sections", async () => {
  setup(groups[3]);
  expect(await screen.findByText("Editor for team-cloud")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { expanded: false }),
  ).not.toBeInTheDocument();
});
