"""Key caps while budget windows are on: parent teams' windows and people's splits."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.models import CurrentUser
from app.routers import budgets
from app.routers.api_actor import ApiActor
from app.services import (
    budget_enforcement as enforcement,
    budget_store,
    organization_access,
    organization_personal,
    organization_reports as reports,
    organization_store as store,
)
from app.services import organization_sync as sync, window_runtime as runtime, window_usage
from tests.window_org import AFTERNOON, EVENING, MORNING, TUESDAY, install, node


def caps(**spend) -> tuple:
    for user, value in spend.items():
        enforcement.observe_spend(user, value)
    enforcement.refresh()
    return tuple(sync.resolve_identity(store.get(user)).per_user for user in ("ann", "ben", "cat"))


def at(monkeypatch, moment):
    monkeypatch.setattr(runtime, "clock", lambda: moment)


def save_split(split):
    budget_store.edit(budget_store.read()["revision"], lambda state: state.update(splits={node("LeafA").id: split}))


def test_nobody_has_a_personal_limit_without_a_split_or_parent_budget(monkeypatch):
    install(monkeypatch, leaf_a={"groupTotal": 10, "perUser": 1})
    assert caps(ann=30) == (None, None, None)


def test_a_parent_window_stops_everyone_below_it(monkeypatch):
    install(monkeypatch, root={"windows": {"morning": 50}})
    assert caps(ann=100, ben=0, cat=7) == (150, 50, 57)  # Earlier spend does not count.
    assert caps(ann=130) == (150, 20, 27)
    assert caps(cat=27) == (130, 0, 27)
    at(monkeypatch, AFTERNOON)
    assert caps() == (None, None, None)
    at(monkeypatch, TUESDAY)
    assert caps(ann=130, ben=0, cat=27) == (180, 50, 77)


def test_splits_cap_people_per_window_and_start_fresh_each_time(monkeypatch):
    install(monkeypatch)
    save_split({"default": {"ann": 75.0}, "windows": {"afternoon": {}}})
    # ann 75% of 40; ben has no share of his own, so an equal one. LeafB has no split.
    assert caps(ann=5, ben=0) == (35, 20, None)
    assert caps(ann=35) == (35, 20, None)
    at(monkeypatch, AFTERNOON)
    assert caps(ann=35, ben=0) == (45, 10, None)
    at(monkeypatch, EVENING)
    assert caps() == (None, None, None)


def test_a_restart_never_refills_a_window(monkeypatch):
    install(monkeypatch)
    save_split({"default": {}, "windows": {}})
    assert caps(ann=5, ben=0) == (25, 20, None)
    assert caps(ann=20) == (25, 20, None)
    install(monkeypatch, at=MORNING + timedelta(hours=1))
    assert window_usage.floors(runtime.occurrence_key())[0]["ann"] == 15_000_000
    assert caps(ann=22) == (25, 20, None)


def test_a_smaller_total_gives_no_spend_back(monkeypatch):
    install(monkeypatch)
    save_split({"default": {}, "windows": {}})
    caps(ann=0, ben=0)
    assert caps(ann=15)[0] == 20
    assert caps(ann=5)[0] == 10  # An extra key with 10 of spend was deleted: 5 left.


@pytest.fixture
def actor(monkeypatch):
    install(monkeypatch, leaf_a={"windows": {"afternoon": "unlimited"}})
    monkeypatch.setattr(sync, "request_reconciliation", lambda: None)
    monkeypatch.setattr(budgets.native, "capabilities", AsyncMock(return_value={}))
    monkeypatch.setattr(budgets, "record_audit", AsyncMock())

    def sign_in(user, admin=False):
        scope = organization_access.GLOBAL_SCOPE if admin else organization_access.OrganizationScope(roots=(node("LeafA").id,))
        monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=scope))
        return ApiActor(CurrentUser(user_id=user, email=f"{user}@example.invalid", role="user", auth_source="sso"))

    return sign_in


def edit(unit="percent", window=None, **shares):
    return budgets.SplitEdit(revision=budget_store.read()["revision"], unit=unit, window=window, shares=shares)


def group(view, name="LeafA"):
    return next(item for item in view["groups"] if item["name"] == name)


def shares(view) -> dict:
    return {user["user_id"]: user["windows"] for user in group(view)["users"]}


@pytest.mark.asyncio
async def test_the_view_shows_the_schedule_amounts_and_spend(actor):
    caps(ann=0, ben=0)
    caps(ann=3)
    view = await budgets.budget_view(actor("root", admin=True))
    assert (view["windows"]["open"], view["windows"]["until"]) == ("morning", "2026-12-21T13:00:00+00:00")
    assert [item["name"] for item in view["windows"]["items"]] == ["morning", "afternoon", "weekend"]
    leaf = group(view)
    assert [(item["name"], item["budget"], item["source"]) for item in leaf["windows"]] == [
        ("morning", 40, "default"),
        ("afternoon", None, "own"),
        ("weekend", None, "default"),
    ]
    assert (leaf["split"], leaf["used"]) == (None, 3)
    assert shares(view)["ann"] == {"morning": None, "afternoon": None, "weekend": None}
    assert group(view, "Root")["windows"][0] == {"name": "morning", "budget": None, "source": None}


@pytest.mark.asyncio
async def test_dollars_become_a_percentage_and_may_add_up_to_more_than_all(actor):
    leaf, admin = node("LeafA").id, actor("root", admin=True)
    view = await budgets.save_split(leaf, edit("dollars", ann=30, ben=20), admin)
    assert group(view)["split"] == {"default": {"ann": 75.0, "ben": 50.0}, "windows": {}}
    assert shares(view)["ann"]["morning"] == 30
    view = await budgets.save_split(leaf, edit("percent", "morning", ann=10), admin)
    assert (shares(view)["ann"]["morning"], shares(view)["ben"]["morning"]) == (4, 20)
    follow = budgets.SplitEdit(revision=view["revision"], unit="percent", window="morning", shares=None)
    assert shares(await budgets.save_split(leaf, follow, admin))["ann"]["morning"] == 30
    view = await budgets.reset_split(leaf, budgets.Activation(revision=budget_store.read()["revision"]), admin)
    assert (shares(view)["ann"]["morning"], shares(view)["ben"]["morning"]) == (20, 20)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, message",
    [
        ({"unit": "dollars", "ann": 41}, "more than the whole budget of LeafA"),
        ({"ann": 101}, "cannot be more than 100%"),
        ({"cat": 5}, "Not in LeafA: cat"),
        ({"window": "afternoon", "ann": 5}, "no limit in afternoon"),
        ({"window": "night", "ann": 5}, "Unknown budget window"),
    ],
)
async def test_impossible_splits_are_refused(actor, body, message):
    with pytest.raises(HTTPException, match=message):
        await budgets.save_split(node("LeafA").id, edit(**body), actor("root", admin=True))


@pytest.mark.asyncio
async def test_owners_split_but_cannot_raise_their_own_share(actor):
    leaf, ann = node("LeafA").id, actor("ann")
    await budgets.save_split(leaf, edit(ann=20, ben=100), ann)
    for shares_ in ({"ann": 21, "ben": 5}, {"ben": 5}):
        with pytest.raises(HTTPException) as refused:
            await budgets.save_split(leaf, edit(**shares_), ann)
        assert refused.value.status_code == 403
    with pytest.raises(HTTPException) as refused:
        await budgets.reset_split(leaf, budgets.Activation(revision=budget_store.read()["revision"]), ann)
    assert refused.value.status_code == 403
    await budgets.save_split(leaf, edit(ann=20, ben=5), ann)
    with pytest.raises(HTTPException) as hidden:
        await budgets.save_split(node("LeafB").id, edit(cat=5), ann)
    assert hidden.value.status_code == 404


@pytest.mark.asyncio
async def test_personal_amounts_and_parent_splits_are_refused(actor):
    admin = actor("root", admin=True)
    with pytest.raises(HTTPException, match="Budget windows are on"):
        await budgets.edit_override(node("LeafA").id, "ann", budgets.UserEdit(revision=0, amount="5"), admin)
    with pytest.raises(HTTPException, match="has sub-teams"):
        await budgets.save_split(node("Root").id, edit(ann=5), admin)


@pytest.mark.asyncio
async def test_a_person_sees_their_window_not_their_running_total(monkeypatch):
    install(monkeypatch)
    save_split({"default": {}, "windows": {}})
    caps(ann=100, ben=0)
    caps(ann=104)
    store.synced("ann", "a", {})
    key = {"token": "t", "team_id": "a", "max_budget": 120, "budget_duration": None, "spend": 105}
    policy = await organization_personal.personal_policy(CurrentUser(user_id="ann", email="", role="user", auth_source="sso"), [key])
    assert (policy["per_user"], policy["spend"], policy["sync_error"]) == (20, 5, None)
    assert policy["window"] == {"name": "morning", "until": "2026-12-21T13:00:00+00:00", "team_budget": 40}


@pytest.mark.asyncio
async def test_reports_show_each_group_in_the_open_window(monkeypatch):
    install(monkeypatch, root={"windows": {"morning": 50}})
    monkeypatch.setattr(reports.retirement, "missing", AsyncMock(return_value=False))
    info = {"team_info": {"team_id": "a", "spend": 900, "max_budget": None, "budget_duration": None}}
    monkeypatch.setattr(reports.upstream, "team_info", AsyncMock(return_value=info))
    caps(ann=100, ben=0, cat=0)
    caps(ann=103, cat=4)
    groups = {group["name"]: (group["group_spend"], group["group_total"], group["sync_error"]) for group in (await reports.overview())["groups"]}
    assert groups == {"Root": (7, 50, None), "LeafA": (3, 40, None), "LeafB": (4, 40, None)}
    assert (await reports.group_detail(node("LeafA").id))["group_spend"] == 3
    monkeypatch.setattr(reports.litellm, "list_user_keys", AsyncMock(return_value=[{"token": "t", "spend": 104}]))
    assert (await reports.users(node("LeafA").id, 1, 25))["users"][0]["budget_spend"] == 4
