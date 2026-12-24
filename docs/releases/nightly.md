# LiteGate nightly

> **Nightly build, not a stable release.** Built automatically from the
> `nightly` branch: the latest stable LiteGate plus features that wait on a
> change outside LiteGate. Use it to try those features; run a stable release
> in production.

## Highlights

- **Budget windows.** One weekly schedule (for example weekday mornings or
  weekends) for every organization team, with a budget for each window. Spend
  starts at $0 when a window opens. Teams can set their own amounts, and LiteLLM
  enforces them.
- **Safe on any LiteLLM.** At startup LiteGate tests whether LiteLLM supports
  scheduled team budgets. If not, it starts normally, ignores the windows and uses
  `groupTotal`.
- **Splits among people.** Administrators and team owners split a team's windows on
  the Organization page, in percent or dollars, for every window or for one.
- **My key** shows the open window, when it ends and what is left. See
  [Budget windows](../configuration.md#budget-windows-nightly).

## Upgrade Notes

- Budget windows need a LiteLLM with
  [BerriAI/litellm#56337](https://github.com/BerriAI/litellm/pull/56337). Earlier
  nightlies enforced windows on any LiteLLM; this one does not.
- The new `budgetWindows` setting replaces `team_budget_windows`
  (`TEAM_BUDGET_WINDOWS`, `config.teamBudgetWindows`) and `team_budget_overrides`.
  Move a team's amounts to `budget.windows` in `organizationHierarchy`. Caps and
  splits saved in the portal of an earlier nightly are not carried over.
- Windows apply only to teams in `organizationHierarchy`. Run a single replica.
- Nightly images otherwise use the same configuration as the stable release
  they are based on.
- Each nightly is an immutable `nightly-YYYYMMDD-<sha>` image and git tag; the
  `nightly` image tag moves to the newest one. Pin the dated tag to stay on a
  build.
