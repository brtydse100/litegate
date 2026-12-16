"""One working key per person: extra keys are blocked, never deleted, and still counted."""

import copy
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import audit, extra_keys, key_listing, key_rotation_freeze as freeze
from app.services import key_secrets, litellm, litellm_roles, local_users
from app.services import organization_store as store, person_keys

PAST, SOON = "2020-01-01T00:00:00Z", "2999-01-01T00:00:00Z"


class Proxy:
    """The parts of LiteLLM these rules read and write, with its stored keys."""

    def __init__(self):
        self.keys, self.roles, self.broken = {}, {}, set()

    def add(self, token, user="ann", **fields):
        record = {"token": token, "key_alias": token, "user_id": user, "team_id": None, "spend": 0.0, "blocked": None, "metadata": {}}
        record.update(last_active=None, expires=None, budget_reset_at=None)  # As LiteLLM 1.98 reports an unused key.
        self.keys[token] = {**record, "max_budget": None, "budget_duration": None, "created_by": user, **fields}

    def owned(self, user):
        return [copy.deepcopy(key) for key in self.keys.values() if key["user_id"] == user]

    def working(self, user="ann"):
        return [key["token"] for key in self.owned(user) if person_keys.usable(key)]

    async def get_user(self, user):
        info = {
            "user_id": user,
            "user_email": f"{user}@example.invalid",
            "user_role": self.roles.get(user, "internal_user_viewer"),
            "max_budget": None,
        }
        return {"user_info": info, "keys": self.owned(user)}

    async def list_keys(self, page=1, size=50, user_id=None, team_id=None):
        return {"keys": copy.deepcopy(list(self.keys.values())), "total": len(self.keys), "total_pages": 1}

    async def get_key_info(self, token):
        return copy.deepcopy(self.keys.get(token))

    async def update_key(self, token, changes):
        if token in self.broken:
            raise HTTPException(502, "LiteLLM returned 500")
        self.keys[token].update(copy.deepcopy(changes))

    async def delete_key(self, token):
        del self.keys[token]


@pytest.fixture
def proxy(monkeypatch):
    fake = Proxy()
    monkeypatch.setattr(extra_keys, "key_listing", key_listing)  # Off by default in tests.
    for name in ("get_user", "list_keys", "get_key_info", "update_key", "delete_key"):
        monkeypatch.setattr(litellm, name, getattr(fake, name))
    for user in ("ann", "ben"):
        store.remember(user, f"{user}@example.invalid", "sso", [])
    return fake


def events(action):
    return [event for event in audit.list_events() if event["action"] == action]


# Which key is kept


@pytest.mark.asyncio
async def test_the_key_litegate_made_is_kept_over_a_busier_self_made_one(proxy):
    proxy.add("official", key_alias="ann's key", created_by="default_user_id", last_active=PAST)
    proxy.add("laptop", last_active="2026-12-01T00:00:00Z", spend=90)
    await extra_keys.sweep()
    assert proxy.working() == ["official"] and set(proxy.keys) == {"official", "laptop"}
    (event,) = events("key.extra_blocked")
    assert event["target"] == "ann"
    assert event["details"] == {"key_alias": "laptop", "key_id": "laptop", "kept_key_alias": "ann's key", "blocked_again": False}


@pytest.mark.asyncio
async def test_a_self_made_key_cannot_pose_as_litegates_by_its_name(proxy):
    proxy.add("fake", key_alias="ann's key", created_by="ann", last_active=PAST)
    proxy.add("used", last_active="2026-12-01T00:00:00Z")
    await extra_keys.sweep()
    assert proxy.working() == ["used"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("other", "kept"),
    [({"created_by": "ann"}, "old"), ({"created_by": None}, "old"), ({"created_by": "default_user_id", "key_alias": "ann's key 2"}, "other")],
)
async def test_an_older_key_without_a_recorded_creator_counts_by_its_name(proxy, other, kept):
    proxy.add("old", key_alias="ann's key", created_by=None)
    proxy.add("other", last_active="2026-12-01T00:00:00Z", spend=9, **other)
    await extra_keys.sweep()
    assert proxy.working() == [kept]


