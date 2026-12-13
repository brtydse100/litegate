# LiteGate nightly

> **Nightly build, not a stable release.** Built automatically from the
> `nightly` branch: the latest stable LiteGate plus features that wait on a
> change outside LiteGate. Use it to try those features; run a stable release
> in production.

## Highlights

- **Scheduled team budget windows.** One schedule of windows (for example
  weekday mornings or weekends), each with its own budget, that every team
  shares. Spend starts at $0 when a window opens. LiteGate enforces the windows
  itself, on any LiteLLM version, by moving each team's budget at the window
  edges. A short
  `team_budget_overrides` block overrides caps for the teams that differ, and admins can set a custom cap or
  unlimited per team.
- **Native windows on LiteLLM with scheduled team budgets.** When LiteLLM
  supports them ([BerriAI/litellm#56337](https://github.com/BerriAI/litellm/pull/56337),
  unreleased), LiteGate detects it at startup and lets LiteLLM enforce each
  team's windows; otherwise it falls back to moving budgets itself. Teams switch
  only between windows.
- The Teams page shows the open window on every team: spend of its cap, what
  is left and when it resets. See
  [Scheduled team budget windows](../configuration.md#scheduled-team-budget-windows-nightly).
- **Member splits.** Split each window's team budget among the team's members
  on the Organization page, as percentages or dollar amounts, for every window
  or per window; a group's sub-teams appear as collapsed sections. Team owners
  and team admins split their teams; splits may add up to more than the window:
  the team still stops at its cap. **Reset to equal split** shares it equally
  again. See [Member splits](../configuration.md#member-splits).

## Upgrade Notes

- Budget windows work on stock LiteLLM; a LiteLLM with scheduled team budgets
  is detected and used automatically. While they are on, every team's own
  budget and reset period are replaced by the windows (organization group spend
  becomes all-time spend). Run a single replica. They are off unless `team_budget_windows` (`TEAM_BUDGET_WINDOWS`, Helm
  `config.teamBudgetWindows`) is set.
- Nightly images otherwise use the same configuration as the stable release
  they are based on.
- Each nightly is an immutable `nightly-YYYYMMDD-<sha>` image and git tag; the
  `nightly` image tag moves to the newest one. Pin the dated tag to stay on a
  build.
