# LiteGate-enforced Budget Windows Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `TEAM_BUDGET_WINDOWS` cap team spend on stock LiteLLM by having LiteGate move each team's `max_budget` at window edges.

**Architecture:** Schedule math lives on `BudgetWindows` (`app/budget_windows.py`). A pure function computes the LiteLLM changes a team needs at a given instant from its record (`app/services/team_window_state.py`). Team create/update and a lifespan edge timer (`app/services/team_budget_window_sync.py`) both use it. Organization sync asks one helper (`app/services/team_window_policy.py`) which team policy to expect.

**Tech Stack:** FastAPI, pydantic v2, zoneinfo, pytest + pytest-asyncio (AsyncMock); React + TypeScript + vitest.

**Spec:** `docs/superpowers/specs/2026-11-28-litegate-budget-window-enforcement-design.md`

## Global Constraints

- Python files must not exceed 400 lines (`api_v1.py` is at 399: net-zero or smaller there).
- No new dependencies. No SQLite state; window state lives in team metadata key `litegate_window_state`.
- Custom choices stay under metadata key `litegate_window_budgets` (`OVERRIDES`).
- While windows are on: request fields `max_budget`, `budget_duration`, `budget_limits` on team create/update return `422` with detail "<field> is managed by the budget windows".
- `max_budget = start_spend + cap`, or `null` when unlimited or outside every window. Every team gets `budget_duration: null`.
- No scheduled `budget_limits` entries are written; existing scheduled ones are removed, plain ones kept.
- Audit: one `team.budget_windows_applied` event per pass (startup, edge, windows-off cleanup), actor `system:litegate`.
- Do not commit or push (AGENTS.md); leave changes in the working tree.
- Before handing off: backend `ruff format`; frontend `format`, `lint`, `typecheck`.

## Review Focus

- Restart in the middle of a window: must keep `start_spend` (no refill) — Task 2 test `test_same_occurrence_keeps_baseline`.
- Overnight window after midnight: still the same occurrence — Task 1 test `test_overnight_after_midnight_belongs_to_start_day`.
- DST zone edge (Europe/Berlin, last Sunday of March): edges at wall-clock times — Task 1 test `test_next_edge_follows_dst`.
- Organization team with window cap: drift check must not report "policy migration pending", and `finish_team` must not clear the cap — Task 5 tests.
- Advanced team update keeps the freshly written `litegate_window_state` instead of the stale metadata copy — Task 3 test `test_advanced_update_keeps_window_state`.

---

### Task 1: Schedule occurrences and edges

**Files:**
- Modify: `backend/app/budget_windows.py`
- Test: `backend/tests/test_budget_window_schedule.py` (new)

**Interfaces:**
- Produces: `BudgetWindows.occurrence(now: datetime) -> tuple[BudgetWindow, datetime] | None` — the open window and its occurrence start as an aware datetime in `self.zone`; `BudgetWindows.next_edge(now: datetime) -> datetime` — the next instant (strictly after `now`) at which any window starts or ends.

- [ ] **Step 1: Write failing tests** (zone `Europe/Berlin`, windows `morning` Mon–Fri 08:00–13:00, `afternoon` Mon–Fri 13:00–18:00, `night` Fri 22:00–02:00):
  - `test_occurrence_inside_window`: Mon 2026-11-30 09:00 Berlin → (`morning`, 2026-11-30T08:00+01:00).
  - `test_occurrence_outside_window`: Mon 19:00 → `None`.
  - `test_overnight_after_midnight_belongs_to_start_day`: Sat 2026-12-05 01:00 → (`night`, Fri 2026-12-04T22:00+01:00).
  - `test_next_edge_back_to_back`: Mon 12:30 → Mon 13:00; Mon 13:00 → Mon 18:00.
  - `test_next_edge_follows_dst`: zone Europe/Berlin, Fri 2027-03-26 19:00 with only `morning` → Mon 2027-03-29T08:00+02:00.
  - `test_utc_offset_zone`: `UTC+2`, Mon 06:30Z → (`morning`, 08:00 in Etc/GMT-2).
- [ ] **Step 2:** `cd backend && python -m pytest tests/test_budget_window_schedule.py -q` → FAIL (AttributeError).
- [ ] **Step 3:** Implement both methods. Approach: convert `now` to `ZoneInfo(self.zone)`; take the local week-minute; for `occurrence` find the weekly interval from `weekly_intervals()` containing it (intervals that wrapped past Sunday map back to their start day) and build the start from the local date minus the day offset at the window's `start` time; for `next_edge` scan local days from today to today+8 building aware datetimes for each window's start and end (end = start + `length()`), return the smallest > `now`.
- [ ] **Step 4:** rerun → PASS.

