"""Scheduled budget windows against a real LiteLLM: native budgets where supported, else LiteGate's caps.

Native support (BerriAI/litellm#56337) is detected the way LiteGate does at
startup; each test runs only in the mode the LiteLLM under test supports.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from app.budget_windows import BudgetWindows
from app.config import settings
from app.services import litellm, organization_client as upstream, team_budget_windows as windows, team_window_native as native
from app.services.team_window_state import STATE

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LITELLM_INTEGRATION") != "1",
    reason="requires the opt-in LiteLLM integration stack",
)


@pytest.fixture
def schedule(monkeypatch):
    """An open window from the current UTC hour for two hours, and a later unlimited one."""
    hour = datetime.now(timezone.utc).hour
    config = BudgetWindows.model_validate(
        {
            "timezone": "UTC",
            "windows": [
                {"id": "now", "start": f"{hour:02d}:00", "end": f"{(hour + 2) % 24:02d}:00", "default_team_budget": 0},
                {"id": "later", "start": f"{(hour + 6) % 24:02d}:00", "end": f"{(hour + 7) % 24:02d}:00"},
            ],
        }
    )
    monkeypatch.setattr(settings, "team_budget_windows", config)
    monkeypatch.setattr(native, "_native", None)
    return config


async def _mode() -> bool:
    detected = await native.detect()
    assert detected is not None, "LiteLLM did not answer the scheduled budget probe"
    return detected


async def _infer(key: str) -> httpx.Response:
    async with httpx.AsyncClient(base_url=settings.litellm_url, timeout=30) as client:
        return await client.post(
            "/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "litegate-integration-mock", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 10},
        )


@pytest.mark.asyncio
async def test_native_scheduled_budgets_enforce_and_report_the_open_window(schedule):
    if not await _mode():
        pytest.skip("this LiteLLM has no scheduled team budgets")
    team, key = f"native-window-{uuid4().hex[:12]}", ""
    try:
        await litellm.create_team(await windows.apply(None, {"team_id": team}, None))
        record = (await upstream.request("GET", "/team/info", params={"team_id": team}))["team_info"]
        label = schedule.label(schedule.windows[0])
        (entry,) = [entry for entry in record["budget_limits"] if entry.get("schedule")]
        # Only the capped window becomes an entry, under LiteLLM's derived label.
        assert (entry["budget_duration"], entry["max_budget"]) == (label, 0)
        assert record["max_budget"] is None and record["metadata"][STATE] == native.NATIVE
        assert native.plan({**record, "team_id": team}, datetime.now(timezone.utc)) == {}
        key = (await upstream.request("POST", "/key/generate", payload={"team_id": team}))["key"]
        denied = await _infer(key)
        assert denied.status_code in (400, 422, 429) and "budget" in denied.text.lower()
        # Raising the open window's cap lets the team spend, and LiteLLM counts the period's spend.
        async with windows.team_lock(team):
            await litellm.update_team(team, await windows.apply(team, {}, {"now": 100}))
        assert (await _infer(key)).status_code == 200
        for _ in range(20):
            usage = await windows.usage(team)
            if usage["windows"][0]["current_spend"]:
                break
            await asyncio.sleep(1)
        now, later = usage["windows"]
        assert now["active"] is True and now["max_budget"] == 100 and now["current_spend"] > 0
        assert later["active"] is False and later["max_budget"] is None
    finally:
        if key:
            await upstream.request("POST", "/key/delete", payload={"keys": [key]})
        await upstream.request("POST", "/team/delete", payload={"team_ids": [team]})


@pytest.mark.asyncio
async def test_without_native_support_litegate_moves_the_team_budget(schedule):
    if await _mode():
        pytest.skip("this LiteLLM enforces scheduled team budgets natively")
    team = f"litegate-window-{uuid4().hex[:12]}"
    try:
        created = await litellm.create_team(await windows.apply(None, {"team_id": team}, {"now": 5}))
        record = (await upstream.request("GET", "/team/info", params={"team_id": team}))["team_info"]
        assert record["max_budget"] == 5 and record["metadata"][STATE]["window"] == "now"
        assert not [entry for entry in record.get("budget_limits") or [] if entry.get("schedule")]
        assert created.get("team_id") == team
        # The window LiteGate counts stays with LiteGate until it closes.
        assert native.plan({**record, "team_id": team}, datetime.now(timezone.utc) + timedelta(minutes=1)) == {}
    finally:
        await upstream.request("POST", "/team/delete", payload={"team_ids": [team]})