@pytest.mark.asyncio
async def test_a_key_stored_by_litegate_is_kept_whatever_its_name(proxy, monkeypatch):
    monkeypatch.setattr(settings, "save_api_keys_in_db", True)
    token = key_secrets.key_hash("sk-synthetic")
    key_secrets.save("sk-synthetic", "ann")
    proxy.add(token, key_alias="renamed")
    proxy.add("used", last_active="2026-12-01T00:00:00Z", spend=5)
    await extra_keys.sweep()
    assert proxy.working() == [token]
    assert "sk-synthetic" not in str(audit.list_events())


@pytest.mark.parametrize(
    "better",
    [
        {"last_active": "2026-12-02T00:00:00Z", "spend": 0, "created_at": PAST},
        {"last_active": "2026-12-01T00:00:00Z", "spend": 3, "created_at": PAST},
        {"last_active": "2026-12-01T00:00:00+00:00", "spend": 2, "created_at": "2026-11-02T00:00:00Z"},
    ],
)
def test_otherwise_last_used_then_spend_then_newest(better):
    other = {"token": "z", "last_active": "2026-12-01T00:00:00Z", "spend": 2, "created_at": "2026-11-01T00:00:00Z"}
    keys = [other, {"token": "a", **better}]
    assert extra_keys.choose(keys, "ann", set())["token"] == "a"
    assert extra_keys.choose(keys[::-1], "ann", set())["token"] == "a"


# What is never treated as extra


@pytest.mark.asyncio
async def test_sessions_expired_and_blocked_keys_are_not_second_keys(proxy):
    proxy.add("mine")
    proxy.add("session", team_id="litellm-dashboard")
    proxy.add("expired", expires=PAST)
    proxy.add("blocked", blocked=True)
    before = copy.deepcopy(proxy.keys)
    await extra_keys.sweep()
    assert proxy.keys == before and not events("key.extra_blocked")
    assert "session" not in [key["token"] for key in await litellm.list_user_keys("ann")]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["proxy_admin", "proxy_admin_viewer", "team"])
async def test_litellm_administrators_keep_their_keys(proxy, role):
    proxy.roles["ann"] = role
    proxy.add("one")
    proxy.add("two")
    await extra_keys.sweep()
    assert len(proxy.working()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["email", "group", "local", "bootstrap"])
async def test_litegate_administrators_keep_their_keys(proxy, monkeypatch, way):
    user = "ann"
    if way == "email":
        monkeypatch.setattr(settings, "admin_emails", "ann@example.invalid")
    elif way == "group":
        monkeypatch.setattr(settings, "admin_groups", "Portal-Admins")
        store.remember("ann", "ann@example.invalid", "sso", ["portal-admins"])
    elif way == "local":
        user = local_users.create_user("root", "root@example.invalid", "synthetic-password-1", role="admin")["user_id"]
    else:
        user = "local:owner"
        monkeypatch.setattr(settings, "local_auth_username", "Owner")
        store.remember(user, "owner@local", "local", [])
    proxy.add("one", user)
    proxy.add("two", user)
    await extra_keys.sweep()
    assert len(proxy.working(user)) == 2


@pytest.mark.asyncio
async def test_a_possible_group_administrator_is_left_alone_until_their_sign_in(proxy, monkeypatch):
    monkeypatch.setattr(settings, "admin_groups", "portal-admins")
    store.remember("ann", "ann@example.invalid", "explicit", [])
    proxy.add("one")
    proxy.add("two")
    await extra_keys.sweep()
    await extra_keys.sweep()
    assert len(proxy.working()) == 2
    assert len(events("key.extra_unresolved")) == 1
    await extra_keys.at_sign_in("ann", await litellm.get_user("ann"), administrator=True)
    assert len(proxy.working()) == 2
    await extra_keys.at_sign_in("ann", await litellm.get_user("ann"), administrator=False)
    assert len(proxy.working()) == 1


@pytest.mark.asyncio
async def test_unmanaged_people_and_ownerless_keys_are_untouched(proxy):
    for user in ("stranger", None):
        proxy.add(f"{user}-1", user)
        proxy.add(f"{user}-2", user)
    before = copy.deepcopy(proxy.keys)
    await extra_keys.sweep()
    assert proxy.keys == before


@pytest.mark.asyncio
@pytest.mark.parametrize("leftover", [{"key_alias": "litegate-rotation-ab12"}, {"metadata": {"service_account_id": "ci"}}])
async def test_rotation_leftovers_and_service_accounts_are_reported_not_blocked(proxy, leftover):
    proxy.add("mine")
    proxy.add("other", **leftover)
    await extra_keys.sweep()
    assert len(proxy.working()) == 2
    assert events("key.extra_unresolved")[0]["outcome"] == "failure"


