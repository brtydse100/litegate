import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { WindowSplitTeam } from "../types";
import MyTeams from "./MyTeams";

vi.mock("../api/client", () => ({
  api: { windowSplitTeams: vi.fn(), teamWindowSplit: vi.fn() },
}));
vi.mock("./WindowSplitEditor", () => ({
  default: ({ teamId }: { teamId: string }) => <p>Editor for {teamId}</p>,
}));

const row = (overrides: Partial<WindowSplitTeam>): WindowSplitTeam => ({
  team_id: "infra",
  team_alias: "Infrastructure",
  path: ["Infrastructure"],
  members: 4,
  open_window: "morning",
  open_cap: 40,
  has_split: false,
  ...overrides,
});

function setup(teams: WindowSplitTeam[], url = "/my-teams") {
  vi.mocked(api.windowSplitTeams).mockResolvedValue({ teams });
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <MemoryRouter initialEntries={[url]}>
        <MyTeams />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());

it("lists every team an owner manages, sub-teams under their parent", async () => {
  setup([
    row({}),
    row({
      team_id: "platform",
      path: ["Infrastructure", "Platform"],
      members: 1,
      open_cap: null,
      has_split: true,
    }),
  ]);
  expect(
    await screen.findByRole("heading", { name: "Teams you manage (2)" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText("4 members · $40.00 this window"),
  ).toBeInTheDocument();
  expect(
    screen.getByText("1 member · Open window unlimited"),
  ).toBeInTheDocument();
  expect(screen.getByText("Split saved")).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Open Infrastructure › Platform" }),
  );
  expect(await screen.findByText("Editor for platform")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /All teams/ }));
  expect(
    await screen.findByRole("heading", { name: "Teams you manage (2)" }),
  ).toBeInTheDocument();
});

it("opens a linked team directly and a single team without the list", async () => {
  setup(
    [row({}), row({ team_id: "cloud", path: ["Cloud"] })],
    "/my-teams?team=cloud",
  );
  expect(await screen.findByText("Editor for cloud")).toBeInTheDocument();
});

it("skips the list when there is only one team", async () => {
  setup([row({})]);
  expect(await screen.findByText("Editor for infra")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /All teams/ }),
  ).not.toBeInTheDocument();
});
