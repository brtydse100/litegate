# LiteGate-enforced team budget windows (nightly)

## Intent

Scheduled team budget windows (`TEAM_BUDGET_WINDOWS`, nightly) must cap team
spending on the LiteLLM deployments in use today (stock LiteLLM, e.g.
v1.93.0), without BerriAI/litellm#54147. The current nightly only writes
scheduled `budget_limits` entries, which stock LiteLLM does not enforce, so no
window caps anything. This feature is why the nightly exists: it is needed now;
once #54147 ships, the native path can return in a stable release.

## Goals

- A team's spend in a window is capped at that window's cap for the team
  (configuration override, else the team's custom choice, else
  `default_team_budget`), and spend "starts at $0" when each window opens.
- Outside every window a team has no cap.
- Works on stock LiteLLM using only the team `max_budget` LiteLLM already
  enforces.
- Survives LiteGate restarts and downtime: no window ever refills because
  LiteGate restarted, and missed edges are applied on startup.
- The Teams page keeps showing the open window, spend of its cap, what is left
  and when it resets.

## Non-goals

- Per-person shares that reset with each window. Windows cap the **team**
  only. Team leaders keep the existing per-person allowances (key budgets with
  their own reset period); a person is blocked by whichever limit they hit
  first.
- Supporting #54147 in this nightly. The scheduled-`budget_limits` path is
  removed; it stays in git history (commit 9098432 onward) for when LiteLLM
  ships it.
- Multiple replicas. Production is single-replica already; the edge timer is
  process-local like other operational state.

## Anti-goals

- A restart or a re-sync that resets a team's window spend to $0 (a refill).
- A team's own `max_budget` silently fighting the window cap. While windows
  are on, the window is the authority and the team `max_budget` is ignored.
- Caps left behind on teams after `TEAM_BUDGET_WINDOWS` is removed.

## Approaches considered

- **A. LiteGate moves each team's `max_budget` at window edges (chosen).**
  At a window open, `max_budget = spend at open + window cap`; at a close, the
  next window's cap or no cap. Uses LiteLLM's existing hard enforcement.
  Trade-off: LiteGate must run at edges (catches up on restart).
- B. Poll spend and toggle the team's `blocked` flag. Rejected: overshoots by
  the poll interval and takes over the admin's manual Block switch.
- C. Stock `budget_limits` with `budget_duration`. Rejected: rolling periods,
  cannot express wall-clock windows such as "Mon–Fri 08:00–13:00".

The user picked A and agreed to drop the #54147 path from this nightly.

## Design

### Window state on each team

LiteGate stores, in the team's LiteLLM metadata, under
`litegate_window_state`:

```json
{"window": "weekday-morning", "opened_at": "2026-11-30T08:00:00+02:00",
 "start_spend": 182.60, "cap": 40}
```

- `window` / `opened_at`: the window occurrence the baseline belongs to
  (`opened_at` is that occurrence's start in the schedule's zone). Null
  `window` means "outside every window".
- `start_spend`: the team's LiteLLM `spend` when that occurrence opened (or
  when LiteGate first applied it).
- `cap`: the cap applied; null is unlimited.

Custom choices stay in `litegate_window_budgets` as today. No SQLite state.

### Applying the current window to a team (one function, idempotent)

Given the team record and "now":

1. Find the open window occurrence (id + start) from the schedule, or none.
2. Cap = configuration override → custom choice → `default_team_budget`
   (existing `caps()` logic).
3. If no window is open: `max_budget = null`, state `window: null`.
4. Baseline: if the stored state names the same window **and** `opened_at`,
   keep `start_spend` (no refill); otherwise (new occurrence, missed edge, or
   first run) `start_spend = spend` now. This happens for unlimited windows
   too, so a later switch from Unlimited to a cap counts the window's spend
   from its start.
5. `max_budget = start_spend + cap`, or `null` when the cap is unlimited.
6. Write `max_budget` and the metadata state only if something differs.

A cap change mid-window (dialog, API, or configuration change on restart,
including to or from Unlimited) keeps the baseline and only moves the cap.

Why `start_spend + cap` rather than the cap alone: LiteLLM compares
`max_budget` with the team's total spend, which only grows (its reset period
is cleared). Setting `max_budget` to the cap alone would block any team whose
total spend already exceeds it. Resetting team spend to 0 instead was
rejected: it erases spend history used by the Teams and Organization pages.

Window spend = `spend − start_spend` (never below 0).

### Edge timer

- Started from the app lifespan when `TEAM_BUDGET_WINDOWS` is set, replacing
  the current startup sync task.
- On start: apply the current window to every team (paginated listing,
  bounded concurrency as today), which is also the catch-up for downtime.