### Task 2: Per-team window state (pure)

**Files:**
- Create: `backend/app/services/team_window_state.py`
- Test: `backend/tests/test_team_window_state.py` (new)

**Interfaces:**
- Consumes: Task 1 `occurrence`; `team_budget_windows.caps(chosen, team_id)` and `overrides(team)`.
- Produces: `STATE = "litegate_window_state"`; `changes(team: dict, now: datetime, chosen: dict | None = None) -> dict` — LiteLLM update fields (`max_budget`, `budget_duration`, `metadata`) needed now, `{}` when nothing differs; `chosen` defaults to `overrides(team)`; returned `metadata` is the team's metadata with `STATE` (and `OVERRIDES` = chosen) set. `window_spend(team: dict) -> float` — `max(0, spend - start_spend)` for the stored occurrence.

- [ ] **Step 1: Failing tests** (team spend 182.6, defaults morning 40, afternoon unlimited):
  - `test_new_occurrence_sets_baseline`: no state, Mon 09:00 → `max_budget == 222.6`, state `{"window":"morning","opened_at":"2026-11-30T08:00:00+01:00","start_spend":182.6,"cap":40}`, `budget_duration is None`.
  - `test_same_occurrence_keeps_baseline`: state start_spend 150 for that occurrence, spend 182.6 → `max_budget == 190`.
  - `test_unlimited_records_baseline`: Mon 14:00 → `max_budget is None`, state window `afternoon`, start_spend 182.6, cap None.
  - `test_cap_change_mid_window_keeps_baseline`: state start 150 cap None, chosen `{"afternoon": 20}` → `max_budget == 170`.
  - `test_spend_below_baseline_rebaselines`: state start 300, spend 182.6 → start_spend 182.6.
  - `test_outside_window_clears_cap`: Mon 19:00 → `max_budget is None`, state window None.
  - `test_no_change_returns_empty`: apply `changes` result onto team, call again → `{}`.
  - `test_window_spend`: start 150, spend 182.6 → 32.6.
- [ ] **Step 2:** run → FAIL (module missing).
- [ ] **Step 3:** Implement per spec "Applying the current window" steps 1–6; `opened_at` via `isoformat()`; compare rounded floats is unnecessary (exact values from LiteLLM).
- [ ] **Step 4:** run → PASS.

### Task 3: Team requests and usage without #54147

**Files:**
- Modify: `backend/app/services/team_budget_windows.py`, `backend/app/routers/api_v1.py`, `backend/app/services/policy_team_update.py`
- Test: `backend/tests/test_team_budget_windows.py` (rewrite the budget_limits assertions)

**Interfaces:**
- Consumes: Task 2 `changes`, `window_spend`, `STATE`.
- Produces: `apply(team_id: str | None, changes: dict, window_budgets: dict | None) -> dict` (same signature; now returns `max_budget`/`budget_duration`/`metadata` instead of `budget_limits`); `usage(team_id) -> dict` (same shape). Removed: `UNSUPPORTED`, `guarded`, `merge`, `amounts`, `scheduled`, `synced`.

- [ ] **Step 1: Tests** (replace the old ones that assert `budget_limits`):
  - create with `window_budgets {"morning": 2}` at a frozen Mon 09:00 → LiteLLM `create_team` payload has `max_budget == 2`, `budget_duration is None`, metadata `STATE.start_spend == 0`, no `budget_limits`.
  - update `{"window_budgets": {"morning": None}}` → `max_budget is None`, state cap None.
  - `max_budget`, `budget_duration`, `budget_limits` in create or update → 422 "… is managed by the budget windows".
  - usage: team with state start 150 spend 182.6 in `morning` → morning `current_spend == 32.6`, `active is True`, `max_budget == 40`; afternoon `current_spend == 0`, `active is False`, `next_start` ISO of next occurrence.
  - `test_advanced_update_keeps_window_state`: Advanced update forwards request `metadata[STATE]`, not the stale one.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement. `apply` reads the team via `upstream.team_info` for updates (as today) and calls `changes(team, now)`, `now = datetime.now(timezone.utc)` through a module-level `clock()` helper tests patch. Remove `guarded(...)` wrappers in `api_v1.py` (call `llm.create_team` / update directly). `policy_team_update.update` keeps request `STATE` like `OVERRIDES`. `usage` computes `active`/`next_start` from `occurrence`/schedule.
- [ ] **Step 4:** `python -m pytest tests/test_team_budget_windows.py -q` → PASS.

### Task 4: Startup pass, edge timer and windows-off cleanup

