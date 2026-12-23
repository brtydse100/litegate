"""Turning budget windows on, ignoring them, and what LiteLLM teams must hold."""

import logging
from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services import budget_pass, litellm, organization_client as upstream, organization_key_policy as key_policy, window_runtime as runtime
from app.services import window_store
from tests.window_org import AFTERNOON, MORNING, WINDOWS, install, node


@pytest.fixture
def upstream_teams(monkeypatch):
    """A LiteLLM that supports scheduled budgets, unless told otherwise."""
    teams, behavior = {}, {"drops_schedule": False, "error": None}

    def stored(limits):
        found = []
        for entry in limits:
            schedule = entry.get("schedule")
            if schedule and behavior["drops_schedule"]:
                continue
            label = f"sched:{schedule['timezone']}:{','.join(schedule['days'])}:{schedule['start']}-{schedule['end']}" if schedule else None
            found.append({**entry, "budget_duration": label or entry.get("budget_duration")})
        return found

    async def create(team):
        if behavior["error"]:
            raise HTTPException(502, behavior["error"])
        teams[team["team_id"]] = {**team, "budget_limits": stored(team.get("budget_limits", []))}

    async def update(team_id, changes):
        teams[team_id].update(changes)
        teams[team_id]["budget_limits"] = stored(teams[team_id].get("budget_limits") or [])

    async def delete(team_id):
        teams.pop(team_id, None)

    async def info(team_id):
        return {"team_info": deepcopy(teams[team_id])}

    for name, call in {"create_team": create, "update_team": update, "delete_team": delete}.items():
        monkeypatch.setattr(litellm, name, AsyncMock(side_effect=call))
    monkeypatch.setattr(litellm, "list_keys", AsyncMock(return_value={"keys": []}))
    monkeypatch.setattr(upstream, "team_info", info)
    return teams, behavior


@pytest.mark.asyncio
async def test_support_turns_windows_on_and_removes_the_probe(monkeypatch, upstream_teams):
    install(monkeypatch, supported=None, leaf_a={"groupTotal": 80, "perUser": 5, "duration": "30d"})
    before = budget_pass.generation()
    assert not runtime.on() and runtime.pending()
    await runtime.check()
    assert runtime.on() and not runtime.pending() and upstream_teams[0] == {}
    assert (node("LeafA").per_user, node("LeafA").duration) == (None, None)
    assert budget_pass.generation() == before + 1
    assert window_store.load()["supported"] is True
    await runtime.check()
    assert litellm.create_team.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("behavior", [{"drops_schedule": True}, {"error": "LiteLLM team operation returned 400: bad field"}])
async def test_without_support_the_settings_are_ignored_with_a_warning(monkeypatch, upstream_teams, caplog, behavior):
    install(monkeypatch, leaf_a={"groupTotal": 80, "duration": "30d"})
    assert runtime.on()  # The last known answer, until LiteLLM is tested again.
    upstream_teams[1].update(behavior)
    with caplog.at_level(logging.WARNING):
        await runtime.check()
    assert not runtime.on() and node("LeafA").duration == "30d" and upstream_teams[0] == {}
    assert "budgetWindows is ignored" in caplog.text
    assert "Teams without any budget limit: Root/LeafB" in caplog.text
    assert window_store.load()["supported"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [True, False])
async def test_an_unreachable_litellm_keeps_the_last_known_answer(monkeypatch, upstream_teams, known):
    install(monkeypatch, supported=known)
    upstream_teams[1]["error"] = "LiteLLM is unavailable"
    await runtime.check()
    assert runtime.on() is known and runtime.pending()
    upstream_teams[1]["error"] = None
    await runtime.check()
    assert runtime.on() and not runtime.pending()


@pytest.mark.asyncio
async def test_a_probe_that_could_not_be_deleted_goes_next_time(monkeypatch, upstream_teams):
    install(monkeypatch)
    delete = litellm.delete_team.side_effect
    litellm.delete_team.side_effect = HTTPException(502, "LiteLLM is unavailable")
    await runtime.check()
    (probe,) = upstream_teams[0]
    litellm.delete_team.side_effect = delete
    runtime.recheck()
    await runtime.check()
    assert probe not in upstream_teams[0] and upstream_teams[0] == {}


@pytest.mark.asyncio
async def test_teams_with_people_hold_their_own_or_the_default_amounts(monkeypatch, upstream_teams):
    teams, _ = upstream_teams
    install(monkeypatch, root={"windows": {"morning": 50}}, leaf_a={"windows": {"morning": 15, "afternoon": "unlimited", "weekend": 5}})
    plain = {"budget_duration": "1d", "max_budget": 3}
    for team in ("root", "a", "b"):
        teams[team] = {"team_id": team, "max_budget": 80, "budget_duration": "30d", "budget_limits": [plain]}
    for name in ("Root", "LeafA", "LeafB"):
        await key_policy.finish_team(node(name))
        assert key_policy.finished(node(name), {"team_info": teams[node(name).team_id]})

    def limits(team):
        return {entry["budget_duration"]: entry["max_budget"] for entry in teams[team]["budget_limits"]}

    morning, afternoon, weekend = (settings.budget_windows.label(name) for name in ("morning", "afternoon", "weekend"))
    assert limits("a") == {"1d": 3, morning: 15, weekend: 5}
    assert limits("b") == {"1d": 3, morning: 40, afternoon: 20}
    assert limits("root") == {"1d": 3}  # LiteGate enforces a parent team's windows.
    assert {teams[team]["max_budget"] for team in teams} == {None}
    # Removing the setting removes only what LiteGate wrote.
    settings.budget_windows = None
    settings.organization_hierarchy = settings.organization_hierarchy.with_windows(False)
    await key_policy.finish_team(node("LeafA"))
    assert limits("a") == {"1d": 3}


@pytest.mark.asyncio
async def test_a_litellm_that_stops_keeping_windows_is_tested_again(monkeypatch, upstream_teams):
    teams, behavior = upstream_teams
    install(monkeypatch)
    await runtime.check()
    teams["a"] = {"team_id": "a", "max_budget": None, "budget_duration": None}
    behavior["drops_schedule"] = True
    with pytest.raises(HTTPException, match="did not keep the managed team's window budgets"):
        await key_policy.finish_team(node("LeafA"))
    assert runtime.pending()


def test_windows_never_touched_are_never_removed(monkeypatch):
    install(monkeypatch, supported=False)
    team = {"budget_limits": [{"budget_duration": "sched:UTC:mon:08:00-09:00", "max_budget": 1}]}
    assert runtime.team_changes(node("LeafA"), team) == {}


def test_changed_amounts_apply_now_but_a_changed_schedule_waits(monkeypatch):
    install(monkeypatch)
    changed = deepcopy(WINDOWS)
    changed["windows"]["morning"]["budget"] = 5
    install(monkeypatch, config=changed)
    assert runtime.budget(node("LeafB"), "morning") == (5, "default")
    changed["windows"]["morning"]["hours"] = "07:00-12:00"
    changed["windows"]["afternoon"]["hours"] = "12:00-18:00"
    install(monkeypatch, config=changed)
    assert runtime.schedule().windows["morning"].hours == "08:00-13:00"
    install(monkeypatch, config=changed, at=MORNING + timedelta(minutes=1))  # A restart keeps waiting.
    assert runtime.schedule().windows["morning"].hours == "08:00-13:00"
    monkeypatch.setattr(runtime, "clock", lambda: AFTERNOON)
    assert runtime.schedule().windows["morning"].hours == "07:00-12:00"
    assert window_store.load()["schedule"]["windows"]["morning"]["hours"] == "07:00-12:00"
