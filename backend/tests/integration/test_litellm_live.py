"""Compatibility checks against a real LiteLLM proxy and PostgreSQL database."""

import asyncio
import os
from datetime import datetime
from uuid import uuid4

import pytest
import pytest_asyncio

from app.services import litellm
from app.organization import OrganizationHierarchy
from app.services import organization_client as organization
from app.config import settings
from app.services import organization_sync, organization_store
from app.services.litellm_client import client, headers


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LITELLM_INTEGRATION") != "1",
    reason="requires the opt-in LiteLLM integration stack",
)


@pytest.mark.asyncio
async def test_user_team_and_key_contracts_against_litellm():
    suffix = uuid4().hex[:12]
    user_id = f"litegate-integration-{suffix}"
    email = f"{user_id}@example.invalid"
    team_id = f"team-{suffix}"
    key = ""
    team_created = False

    try:
        created_user = await litellm.create_user(user_id, email)
        assert created_user.get("user_id") == user_id
        user = await litellm.get_user(user_id)
        assert user is not None
        assert user.get("user_id") == user_id

        created_team = await litellm.create_team(
            {
                "team_id": team_id,
                "team_alias": f"LiteGate integration {suffix}",
                "models": [],
                "max_budget": 10,
            }
        )
        team_created = True
        assert created_team.get("team_id") == team_id
        assert (await litellm.get_team(team_id) or {}).get("team_id") == team_id

        await litellm.add_team_member(team_id, user_id)
        assert team_id in await litellm.list_user_team_ids(user_id)

        generated = await litellm.generate_key(
            user_id,
            email,
            team_id,
            key_alias=f"integration-{suffix}",
        )
        key = generated["key"]
        info = await litellm.get_key_info(key)
        assert info is not None
        assert info.get("user_id") == user_id
        assert info.get("team_id") == team_id

        reset = await litellm.reset_key_spend(key)
        assert reset.get("spend") == 0
        assert reset.get("previous_spend") == 0

        await litellm.update_key(key, {"key_alias": f"updated-{suffix}", "blocked": True})
        updated = await litellm.get_key_info(key)
        assert updated is not None
        assert updated.get("key_alias") == f"updated-{suffix}"
        assert updated.get("blocked") is True

        listed = await litellm.list_keys(page=1, size=100, user_id=user_id)
        assert any(item.get("user_id") == user_id for item in listed["keys"])

        updated_team = await litellm.update_team(team_id, {"team_alias": f"Updated {suffix}"})
        assert updated_team.get("team_alias") == f"Updated {suffix}"
    finally:
        if key:
            await litellm.delete_key(key)
        if team_created and await litellm.get_team(team_id):
            await litellm.delete_team(team_id)


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("RUN_LITELLM_ORGANIZATION_INTEGRATION") != "1", reason="requires current LiteLLM member-budget contracts")
async def test_managed_allowance_updates_preserve_windows_and_rotation_carries_spend(monkeypatch, tmp_path):
    suffix = uuid4().hex[:12]
    user_id, team_id = f"organization-{suffix}", f"organization-team-{suffix}"
    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {
                    "name": "Group",
                    "groups": [{"members": [{"name": "Engineering", "litellmTeamId": team_id, "budget": {"groupTotal": 5000, "duration": "30d"}}]}],
                },
                {
                    "name": "Squad",
                    "groups": [
                        {
                            "parent": "Engineering",
                            "members": [
                                {"name": "Platform", "litellmTeamId": f"{team_id}-platform", "userIds": [user_id], "budget": {"perUser": 50}}
                            ],
                        }
                    ],
                },
            ]
        }
    )
    # perUser applies only to the group that sets it: Platform, not Engineering.
    platform = tree.levels[1].groups[0].members[0]
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "integration-organization.db"))
    from app.services import local_users

    local_users.init_db()
    leaf = tree.resolve(user_id, [])
    keys = []
    try:
        await litellm.create_user(user_id, f"{user_id}@example.invalid")
        await organization_sync.remember(user_id, "", "explicit", [])
        generated = await organization_sync.generate_key(user_id, "", team_id)
        keys.append(generated["key"])
        first = await litellm.get_key_info(keys[0])
        assert first["team_id"] == leaf.team_id
        assert first["max_budget"] == 50
        assert first["budget_duration"] == "30d"
        assert first["budget_reset_at"]
        assert (await organization.team_info(leaf.team_id))["team_info"]["max_budget"] is None
        assert await litellm.get_team(team_id) is None  # Nobody is in the parent itself.
        await litellm.update_key(keys[0], {"spend": 12})
        platform.budget.perUser = 100
        tree = OrganizationHierarchy.model_validate(tree.model_dump(exclude_unset=True))
        monkeypatch.setattr(settings, "organization_hierarchy", tree)
        await organization_sync.synchronize_user(user_id)
        changed = await litellm.get_key_info(keys[0])
        assert changed["max_budget"] == 100
        assert changed["spend"] == 12
        assert changed["budget_reset_at"] == first["budget_reset_at"]
        controls = {"blocked": True, "models": ["litegate-integration-mock"], "rpm_limit": 12, "tpm_limit": 1000, "max_parallel_requests": 2}
        await litellm.update_key(keys[0], {**controls, "duration": "1h"})
        expiration = (await litellm.get_key_info(keys[0]))["expires"]
        replacement = await organization_sync.rotate_key(user_id, "", team_id, key_alias=f"rotated-{suffix}")
        keys.append(replacement["key"])
        rotated = await litellm.get_key_info(replacement["key"])
        assert rotated["team_id"] == leaf.team_id
        assert rotated["max_budget"] == 100
        assert rotated["spend"] == 12
        assert {field: rotated.get(field) for field in controls} == controls
        assert 0 <= (datetime.fromisoformat(expiration) - datetime.fromisoformat(rotated["expires"])).total_seconds() <= 60
        keys.pop(0)
        replacement = await organization_sync.rotate_key(user_id, "", team_id, key_alias=f"rotated-{suffix}")
        keys[:] = [replacement["key"]]
        assert (await litellm.get_key_info(keys[0]))["spend"] == 12
        await litellm.update_team(leaf.team_id, {"team_member_budget": 50, "team_member_rpm_limit": 120})
        # A settled member skips the sign-in pass; the full pass repairs upstream drift.
        await organization_sync._synchronize_user(user_id)
        default = (await organization.team_info(leaf.team_id))["team_info"]["team_member_budget_table"]
        assert default["max_budget"] is None
        assert default["rpm_limit"] == 120
        tree.levels[1].groups[0].members[0].budget.perUser = None
        monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(tree.model_dump(exclude_unset=True)))
        await organization_sync.synchronize_user(user_id)
        # Without a per-user limit, Engineering's groupTotal still caps every key below it.
        assert (await litellm.get_key_info(keys[0]))["max_budget"] == 5000
        info = await organization.team_info(leaf.team_id)
        assert organization.member_budget(info, user_id)["per_user"] is None
        assert organization_store.get(user_id)["team_id"] == leaf.team_id
    finally:
        for key in keys:
            await litellm.delete_key(key)
        for node in reversed(list(tree.nodes.values())):
            if await litellm.get_team(node.team_id):
                await litellm.delete_team(node.team_id)


