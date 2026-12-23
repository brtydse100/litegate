"""Budget windows against a real LiteLLM, through LiteGate's own synchronization.

Scheduled team budgets (BerriAI/litellm#56337) are detected the way LiteGate
does at startup, so each test runs only where it applies.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from app.budget_windows import BudgetWindows
from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import budget_enforcement, budget_store, litellm, litellm_snapshot, organization_client as upstream
from app.services import organization_reconcile, organization_store, organization_sync as sync, window_runtime as runtime
from app.services.litellm_client import headers

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LITELLM_INTEGRATION") != "1", reason="requires the opt-in LiteLLM integration stack")


class Organization:
    """Root with teams A (ann, ben) and B (cat); the open window is ``now``."""

    def __init__(self, monkeypatch):
        self.patch, self.suffix, self.keys = monkeypatch, uuid4().hex[:10], {}
        self.users = {name: f"{name}-{self.suffix}" for name in ("ann", "ben", "cat")}
        self.moment = datetime.now(timezone.utc)

    def team(self, name):
        return f"win-{name}-{self.suffix}"

    def configure(self, default=5, enabled=True, **budgets):
        def member(name, people=()):
            return {"name": name, "litellmTeamId": self.team(name), "userIds": [self.users[p] for p in people], "budget": budgets.get(name, {})}

        leaves = [member("A", ("ann", "ben")), member("B", ("cat",))]
        levels = [
            {"name": "Division", "groups": [{"members": [member("Root")]}]},
            {"name": "Team", "groups": [{"parent": "Root", "members": leaves}]},
        ]
        start = self.moment.replace(minute=0) - timedelta(hours=1)
        hours = [(start + timedelta(hours=offset)).strftime("%H:%M") for offset in (0, 4, 8)]
        windows = {"now": {"hours": f"{hours[0]}-{hours[1]}", "budget": default}, "later": {"hours": f"{hours[1]}-{hours[2]}", "budget": 1}}
        self.patch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate({"levels": levels}))
        self.patch.setattr(settings, "budget_windows", BudgetWindows.model_validate({"timezone": "UTC", "windows": windows}) if enabled else None)
        runtime.load()

    async def reconcile(self):
        litellm_snapshot.clear()
        await runtime.check()
        await organization_reconcile.reconcile()

    async def add_people(self):
        for name, user in self.users.items():
            await upstream.request("POST", "/user/new", payload={"user_id": user, "auto_create_key": False})
            organization_store.remember(user, "", "explicit", [])
            self.keys[name] = (await sync.generate_key(user, "", None))["key"]

    async def infer(self, name):
        async with httpx.AsyncClient(base_url=settings.litellm_url, timeout=30) as client:
            body = {"model": "litegate-integration-mock", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 10}
            response = await client.post("/chat/completions", headers={"Authorization": f"Bearer {self.keys[name]}"}, json=body)
        assert response.status_code == 200 or "budget" in response.text.lower(), response.text
        return response.status_code == 200

    async def cap(self, name):
        info = await litellm.get_key_info(self.keys[name])
        assert info["budget_duration"] is None or not runtime.on()
        return info["max_budget"]

    async def limits(self, name):
        info = (await upstream.team_info(self.team(name)))["team_info"]
        return {entry["budget_duration"]: entry["max_budget"] for entry in info.get("budget_limits") or []}

    async def clean_up(self):
        for key in self.keys.values():
            await litellm.delete_key(key)
        for name in ("Root", "A", "B"):
            if await litellm.get_team(self.team(name)):
                await litellm.delete_team(self.team(name))
        async with httpx.AsyncClient(base_url=settings.litellm_url, headers=headers(), timeout=30) as client:
            await client.post("/user/delete", json={"user_ids": list(self.users.values())})


@pytest.fixture
async def organization(monkeypatch):
    from app.services import extra_keys

    for name, value in {"_spent": {}, "_primed": True, "_snapshot": None, "_marked": set()}.items():
        monkeypatch.setattr(budget_enforcement, name, value)

    async def nothing():
        return None

    monkeypatch.setattr(extra_keys, "sweep", nothing)
    result = Organization(monkeypatch)
    yield result
    await result.clean_up()
    listed = await litellm_snapshot.load_teams()
    assert not [team for team in listed if team.startswith("litegate-window-probe-")]


async def supported(organization) -> bool:
    organization.configure()
    await runtime.check()
    assert not runtime.pending(), "LiteLLM did not answer the feature test"
    return runtime.on()


@pytest.mark.asyncio
async def test_windows_replace_the_other_budgets_and_litellm_enforces_each_team(organization):
    if not await supported(organization):
        pytest.skip("this LiteLLM has no scheduled team budgets")
    organization.configure(default=0, A={"groupTotal": 0, "perUser": 0, "duration": "30d", "windows": {"now": 3, "later": "unlimited"}})
    await organization.reconcile()
    await organization.add_people()
    await organization.reconcile()
    now, later = (settings.budget_windows.label(name) for name in ("now", "later"))
    assert await organization.limits("A") == {now: 3}
    assert await organization.limits("B") == {now: 0, later: 1}
    assert [await organization.cap(name) for name in ("ann", "ben", "cat")] == [None, None, None]
    assert await organization.infer("ann")
    assert not await organization.infer("cat")
    # A changed amount applies to the open window at once.
    organization.configure(default=2)
    await organization.reconcile()
    assert (await organization.limits("B"))[now] == 2
    for _ in range(20):
        if await organization.infer("cat"):
            break
        await asyncio.sleep(1)
    else:
        pytest.fail("the raised window budget did not apply")
    # Turning windows off removes them and restores the configured budgets.
    organization.configure(enabled=False, A={"groupTotal": 8, "duration": "30d"})
    await organization.reconcile()
    assert (await organization.limits("A"), await organization.limits("B")) == ({}, {})
    assert (await organization.cap("ann"), await organization.cap("cat")) == (4, None)


@pytest.mark.asyncio
async def test_parent_windows_are_key_caps(organization):
    if not await supported(organization):
        pytest.skip("this LiteLLM has no scheduled team budgets")
    organization.configure(default=5, Root={"windows": {"now": 6}})
    await organization.reconcile()
    await organization.add_people()
    await organization.reconcile()
    assert [await organization.cap(name) for name in ("ann", "ben", "cat")] == [6, 6, 6]
    await litellm.update_key(organization.keys["ann"], {"spend": 5})
    await organization.reconcile()
    assert [await organization.cap(name) for name in ("ann", "ben", "cat")] == [6, 1, 1]


@pytest.mark.asyncio
async def test_a_split_blocks_a_person_and_the_next_window_starts_fresh(organization, monkeypatch):
    if not await supported(organization):
        pytest.skip("this LiteLLM has no scheduled team budgets")
    organization.configure(default=5)
    await organization.reconcile()
    await organization.add_people()
    leaf = next(node for node in settings.organization_hierarchy.nodes.values() if node.member.name == "A")
    split = {"default": {organization.users["ann"]: 40.0}, "windows": {}}
    budget_store.edit(budget_store.read()["revision"], lambda state: state.update(splits={leaf.id: split}))
    await organization.reconcile()
    assert [await organization.cap(name) for name in ("ann", "ben", "cat")] == [2, 2.5, None]
    await litellm.update_key(organization.keys["ann"], {"spend": 2})
    await organization.reconcile()
    assert await organization.cap("ann") == 2
    assert not await organization.infer("ann")
    # The next window, with a dollar for the whole team.
    monkeypatch.setattr(runtime, "clock", lambda: organization.moment + timedelta(hours=4))
    await organization.reconcile()
    assert [await organization.cap(name) for name in ("ann", "ben", "cat")] == [2.4, 0.5, None]


@pytest.mark.asyncio
async def test_a_litellm_without_scheduled_budgets_ignores_the_windows(organization):
    if await supported(organization):
        pytest.skip("this LiteLLM supports scheduled team budgets")
    organization.configure(A={"groupTotal": 8, "duration": "30d", "windows": {"now": 1}}, B={"perUser": 3})
    await organization.reconcile()
    await organization.add_people()
    await organization.reconcile()
    assert [await organization.cap(name) for name in ("ann", "ben", "cat")] == [4, 4, 3]
    assert (await organization.limits("A"), await organization.limits("B")) == ({}, {})
    assert await organization.infer("ann")