@pytest.mark.asyncio
async def test_a_running_rotation_is_never_disturbed(proxy, monkeypatch):
    monkeypatch.setattr(freeze, "active", {"ann"})
    proxy.add("old")
    proxy.add("replacement")
    await extra_keys.sweep()
    assert len(proxy.working()) == 2


# Failures, retries and an administrator's choice


@pytest.mark.asyncio
async def test_a_failed_block_affects_one_person_and_is_retried(proxy):
    for user in ("ann", "ben"):
        proxy.add(f"{user}-kept", user, spend=2)
        proxy.add(f"{user}-extra", user, spend=1)
    proxy.broken.add("ann-extra")
    await extra_keys.sweep()
    assert proxy.working("ben") == ["ben-kept"] and len(proxy.working("ann")) == 2
    assert events("key.extra_unresolved")[0]["target"] == "ann"
    proxy.broken.clear()
    await extra_keys.sweep()
    assert proxy.working("ann") == ["ann-kept"]


@pytest.mark.asyncio
async def test_an_unconfirmed_block_is_reported(proxy, monkeypatch):
    proxy.add("kept", spend=2)
    proxy.add("extra")
    monkeypatch.setattr(litellm, "update_key", AsyncMock())
    await extra_keys.sweep()
    assert not events("key.extra_blocked")
    assert "did not confirm" in events("key.extra_unresolved")[0]["details"]["reason"]


@pytest.mark.asyncio
async def test_an_unblocked_extra_stays_only_when_the_other_key_is_blocked(proxy):
    proxy.add("kept", spend=2)
    proxy.add("extra")
    await extra_keys.sweep()
    assert extra_keys.blocked_people() == [{"user_id": "ann", "keys": ["extra"]}]
    proxy.keys["extra"]["blocked"] = False
    await extra_keys.sweep()
    assert proxy.working() == ["kept"]
    assert events("key.extra_blocked")[0]["details"]["blocked_again"] is True
    # The administrator chooses the other key by blocking the kept one.
    proxy.keys["kept"]["blocked"], proxy.keys["extra"]["blocked"] = True, False
    await extra_keys.sweep()
    assert proxy.working() == ["extra"] and len(events("key.extra_blocked")) == 2


@pytest.mark.asyncio
async def test_large_installations_are_read_person_by_person(proxy, monkeypatch):
    monkeypatch.setattr(key_listing, "list_all_keys", AsyncMock(side_effect=HTTPException(409, "too many")))
    proxy.add("kept", spend=2)
    proxy.add("extra")
    await extra_keys.sweep()
    assert proxy.working() == ["kept"]


@pytest.mark.asyncio
async def test_an_outage_never_breaks_the_pass(proxy, monkeypatch):
    monkeypatch.setattr(key_listing, "list_all_keys", AsyncMock(side_effect=HTTPException(503, "down")))
    read = AsyncMock()
    monkeypatch.setattr(litellm, "get_user", read)
    await extra_keys.sweep()
    read.assert_not_awaited()


@pytest.mark.asyncio
async def test_without_a_hierarchy_the_background_pass_covers_roles_and_keys(proxy, monkeypatch):
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
    roles = AsyncMock()
    monkeypatch.setattr(litellm_roles, "restrict_known_users", roles)
    proxy.add("kept", spend=2)
    proxy.add("extra")
    extra_keys.start_people_pass()
    await extra_keys._background
    roles.assert_awaited_once()
    assert proxy.working() == ["kept"]


@pytest.mark.asyncio
async def test_a_person_without_a_known_email_may_be_an_administrator(proxy, monkeypatch):
    monkeypatch.setattr(settings, "admin_emails", "ann@example.invalid")
    get_user = litellm.get_user

    async def without_email(user_id):
        user = await get_user(user_id)
        user["user_info"]["user_email"] = None
        return user

    monkeypatch.setattr(litellm, "get_user", without_email)
    store.remember("ann", "", "explicit", [])
    proxy.add("one", spend=1)
    proxy.add("two", spend=2)
    await extra_keys.sweep()
    assert sorted(proxy.working()) == ["one", "two"]
    assert len(events("key.extra_unresolved")) == 1