class ReadableIds:
    """A pinned root with two leaves, and one person whose key and limits are in the first leaf's earlier team."""

    controls = {
        "models": ["litegate-integration-mock"],
        "rpm_limit": 12,
        "tpm_limit": 1000,
        "model_aliases": {"fast": "litegate-integration-mock"},
        "object_permission": {"vector_stores": ["synthetic"]},
        "team_member_rpm_limit": 9,
        "soft_budget": 50,
    }

    def __init__(self, monkeypatch):
        self.monkeypatch, self.suffix, self.keys, self.created = monkeypatch, uuid4().hex[:12], [], []
        self.user, self.other, self.stranger = (f"readable-{name}-{self.suffix}" for name in ("user", "other", "stranger"))
        self.first, self.second, self.root = f"Leaf Team {self.suffix}", f"Second_{self.suffix}", f"readable-root-{self.suffix}"
        self.use(self.first, [self.user], [])
        self.leaf = self.node(self.first)
        self.old = f"litegate-org-{self.leaf.id}"

    def use(self, first: str, people: list, second_people: list) -> None:
        members = [{"name": first, "userIds": people}, {"name": self.second, "userIds": second_people}]
        levels = [
            {"name": "Group", "groups": [{"members": [{"name": "Readable", "litellmTeamId": self.root}]}]},
            {"name": "Squad", "groups": [{"parent": "Readable", "members": members}]},
        ]
        tree = OrganizationHierarchy.model_validate({"levels": levels})
        self.created += [node.team_id for node in tree.nodes.values()]
        self.monkeypatch.setattr(settings, "organization_hierarchy", tree)

    def node(self, name: str):
        return next(node for node in settings.organization_hierarchy.nodes.values() if node.member.name == name)

    async def add_user(self, user_id: str) -> None:
        await litellm.create_user(user_id, f"{user_id}@example.invalid")

    async def settings_of(self, team_id: str) -> dict:
        from app.services import organization_teams

        return organization_teams.read_settings(await organization.team_info(team_id), team_id)

    async def start(self) -> dict:
        """The person's key and limits as an earlier version left them; returns that team's settings."""
        self.created.append(self.old)
        for user_id in (self.user, self.other, self.stranger):
            await self.add_user(user_id)
        await litellm.create_team({"team_id": self.old, "team_alias": self.first, "metadata": {"litegate_creation": "earlier"}, **self.controls})
        await litellm.add_team_member(self.old, self.user)
        limits = {"max_budget_in_team": None, "tpm_limit": 77, "allowed_models": ["litegate-integration-mock"]}
        await organization.request("POST", "/team/member_update", payload={"team_id": self.old, "user_id": self.user, **limits})
        self.keys.append((await litellm.generate_key(self.user, "", self.old, initial_spend=3))["key"])
        before = await self.settings_of(self.old)
        assert self.controls.items() <= before.items()
        return before

    async def clean(self) -> None:
        for key in self.keys:
            await organization.request("POST", "/key/delete", payload={"keys": [key]})
        for team in dict.fromkeys(self.created):
            if await litellm.get_team(team):
                await litellm.delete_team(team)
        payload = {"user_ids": [self.user, self.other, self.stranger]}
        async with client() as pooled:  # LiteLLM answers with a bare count.
            (await pooled.post(f"{settings.litellm_url}/user/delete", json=payload, headers=headers())).raise_for_status()


