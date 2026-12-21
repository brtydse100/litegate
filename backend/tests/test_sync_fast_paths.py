"""Background passes skip members already in sync, and sign-ins wait briefly for budget passes."""

from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, organization_reconcile
from app.services import organization_client as upstream
from app.services import organization_store as store
from app.services import organization_sync as sync
from tests.test_organization_config import example


TEAM = {
    "team_info": {"max_budget": None, "budget_duration": "30d", "members_with_roles": [{"user_id": "ann"}]},
    "team_memberships": [],
}
USERS = {"ann": {"user_id": "ann", "max_budget": None}}


@pytest.fixture
def member(monkeypatch, unenforced_budgets):
    tree = OrganizationHierarchy.model_validate(example())
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    node = tree.resolve("ann", ["squad1"])
    store.remember("ann", "ann@example.com", "sso", ["squad1"])
    store.synced("ann", node.team_id, sync.policy(node))
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=TEAM))
    monkeypatch.setattr(
        litellm, "list_user_keys", AsyncMock(return_value=[{"token": "k", "team_id": node.team_id, "max_budget": 100, "budget_duration": "30d"}])
    )
    full = AsyncMock(return_value=node)
    monkeypatch.setattr(sync, "sync_identity", full)
    return node, full


@pytest.mark.asyncio
async def test_settled_member_with_matching_keys_is_not_rewritten(member):
    node, full = member
    await organization_reconcile._reconcile_group(node.id, ["ann"], USERS)
    full.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", ["key", "membership", "policy"])
async def test_any_drift_takes_the_full_synchronization(monkeypatch, member, drift):
    node, full = member
    if drift == "key":
        monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[{"token": "k", "team_id": "elsewhere"}]))
    elif drift == "membership":
        monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_memberships": []}))
    else:
        store.synced("ann", node.team_id, {"node_id": node.id, "per_user": 1, "duration": None})
    await organization_reconcile._reconcile_group(node.id, ["ann"], USERS)
    full.assert_awaited_once()
