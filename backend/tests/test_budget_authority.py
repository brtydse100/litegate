"""HTTP budget authority: team budgets come only from configuration; owners set people's amounts."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import settings
from app.main import app
from app.models import CurrentUser
from app.organization import OrganizationHierarchy
from app.routers import budgets
from app.routers.api_actor import ApiActor, get_api_actor
from app.services import budget_enforcement, budget_store, organization_store


def actor(user_id, *, role="user", source="sso"):
    return ApiActor(CurrentUser(user_id=user_id, email=f"{user_id}@example.invalid", role=role, auth_source=source))


@pytest.fixture
def authority(monkeypatch):
    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {
                    "name": "Division",
                    "groups": [
                        {
                            "members": [
                                {"name": "Engineering", "litellmTeamId": "eng", "owners": ["manager"], "budget": {"groupTotal": 100}},
                                {"name": "Other", "litellmTeamId": "other", "budget": {"groupTotal": 100}},
                            ]
                        }
                    ],
                },
                {
                    "name": "Team",
                    "groups": [
                        {
                            "parent": "Engineering",
                            "members": [
                                {
                                    "name": "Apps",
                                    "litellmTeamId": "apps",
                                    "userIds": ["alice", "child-manager"],
                                    "owners": ["child-manager"],
                                    "budget": {"groupTotal": 40},
                                },
                                {"name": "Infra", "litellmTeamId": "infra", "userIds": ["bob", "manager"], "budget": {"groupTotal": 40}},
                            ],
                        }
                    ],
                },
            ]
        }
    )
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(budgets.native, "capabilities", AsyncMock(return_value={"supported": False, "version": None, "reasons": []}))
    for user in ("alice", "bob"):
        organization_store.remember(user, f"{user}@example.invalid", "explicit", [])
        budget_enforcement.mark_participant(user)
    context = SimpleNamespace(actor=actor("manager"), nodes={node.team_id: node for node in tree.nodes.values()})
    app.dependency_overrides[get_api_actor] = lambda: context.actor
    yield context
    app.dependency_overrides.pop(get_api_actor, None)


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def group_url(context, team):
    return f"/api/v1/organization/budgets/groups/{context.nodes[team].id}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "who",
    [actor("manager"), actor("child-manager"), actor("ordinary"), actor("key", role="admin", source="litellm_key"), actor("system", role="admin")],
)
async def test_nobody_changes_a_team_budget_in_the_portal(authority, who):
    """Team budgets come only from configuration (Helm values or config.yaml), also for system administrators."""
    authority.actor = who
    async with client() as http:
        for team in ("eng", "apps"):
            result = await http.patch(group_url(authority, team), json={"revision": 0, "amount": "50"})
            assert result.status_code == 404  # The endpoint is gone.
    assert budget_store.read()["revision"] == 0
    assert budget_store.read()["envelopes"] == {}


@pytest.mark.asyncio
async def test_owners_set_amounts_only_for_people_in_their_teams(authority):
    authority.actor = actor("child-manager")
    async with client() as http:
        member = await http.patch(group_url(authority, "apps") + "/users/alice", json={"revision": 0, "amount": "30"})
        assert member.status_code == 200
        view = {row["id"]: row for row in member.json()["groups"]}
        assert view[authority.nodes["apps"].id]["assigned"] == 40  # As configured.
        hidden = await http.patch(group_url(authority, "infra") + "/users/bob", json={"revision": 1, "amount": "20"})
        assert hidden.status_code == 404
    assert budget_store.read()["overrides"] == {"alice": 30_000_000}


@pytest.mark.asyncio
@pytest.mark.parametrize("role, source", [("user", "sso"), ("admin", "litellm_key")])
async def test_unqualified_users_and_key_identities_cannot_allocate(authority, role, source):
    authority.actor = actor("ordinary", role=role, source=source)
    async with client() as http:
        result = await http.patch(group_url(authority, "apps") + "/users/alice", json={"revision": 0, "amount": "30"})
    assert result.status_code == 403
    assert budget_store.read()["revision"] == 0


@pytest.mark.asyncio
async def test_an_owner_cannot_remove_their_own_lower_limit(authority, monkeypatch):
    data = settings.organization_hierarchy.model_dump(exclude_unset=True)
    data["levels"][1]["groups"][0]["members"][1]["budget"] = {"perUser": 50}
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(data))
    organization_store.remember("manager", "manager@example.invalid", "explicit", [])
    budget_enforcement.mark_participant("manager")
    budget_store.edit(0, lambda state: state["overrides"].update({"manager": 5_000_000}))
    own = group_url(authority, "infra") + "/users/manager"
    async with client() as http:
        for amount in (None, "6"):
            assert (await http.patch(own, json={"revision": 1, "amount": amount})).status_code == 403
        assert (await http.patch(own, json={"revision": 1, "amount": "4"})).status_code == 200
        authority.actor = actor("system", role="admin")
        assert (await http.patch(own, json={"revision": 2, "amount": None})).status_code == 200
