import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { KeyInfo } from "../types";
import { BudgetCard, CreateKeyCard } from "./MyKey";

describe("CreateKeyCard", () => {
  it.each([
    [true, "Saved keys can be shown again when you need them."],
    [false, "The secret is shown once, so copy it straight away."],
  ])("describes secret visibility when saved keys is %s", (savedKeys, text) => {
    render(
      <CreateKeyCard
        pending={false}
        paused={false}
        savedKeys={savedKeys}
        onCreate={vi.fn()}
      />,
    );
    expect(screen.getByText(text)).toBeVisible();
  });
});

describe("BudgetCard in a budget window", () => {
  const show = (key: Partial<KeyInfo>) =>
    render(
      <BudgetCard
        keyInfo={{ spend: 90, organization_managed: true, ...key } as KeyInfo}
      />,
    );
  const until = "2027-01-04T12:00:00+00:00";

  it("shows a person's share of the open window and the team's budget", () => {
    show({
      user_budget: 10,
      user_spend: 4,
      budget_window: { name: "morning", until, team_budget: 40 },
    });
    expect(screen.getByText(/^morning window, until /)).toBeVisible();
    expect(screen.getByText("$6.00")).toBeVisible();
    expect(screen.getByText("team budget now").parentElement).toHaveTextContent(
      "$40.00",
    );
    expect(screen.queryByText("per day")).toBeNull();
  });

  it("names the team's budget when there is no personal limit", () => {
    show({
      user_spend: 4,
      budget_window: { name: "morning", until, team_budget: 40 },
    });
    expect(
      screen.getByText("No personal limit. Your team shares $40.00"),
    ).toBeVisible();
    expect(screen.getByText("spent this window")).toBeVisible();
  });

  it("says when the next window opens", () => {
    show({ budget_window: { name: null, until, team_budget: null } });
    expect(
      screen.getByText(/^No budget window is open. The next one opens /),
    ).toBeVisible();
    expect(screen.getByText("Unlimited")).toBeVisible();
  });
});