@pytest_asyncio.fixture
async def readable(monkeypatch, tmp_path):
    if os.environ.get("RUN_LITELLM_ORGANIZATION_INTEGRATION") != "1":
        pytest.skip("requires current LiteLLM member-budget contracts")
    from app.services import local_users

    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "readable.db"))
    local_users.init_db()
    stack = ReadableIds(monkeypatch)
    try:
        yield stack
    finally:
        await stack.clean()


@pytest.mark.asyncio
async def test_earlier_team_moves_to_its_readable_id_with_every_setting(readable):
    from app.services import organization_bindings

    before, team = await readable.start(), readable.leaf.team_id
    assert team == f"litegate-readable-leaf-team-{readable.suffix}"
    await organization_sync.remember(readable.user, "", "explicit", [])
    info = await litellm.get_key_info(readable.keys[0])
    assert info["team_id"] == team and info["spend"] == 3
    assert await readable.settings_of(team) == before
    limits = organization.membership(await organization.team_info(team), readable.user)["litellm_budget_table"]
    assert (limits["tpm_limit"], limits["allowed_models"]) == (77, ["litegate-integration-mock"])
    assert await organization_sync.reconciliation_attempt() is True
    assert await litellm.get_team(readable.old) is None and await litellm.get_team(team)
    assert organization_store.get(readable.user)["sync_error"] is None and organization_bindings.issues() == []


@pytest.mark.asyncio
async def test_empty_group_team_is_deleted_and_returns_with_its_settings(readable):
    before, team = await readable.start(), readable.leaf.team_id
    await organization_sync.remember(readable.user, "", "explicit", [])
    readable.use(readable.first, [], [readable.user])
    await organization_sync.remember(readable.user, "", "explicit", [])
    assert await organization_sync.reconciliation_attempt() is True
    assert await litellm.get_team(team) is None
    info = await litellm.get_key_info(readable.keys[0])
    assert info["team_id"] == readable.node(readable.second).team_id and info["spend"] == 3
    readable.use(readable.first, [readable.other], [readable.user])
    await organization_sync.remember(readable.other, "", "explicit", [])
    assert await readable.settings_of(team) == before
    assert organization.membership(await organization.team_info(team), readable.other)


@pytest.mark.asyncio
async def test_a_team_with_an_unknown_member_or_key_is_kept_and_explained(readable):
    from app.services import organization_bindings

    async def error() -> str | None:
        assert await organization_sync.reconciliation_attempt() is True
        return next((issue["error"] for issue in organization_bindings.issues() if issue["team_id"] == readable.old), None)

    await readable.start()
    await litellm.add_team_member(readable.old, readable.stranger)
    await organization_sync.remember(readable.user, "", "explicit", [])
    shown = await error()
    assert readable.stranger in shown and "default_user_id" not in shown
    await litellm.remove_team_member(readable.old, readable.stranger)
    for options in ({"blocked": True}, {"duration": "1s"}, {"user_id": readable.stranger}):  # The first two have no owner.
        generated = await organization.request("POST", "/key/generate", payload={"team_id": readable.old, **options})
        readable.keys.append(generated["key"])
        await asyncio.sleep(2 if "duration" in options else 0)
        assert "keys LiteGate does not know" in await error()
        assert await litellm.get_team(readable.old)
        await organization.request("POST", "/key/delete", payload={"keys": [readable.keys.pop()]})
    assert await error() is None and await litellm.get_team(readable.old) is None


@pytest.mark.asyncio
async def test_a_group_that_gets_another_groups_id_does_not_inherit_its_people_or_settings(readable):
    from app.services import organization_retirement

    before, team = await readable.start(), readable.leaf.team_id
    await organization_sync.remember(readable.user, "", "explicit", [])
    renamed = readable.first.replace(" ", "-")
    readable.use(renamed, [readable.user], [])
    assert readable.node(renamed).team_id == team
    assert await organization_sync.reconciliation_attempt() is True
    assert await readable.settings_of(team) == before and organization_store.get(readable.user)["sync_error"] is None

    readable.use(readable.first, [readable.other], [readable.user])
    organization_store.remember(readable.other, "", "explicit", [])
    for _ in range(2):
        assert await organization_sync.reconciliation_attempt() is True
    info = await organization.team_info(team)
    people = organization_retirement.member_ids(info)  # Without limits, a person is only in the roster.
    assert readable.other in people and readable.user not in people
    assert "models" not in await readable.settings_of(team)
