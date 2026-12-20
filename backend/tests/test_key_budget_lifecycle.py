"""Key caps survive regeneration only for the verified owner."""

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import key_budgets, litellm, organization_store


@pytest.mark.asyncio
@pytest.mark.parametrize("mapped", [False, True])
async def test_managed_team_fallback_does_not_exempt_an_unmapped_owner(monkeypatch, mapped):
    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {"name": "Team", "groups": [{"members": [{"name": "Platform", "litellmTeamId": "platform", "userIds": ["alice"] if mapped else []}]}]}
            ]
        }
    )
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(organization_store, "get", lambda _: None)
    info = {"user_id": "alice", "team_id": "platform", "max_budget": 100, "budget_duration": "30d"}
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(return_value=info))
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_key", update)
    await key_budgets.preserve_rotation_budget("alice", [{"max_budget": 100, "budget_duration": "30d"}], "replacement")
    assert update.await_count == (0 if mapped else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_read", [0, 1])
async def test_rotation_verifies_expected_owner_before_and_after_budget_update(monkeypatch, wrong_read):
    correct = {"user_id": "alice", "max_budget": 100, "budget_duration": "30d"}
    values = [dict(correct), dict(correct)]
    values[wrong_read]["user_id"] = "other"
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(side_effect=values))
    monkeypatch.setattr(organization_store, "get", lambda _: None)
    monkeypatch.setattr(litellm, "update_key", AsyncMock())
    with pytest.raises(HTTPException) as error:
        await key_budgets.preserve_rotation_budget("alice", [{"max_budget": 100, "budget_duration": "30d"}], "replacement")
    assert getattr(error.value, "status_code", None) == 502
