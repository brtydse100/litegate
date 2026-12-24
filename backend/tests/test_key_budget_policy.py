"""Key edits keep LiteLLM user budgets, and model choices stay admin-only."""

import httpx
import pytest
import pytest_asyncio

from app.main import app
from app.models import CurrentUser
from app.rate_limit import _key_ops
from app.routers.api_actor import ApiActor, get_api_actor
from app.services import litellm_client


@pytest_asyncio.fixture
async def upstream(monkeypatch):
    state = {
        "user_budget": 25,
        "member_budget": 30,
        "key_budget": 50,
        "fail_member": False,
        "ignore_user_clear": False,
        "ignore_member_clear": False,
        "ignore_key_update": False,
        "team_id": "devops",
        "owner": "alice",
        "calls": [],
    }

    def handler(request):
        import json

        path = request.url.path
        payload = json.loads(request.content) if request.content else {}
        state["calls"].append((request.method, path, payload))
        if path == "/key/info":
            if request.url.params.get("key") == "sk-replacement":
                return httpx.Response(200, json={"info": state["generated"]})
            return httpx.Response(
                200,
                json={
                    "info": {
                        "user_id": state["owner"],
                        "team_id": state["team_id"],
                        "spend": 20,
                        "budget_duration": "30d",
                        "max_budget": state["key_budget"],
                    }
                },
            )
        if path == "/key/update":
            if payload["key"] == "sk-replacement":
                if not state.get("ignore_replacement_budget"):
                    state["generated"].update(payload)
                return httpx.Response(200, json=payload)
            if not state["ignore_key_update"]:
                state["key_budget"] = payload.get("max_budget", state["key_budget"])
            return httpx.Response(200, json=payload)
        if path == "/key/generate":
            state["generated"] = {"token": "sk-replacement", **payload}
            return httpx.Response(200, json={"key": "sk-replacement"})
        if path == "/key/delete":
            state.setdefault("deleted", []).extend(payload["keys"])
            return httpx.Response(200, json={})
        if path == "/user/update":
            if not state["ignore_user_clear"]:
                state["user_budget"] = payload["max_budget"]
            return httpx.Response(200, json=payload)
        if path == "/user/info":
            return httpx.Response(
                200,
                json={
                    "user_info": {"max_budget": state["user_budget"]},
                    "keys": state.get("owner_keys", [{"token": "key-1", "max_budget": state["key_budget"], "budget_duration": "30d", "spend": 20}]),
                },
            )
        if path == "/team/member_update":
            if state["fail_member"]:
                return httpx.Response(400, json={"error": "unsupported"})
            if not state["ignore_member_clear"]:
                state["member_budget"] = payload["max_budget_in_team"]
            return httpx.Response(200, json=payload)
        if path == "/team/info":
            return httpx.Response(
                200,
                json={
                    "team_info": {"max_budget": 2000, **state.get("team_info", {})},
                    "team_memberships": state.get(
                        "memberships", [{"user_id": "alice", "litellm_budget_table": {"max_budget": state["member_budget"]}}]
                    ),
                },
            )
        if path == "/model/info":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"model_name": "model-b", "litellm_params": {"api_key": "must-not-leak"}},
                        {"model_name": "model-a"},
                        {"model_name": "model-b"},
                    ]
                },
            )
        raise AssertionError(f"Unexpected upstream request: {path}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(litellm_client, "_shared_client", client)
    _key_ops.clear()
    yield state
    await client.aclose()
    app.dependency_overrides.clear()


def actor(role):
    app.dependency_overrides[get_api_actor] = lambda: ApiActor(CurrentUser(user_id="admin", email="admin@example.com", role=role))


@pytest.mark.asyncio
async def test_normal_key_edits_preserve_external_user_budgets(upstream):
    actor("admin")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.patch("/api/v1/keys/bulk", json={"keys": ["key-1"], "settings": {"max_budget": 150}})
    assert response.json()["updated"] == 1
    assert upstream["user_budget"] == 25
    assert upstream["member_budget"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("role, status", [("admin", 200), ("user", 403)])
async def test_model_choices_are_admin_only_and_exclude_provider_secrets(upstream, role, status):
    actor(role)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/models")
    assert response.status_code == status
    if status == 200:
        assert response.json() == {"models": ["model-a", "model-b"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"keys": ["key-1"]}, {"keys": ["key-1"], "settings": {"max_budget": 150}, "use_key_budget_only": True}])
async def test_bulk_edits_need_settings_and_refuse_the_removed_budget_migration(upstream, body):
    actor("admin")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.patch("/api/v1/keys/bulk", json=body)
    assert response.status_code == 422
    assert upstream["calls"] == [] and upstream["user_budget"] == 25 and upstream["member_budget"] == 30
