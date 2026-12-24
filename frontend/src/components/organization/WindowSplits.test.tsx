import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { api } from "../../api/client";
import type { BudgetGroup, BudgetView } from "../../types/budgets";
import WindowSplits, { windowHours, windowTime } from "./WindowSplits";

const person = (user_id: string, can_edit = true) => ({
  user_id,
  email: `${user_id}@example.com`,
  allocation: null,
  override: null,
  mode: "fixed" as const,
  used: 0,
  remaining: null,
  can_edit,
  windows: {},
});

const group = (id: string, extra: Partial<BudgetGroup> = {}) =>
  ({
    id,
    name: id,
    path: [id],
    parent_id: null,
    duration: "30d",
    assigned: 0,
    allocated: 0,
    remainder: null,
    overcommitted: false,
    used: 12,
    remaining: null,
    per_user: null,
    users: [person("ann"), person("ben")],
    windows: [
      { name: "morning", budget: 40, source: "own" },
      { name: "weekend", budget: null, source: "default" },
    ],
    split: null,
    ...extra,
  }) as BudgetGroup;

const budgets = (groups: BudgetGroup[], open: string | null = "morning") =>
  ({
    revision: 7,
    groups,
    windows: {
      timezone: "Europe/Berlin",
      open,
      until: "2027-01-04T07:00:00+00:00",
      items: [
        {
          name: "morning",
          days: ["mon", "tue", "wed", "thu", "fri"],
          hours: "08:00-13:00",
          next_start: "2027-01-04T07:00:00+00:00",
        },
        {
          name: "weekend",
          days: ["sat", "sun"],
          hours: "00:00-00:00",
          next_start: "2027-01-08T23:00:00+00:00",
        },
      ],
    },
  }) as unknown as BudgetView;

function show(view: BudgetView, ids = view.groups.map((item) => item.id)) {
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <WindowSplits view={view} groupIds={ids} />
    </QueryClientProvider>,
  );
  return client;
}

const share = (name: string) =>
  screen.getByRole("spinbutton", { name: `Share for ${name}@example.com` });
const type = (name: string, value: string) =>
  fireEvent.change(share(name), { target: { value } });
const press = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));

const spies = () => ({
  save: vi
    .spyOn(api, "saveWindowSplit")
    .mockResolvedValue(budgets([group("A")])),
  reset: vi
    .spyOn(api, "resetWindowSplit")
    .mockResolvedValue(budgets([group("A")])),
});
let { save, reset } = {} as ReturnType<typeof spies>;
beforeEach(() => {
  ({ save, reset } = spies());
});
afterEach(() => vi.restoreAllMocks());

describe("schedule wording", () => {
  test("names days, hours and times in the schedule's timezone", () => {
    const [morning, weekend] = budgets([]).windows!.items;
    expect(windowHours(morning)).toBe("Mon–Fri 08:00–13:00");
    expect(windowHours(weekend)).toBe("Sat, Sun all day");
    expect(
      windowHours({ ...morning, days: ["mon", "wed", "thu", "fri"] }),
    ).toBe("Mon, Wed–Fri 08:00–13:00");
    expect(
      windowHours({
        ...morning,
        days: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
      }),
    ).toBe("Every day 08:00–13:00");
    expect(windowTime("2027-01-04T07:00:00+00:00", "Europe/Berlin")).toBe(
      "Mon 08:00",
    );
  });
});

describe("window budgets", () => {
  test("are read-only and show the open window's spend", () => {
    show(budgets([group("A")]));
    expect(screen.getByText(/morning is open until Mon 08:00/)).toBeVisible();
    const list = screen.getByRole("list", { name: "Window budgets of A" });
    expect(within(list).getByText("$12 of $40")).toBeVisible();
    expect(within(list).getByText("Unlimited")).toBeVisible();
    expect(within(list).queryByRole("textbox")).toBeNull();
  });

  test("say what happens while no window is open", () => {
    show(budgets([group("A")], null));
    expect(
      screen.getByText(
        /No window is open, so nothing is limited. morning opens Mon 08:00/,
      ),
    ).toBeVisible();
  });

  test("show nothing while windows are off", () => {
    show({ ...budgets([group("A")]), windows: null });
    expect(screen.queryByText("Budget windows")).toBeNull();
  });
});