- Then sleep until the next edge (any window start or end in the schedule's
  zone, computed with zoneinfo so IANA zones follow DST), in chunks of at most
  60 s so clock jumps and sleep/hibernate are tolerated, and apply to every
  team at the edge. Back-to-back windows (13:00 end = 13:00 start) are one
  edge.
- Teams whose write failed are retried on the next minute tick until they
  succeed or the next edge supersedes them.
- Audit: one `team.budget_windows_applied` event per edge pass with the window,
  counts and per-team failures (not one event per team per edge).

### Team create, update and the team's own budget

- While windows are on, team create/update requests containing `max_budget` or
  `budget_duration` return `422` ("managed by the budget windows"), like
  `budget_limits` today. `window_budgets` keeps working.
- Team create applies the current window immediately (start spend 0).
- A `window_budgets` change applies the current window to that team in the
  same request.
- The team dialog hides Maximum budget and Budget reset while windows are on.
  Team rows show spend without "of $X" (the `max_budget` LiteGate sets is not
  meaningful to people) and keep the open-window line.
- Every team, organization-managed included: LiteGate clears
  `budget_duration` when it first applies windows, so LiteLLM never resets
  team spend mid-window.

### Usage endpoint

`GET /api/v1/teams/{team_id}/budget-windows` keeps its response shape but is
computed by LiteGate: `max_budget` = the window's cap for the team,
`current_spend` = window spend for the open window (0 for others), `active`
and `next_start` from the schedule. No dependency on `budget_limits_usage`.

### Removing the #54147 path

- Stop writing scheduled `budget_limits` entries; the startup pass removes any
  existing scheduled entries (from earlier nightly deployments) and keeps plain
  ones.
- Drop `UNSUPPORTED` / `guarded()` and the `budget_limits_usage` reads.
- `budget_limits` in requests stays rejected with `422` while windows are on.

### Turning windows off

When `TEAM_BUDGET_WINDOWS` is unset, startup clears `max_budget` on teams that
carry `litegate_window_state` and removes that metadata key, audited. Their old
`max_budget` / `budget_duration` are not restored (not stored).

### Organization-managed teams

The organization sync writes `max_budget: null` and `budget_duration =
root.duration` on root teams and reports any non-null `max_budget` as
"policy migration pending". While windows are on:

- `sync_root` writes and expects `max_budget` left to the window timer and
  `budget_duration: null` (decided by the user: one rule for every team).
- The drift checks in `organization_reports` (`group_detail`, `team_status`)
  accept that policy instead of reporting "policy migration pending".
- Consequence (accepted): an organization group's spend on the Organization
  page becomes all-time team spend rather than spend since the last reset.
  Per-person allowances are unaffected; they reset on their own keys.

## Builder calls (settled by Claude; correct if wrong)

- **Which teams:** every LiteLLM team, including organization root and child
  teams and teams LiteGate did not create (as the current nightly does). Each
  team is capped on its own LiteLLM `spend`; a parent group's cap does not
  include its children's spend, because LiteLLM teams are flat.
- **Overnight windows** (`end <= start`, allowed by the validator): an
  occurrence belongs to the day it starts; `opened_at` is that start, also for
  the part after midnight, so midnight is never an edge.
- **Spend below `start_spend`** (a reset or adjustment made outside
  LiteGate): re-baseline to the current spend at the next apply. This can
  refill once; accepted as rare.
- **Drift:** a `max_budget` changed directly in LiteLLM is corrected at the
  next edge, team save or restart. The minute tick only retries failed
  writes; it does not scan every team.
- **State always written,** also outside every window (`window: null`), so
  turning windows off finds every team LiteGate touched.
- **The 422 on `max_budget` / `budget_duration`** covers every LiteGate team
  write path for people (create, update, Advanced). The organization sync is
  changed separately as described above.
- **Audit:** one event per pass: each edge, the startup catch-up and the
  windows-off cleanup.

## Accuracy limits (accepted)

- LiteLLM records spend in batches, so a team can overshoot a cap slightly,
  as with any LiteLLM budget. Spend still unrecorded at an edge counts against
  the next window.
- If LiteGate is down at an edge, the previous cap stays in force until it
  restarts.

## Documentation and checks

Update `docs/configuration.md` (enforcement now by LiteGate, no LiteLLM PR
needed, restart and accuracy behaviour), `API.md` (422s, usage endpoint),
`docs/releases/nightly.md` highlights, `CHANGELOG.md` (Unreleased, nightly)
and the deployment example comments that say "needs LiteLLM #54147".

## Left to the builder

Module layout (keep files under 400 lines), exact metadata key spelling,
retry tick mechanics, and test structure.
