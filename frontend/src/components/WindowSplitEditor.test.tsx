import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { TeamWindowSplitView } from "../types";
import WindowSplitEditor, { allowance } from "./WindowSplitEditor";

vi.mock("../api/client", () => ({
  api: {
    teamWindowSplit: vi.fn(),
    saveWindowSplit: vi.fn(),
    resetWindowSplit: vi.fn(),
  },
}));

function view(
  split: TeamWindowSplitView["split"] = null,
  canEdit = true,
): TeamWindowSplitView {
  return {
    team_id: "t",
    team_alias: "Team",
    split,
    members: [
      { user_id: "lead", email: "lead@example.com", role: "admin" },
      { user_id: "a", email: "a@example.com", role: "user" },
    ],
    windows: [
      {
        id: "morning",
        days: ["mon"],
        start: "08:00",
        end: "13:00",
        label: "",
        cap: 100,
      },
      {
        id: "night",
        days: ["mon"],
        start: "18:00",
        end: "22:00",
        label: "",
        cap: null,
      },
    ],
    allowances: {},
    open_window: "morning",
    actor_user_id: "lead",
    can_edit: canEdit,
  };
}

function setup(data = view()) {
  vi.mocked(api.teamWindowSplit).mockResolvedValue(data);
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <WindowSplitEditor teamId="t" />
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());

it("computes limits like the server", () => {
  const split = {
    mode: "percent" as const,
    default: { a: 60 },
    windows: { night: { a: 10 } },
  };
  expect(allowance(split, 100, "morning", "a", 2)).toBe(60);
  expect(allowance(split, 100, "morning", "lead", 2)).toBe(50);
  expect(allowance(split, 50, "night", "a", 2)).toBe(5);
  expect(allowance(split, null, "morning", "a", 2)).toBeNull();
  expect(
    allowance(
      { mode: "dollars", default: { a: 80 }, windows: {} },
      40,
      "x",
      "a",
      2,
    ),
  ).toBe(80);
});

it("explains that no limits apply before a split and saves an overcommitted one", async () => {
  vi.mocked(api.saveWindowSplit).mockResolvedValue(
    view({ mode: "percent", default: { a: 100 }, windows: {} }),
  );
  setup();
  expect(await screen.findByText(/No member limits yet/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Share for a@example.com"), {
    target: { value: "100" },
  });
  // The warning is one line, closed until opened; the choice is remembered.
  const toggle = screen.getByRole("button", {
    name: /Limits exceed the team budget in 1 window/,
  });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  // a gets 100% and lead an equal half: $150 of the $100 window.
  expect(
    screen.getByText(/limits add up to \$150\.00 of \$100\.00/),
  ).toBeInTheDocument();
  expect(localStorage.getItem("litegate-split-warnings-open")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Save split" }));
  await waitFor(() =>
    expect(api.saveWindowSplit).toHaveBeenCalledWith("t", {
      mode: "percent",
      default: { a: 100 },
      windows: {},
    }),
  );
});

it("gives one window its own split and switching mode clears the amounts", async () => {
  setup(view({ mode: "percent", default: { a: 40 }, windows: {} }));
  fireEvent.click(await screen.findByRole("tab", { name: /08:00–13:00/ }));
  expect(screen.getByLabelText("Share for a@example.com")).toBeDisabled();
  fireEvent.click(
    screen.getByRole("button", { name: "Set a split for this window" }),
  );
  const share = screen.getByLabelText("Share for a@example.com");
  expect(share).toHaveValue(40);
  fireEvent.change(share, { target: { value: "70" } });
  fireEvent.click(screen.getByRole("radio", { name: "Dollar amount" }));
  expect(screen.getByLabelText("Amount for a@example.com")).toHaveValue(null);
});

it("resets only after confirmation and shows a refusal", async () => {
  vi.mocked(api.resetWindowSplit).mockRejectedValueOnce(
    new Error("You can't change the split of a team you belong to"),
  );
  setup(view({ mode: "percent", default: { lead: 10 }, windows: {} }));
  fireEvent.click(
    await screen.findByRole("button", { name: "Reset to equal split" }),
  );
  expect(api.resetWindowSplit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Reset split" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "team you belong to",
  );
});

it("shows your own team read-only", async () => {
  setup(view({ mode: "percent", default: { a: 40 }, windows: {} }, false));
  expect(
    await screen.findByText(
      /a parent team owner or administrator sets this split/,
    ),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Share for a@example.com")).toBeDisabled();
  expect(screen.getByRole("radio", { name: "Dollar amount" })).toBeDisabled();
  expect(
    screen.queryByRole("button", { name: "Save split" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Reset to equal split" }),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /08:00–13:00/ }));
  expect(
    screen.queryByRole("button", { name: "Set a split for this window" }),
  ).not.toBeInTheDocument();
});