describe("split editor", () => {
  test("saves percentages for every window and leaves empty shares out", async () => {
    const client = show(budgets([group("A")]));
    expect(screen.getAllByText("No personal limit")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Save split" })).toBeDisabled();
    type("ann", "75");
    expect(screen.getByText("$30 in morning")).toBeVisible();
    // An empty share is an equal one, so these add up to more than the budget.
    expect(screen.getByText("Shares add up to 125%")).toBeVisible();
    press("Save split");
    await waitFor(() => expect(share("ann")).toHaveValue(null));
    expect(save).toHaveBeenCalledWith("A", {
      revision: 7,
      window: null,
      unit: "percent",
      shares: { ann: 75 },
    });
    expect(client.getQueryData(["organization-budgets"])).toBeDefined();
  });

  test("converts between percent and dollars without losing input", async () => {
    show(
      budgets([
        group("A", { split: { default: { ben: 33.333333 }, windows: {} } }),
      ]),
    );
    type("ann", "25");
    press("$");
    expect(share("ann")).toHaveValue(10);
    expect(share("ben")).toHaveValue(13.33);
    press("Save split");
    // The saved share that nobody touched keeps its precision.
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        "A",
        expect.objectContaining({
          unit: "dollars",
          shares: { ann: 10, ben: 13.333333 },
        }),
      ),
    );
  });

  test("gives one window its own split and lets it follow the others again", async () => {
    show(
      budgets([
        group("A", {
          split: { default: { ann: 20 }, windows: { morning: { ann: 60 } } },
        }),
      ]),
    );
    expect(share("ann")).toHaveValue(20);
    expect(screen.getByRole("button", { name: "weekend" })).toBeDisabled();
    press("morning");
    expect(share("ann")).toHaveValue(60);
    press("Use the split for every window");
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        "A",
        expect.objectContaining({ window: "morning", shares: null }),
      ),
    );
  });

  test("resets to an equal split and discards unsaved changes", async () => {
    show(
      budgets([group("A", { split: { default: { ann: 20 }, windows: {} } })]),
    );
    type("ann", "90");
    press("Discard changes");
    expect(share("ann")).toHaveValue(20);
    press("Reset to equal split");
    await waitFor(() => expect(reset).toHaveBeenCalledWith("A", 7));
  });

  test("keeps the input when saving fails, and locks the owner's own share", async () => {
    save.mockRejectedValue(new Error("Budget revision changed"));
    show(
      budgets([group("A", { users: [person("ann"), person("ben", false)] })]),
    );
    expect(share("ben")).toBeDisabled();
    type("ann", "70");
    press("Save split");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Budget revision changed",
    );
    expect(share("ann")).toHaveValue(70);
  });

  test("offers nothing to split when a team has no limits or no people", () => {
    const unlimited = [{ name: "morning", budget: null, source: "own" }];
    show(
      budgets([group("A", { windows: unlimited as BudgetGroup["windows"] })]),
    );
    expect(screen.getByText(/there is nothing to split/)).toBeVisible();
    expect(screen.queryByRole("spinbutton")).toBeNull();
  });
});

test("sub-teams are closed sections, and only opening one shows its people", () => {
  show(
    budgets([
      group("Root", { users: [] }),
      group("A", { parent_id: "Root" }),
      group("B", { parent_id: "Root", users: [person("cat")] }),
    ]),
    ["Root"],
  );
  expect(screen.queryByRole("spinbutton")).toBeNull();
  const section = screen.getByText("B").closest("details")!;
  section.open = true;
  fireEvent(section, new Event("toggle"));
  expect(share("cat")).toBeInTheDocument();
  expect(screen.getAllByRole("spinbutton")).toHaveLength(1);
});