**Files:**
- Modify: `backend/app/services/team_budget_window_sync.py`, `backend/app/main.py`
- Test: `backend/tests/test_team_budget_window_sync.py` (new; move the existing sync tests here)

**Interfaces:**
- Consumes: Task 2 `changes`, `STATE`; Task 1 `next_edge`.
- Produces: `apply_all(now: datetime) -> list[str]` (failed team ids); `cleanup() -> int`; `run() -> None` (the lifespan task: cleanup when windows are off, else `apply_all` then loop to edges, retrying failures every 60 s).

- [ ] **Step 1: Tests:**
  - `apply_all` writes only teams with non-empty `changes`, strips scheduled `budget_limits` (entries with `schedule` or `sched:` duration) and keeps plain ones, records exactly one audit event with counts and failures.
  - A failing `update_team` lands in the returned failures; other teams still written.
  - `cleanup` with windows off: teams carrying `STATE` get `max_budget: None` and metadata without `STATE`; teams without it untouched; one audit event.
  - `run` loop: with patched `clock`/`asyncio.sleep`, sleeps in chunks ≤ 60 s and calls `apply_all` once at the edge, then retries failed ids next tick.
  - Missing team ids from `team_budget_overrides` still logged (existing test kept).
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement; `main.py` starts `team_budget_window_sync.run()` instead of `sync_team_windows()`.
- [ ] **Step 4:** run → PASS.

### Task 5: Organization teams accept window policy

**Files:**
- Create: `backend/app/services/team_window_policy.py`
- Modify: `backend/app/services/organization_client.py:43-66`, `backend/app/services/organization_key_policy.py:102-146`, `backend/app/services/organization_reports.py:107,128`
- Test: `backend/tests/test_team_window_policy.py` (new)

**Interfaces:**
- Produces: `team_policy(duration: str | None) -> dict` — `{"budget_duration": None}` when windows are on, else `{"max_budget": None, "budget_duration": duration}`; `policy_mismatch(team: dict, duration: str | None) -> bool`.

- [ ] **Step 1: Tests:** windows on → `policy_mismatch({"max_budget": 222.6, "budget_duration": None}, "30d") is False`; off → True for the same. `finish_team` with windows on and team `max_budget` set: does not run the key-protection scan and does not send `max_budget`. `sync_root` creates with `budget_duration: None` and no `max_budget` when windows are on. Organization overview/detail with windows on and a capped team → `sync_error is None`.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement and use the helper at the four sites. **Step 4:** run → PASS, plus `python -m pytest tests -q -k organization` → PASS.

### Task 6: Team page hides the team's own budget

**Files:**
- Modify: `frontend/src/components/AdminTeams.tsx`, the `CurrentPolicySettings` component (prop `hideBudget`)
- Test: `frontend/src/components/AdminTeams.test.tsx`

- [ ] **Step 1: Tests:** with a schedule: dialog has no "Maximum budget (USD)" field; update payload has no `max_budget`/`budget_duration`; Current team settings omits Maximum budget; team row shows spend without "of $" and no team usage bar. Without a schedule: all unchanged.
- [ ] **Step 2:** `npx vitest run src/components/AdminTeams.test.tsx` → FAIL. **Step 3:** implement. **Step 4:** PASS.

### Task 7: Documentation

**Files:** `docs/configuration.md`, `API.md`, `docs/releases/nightly.md`, `CHANGELOG.md`, `deploy/helm/litegate/values.yaml`, `deploy/docker-compose/config.yaml`, `.env.example`, `DEPLOYMENT.md` (if it says #54147).

- [ ] Replace "needs LiteLLM #54147" with LiteGate enforcement; describe edges, restart/catch-up, the 422s, organization teams losing their reset period and group spend becoming all-time, accuracy limits, windows-off cleanup. Run `python scripts/check_docs.py` → "Local Markdown links are valid".

### Task 8: Full verification

- [ ] `cd backend && python -m ruff format app tests && python -m pytest -q` → 0 failures.
- [ ] `cd frontend && npm run format && npm run lint && npm run typecheck && npm test && npm run build && npm run test:e2e` → all pass.
- [ ] `helm lint deploy/helm/litegate`, `python scripts/version.py --check`.
- [ ] Demo walkthrough of Teams page and dialog (windows on).
- [ ] Live test against stock LiteLLM (if Docker is available): throwaway LiteLLM v1.93.0 + Postgres with a test master key and a `mock_response` model; run LiteGate with a window open now and cap $X; send requests through a team key until blocked; restart LiteGate mid-window and confirm no refill; change the cap mid-window; confirm unlimited clears `max_budget`.
