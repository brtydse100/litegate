"""Bulk-read passes skip unchanged people, still repair every manual LiteLLM change, and never trust a partial listing."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import budget_enforcement as enforcement, budget_pass, budget_store, extra_keys, key_listing, key_rotation_freeze
from app.services import litellm_client, litellm_snapshot, organization_bindings, organization_retirement
from app.services import organization_store as store, organization_sync as sync

# Kept before the autouse fixture turns bulk reads off.
OWNED_KEYS, LOAD_TEAMS = key_listing.owned_keys, litellm_snapshot.load_teams
PEOPLE = {"ann": "eng", "ben": "eng", "cat": "ops", "dan": "ops"}


class FakeLiteLLM:
    """The LiteLLM endpoints synchronization uses, with LiteLLM's own member records."""

    def __init__(self):
        self.users = {user: {"user_id": user, "user_email": f"{user}@example.invalid", "max_budget": None} for user in PEOPLE}
        self.teams = {team: {"team_id": team, "max_budget": None, "budget_duration": "30d", "metadata": {}} for team in ("dept", "eng", "ops")}
        self.roster = {"dept": [], "eng": ["ann", "ben"], "ops": ["cat", "dan"]}
        self.caps = {}  # (team, user) -> a cap set in LiteLLM; uncapped members have no record.
        self.keys = {f"{user}-key": self.key(user, team) for user, team in PEOPLE.items()}
        self.log, self.fail, self.page_size = [], set(), 100
        self.during_listing = lambda: None

    @staticmethod
    def key(user, team, **fields):
        base = {"token": f"{user}-key", "user_id": user, "team_id": team, "spend": 1.0, "max_budget": 50.0, "budget_duration": "30d"}
        return {**base, "blocked": None, "expires": None, "budget_reset_at": None, "metadata": {}, **fields}

    def writes(self):
        return [(path, body) for method, path, body in self.log if method == "POST"]

    def per_person(self):
        return [params for method, path, params in self.log if path in ("/user/info", "/key/info") or (path == "/key/list" and "user_id" in params)]

    def handle(self, request):
        path, params = request.url.path, dict(request.url.params)
        body = json.loads(request.content) if request.method == "POST" else params
        self.log.append((request.method, path, body))
        if path in self.fail:
            return httpx.Response(500, json={})
        return httpx.Response(200, json=getattr(self, path.strip("/").replace("/", "_"))(body))

    def _page(self, name, rows, params, **extra):
        page, size = int(params["page"]), min(self.page_size, int(params.get("size") or params.get("page_size")))
        pages = -(-len(rows) // size)
        return {
            name: rows[(page - 1) * size : page * size],
            "total": len(rows),
            "total_count": len(rows),
            "total_pages": pages,
            "page": page,
            **extra,
        }

    def key_list(self, params):
        rows = [key for key in self.keys.values() if params.get("team_id") in (None, key["team_id"])]
        result = self._page("keys", rows, params)
        self.during_listing()
        return result

    def user_list(self, params):
        return self._page("users", list(self.users.values()), params)

    def v2_team_list(self, params):
        return self._page("teams", [team for team in self.teams.values() if params.get("team_id") in (None, team["team_id"])], params)

    def user_info(self, params):
        return {"user_info": self.users[params["user_id"]], "keys": [key for key in self.keys.values() if key["user_id"] == params["user_id"]]}

    def key_info(self, params):
        return {"info": self.keys[params["key"]]}

    def team_list(self, params):
        return [{"team_id": team} for team, members in self.roster.items() if params["user_id"] in members]

    def team_info(self, params):
        team = params["team_id"]
        memberships = [
            {"user_id": user, "spend": 0, "litellm_budget_table": {"max_budget": cap}} for (item, user), cap in self.caps.items() if item == team
        ]
        roster = [{"user_id": user, "role": "user"} for user in self.roster[team]]
        return {"team_id": team, "team_info": {**self.teams[team], "members_with_roles": roster}, "team_memberships": memberships}

    def key_update(self, body):
        self.keys[body["key"]].update({field: value for field, value in body.items() if field != "key"})
        return {}

    def user_update(self, body):
        self.users[body["user_id"]].update(body)
        return {}

    def team_update(self, body):
        self.teams[body["team_id"]].update(body)
        return {}

    def team_member_add(self, body):
        self.roster[body["team_id"]].append(body["member"]["user_id"])
        return {}

    def team_member_delete(self, body):
        self.roster[body["team_id"]].remove(body["user_id"])
        return {}

    def team_member_update(self, body):
        self.caps[body["team_id"], body["user_id"]] = body["max_budget_in_team"]
        return {}


def tree(eng=None):
    def team(name, users, budget):
        return {"name": name, "litellmTeamId": name, "userIds": users, "budget": budget}

    teams = [team("eng", ["ann", "ben"], eng or {"groupTotal": 100}), team("ops", ["cat", "dan"], {"groupTotal": 100})]
    dept = {"name": "dept", "litellmTeamId": "dept", "budget": {"duration": "30d"}}
    levels = [{"name": "Dept", "groups": [{"members": [dept]}]}, {"name": "Team", "groups": [{"parent": "dept", "members": teams}]}]
    return OrganizationHierarchy.model_validate({"levels": levels})


@pytest.fixture
def gateway(monkeypatch):
    fake = FakeLiteLLM()
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle), event_hooks={"request": [litellm_client._forget_on_write]})
    monkeypatch.setattr(litellm_client, "_shared_client", client)
    monkeypatch.setattr(settings, "organization_hierarchy", tree())
    monkeypatch.setattr(key_listing, "owned_keys", OWNED_KEYS)
    monkeypatch.setattr(extra_keys, "key_listing", key_listing)
    monkeypatch.setattr(organization_bindings, "litellm_snapshot", litellm_snapshot)
    monkeypatch.setattr(litellm_snapshot, "load_teams", LOAD_TEAMS)
    for name, value in {"_spent": {}, "_snapshot": None, "_marked": set()}.items():
        monkeypatch.setattr(enforcement, name, value)
    for user in PEOPLE:
        store.remember(user, f"{user}@example.invalid", "explicit", [])
    return fake


async def settle(fake):
    """Two passes: the first one applies every share; then nothing is left to change."""
    await sync.reconcile()
    await sync.reconcile()
    assert all(store.get(user)["sync_error"] is None for user in PEOPLE)
    assert [key["max_budget"] for key in fake.keys.values()] == [50] * 4
    fake.log.clear()


@pytest.mark.asyncio
async def test_an_unchanged_pass_only_reads_in_bulk_and_records_everyones_spend(gateway):
    await settle(gateway)
    for number, key in enumerate(gateway.keys.values(), 2):
        key["spend"] = number
    await sync.reconcile()
    assert gateway.writes() == [] and gateway.per_person() == []
    assert enforcement.spent() == {user: number * 1_000_000 for number, user in enumerate(PEOPLE, 2)}


@pytest.mark.asyncio
async def test_a_restart_verifies_everyone_without_per_person_reads(gateway, monkeypatch):
    await settle(gateway)
    monkeypatch.setattr(budget_pass, "_clean", 0)
    monkeypatch.setattr(enforcement, "_spent", {})
    await sync.reconcile()
    assert gateway.writes() == [] and gateway.per_person() == []
    assert not budget_pass.cross_group_pending() and len(enforcement.spent()) == 4


DRIFT = {
    "raised cap": (lambda fake: fake.keys["ann-key"].update(max_budget=999.0), lambda fake: fake.keys["ann-key"]["max_budget"] == 50),
    "lowered cap": (lambda fake: fake.keys["ann-key"].update(max_budget=1.0), lambda fake: fake.keys["ann-key"]["max_budget"] == 50),
    "removed cap": (lambda fake: fake.keys["ann-key"].update(max_budget=None), lambda fake: fake.keys["ann-key"]["max_budget"] == 50),
    "other reset period": (
        lambda fake: fake.keys["ann-key"].update(budget_duration="1d"),
        lambda fake: fake.keys["ann-key"]["budget_duration"] == "30d",
    ),
    "changed team": (lambda fake: fake.keys["ann-key"].update(team_id="ops"), lambda fake: fake.keys["ann-key"]["team_id"] == "eng"),
    "removed membership": (lambda fake: fake.roster["eng"].remove("ann"), lambda fake: "ann" in fake.roster["eng"]),
    "personal budget": (lambda fake: fake.users["ann"].update(max_budget=5), lambda fake: fake.users["ann"]["max_budget"] is None),
    "member budget": (lambda fake: fake.caps.update({("eng", "ann"): 5}), lambda fake: fake.caps["eng", "ann"] is None),
    "team budget": (lambda fake: fake.teams["eng"].update(max_budget=5), lambda fake: fake.teams["eng"]["max_budget"] is None),
    "team reset period": (lambda fake: fake.teams["eng"].update(budget_duration="1d"), lambda fake: fake.teams["eng"]["budget_duration"] == "30d"),
    "paused key left by a restart": (
        lambda fake: fake.keys["ann-key"].update(blocked=True, metadata={key_rotation_freeze.MARK: {"before": {"blocked": None, "metadata": {}}}}),
        lambda fake: not fake.keys["ann-key"]["blocked"],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", DRIFT)
async def test_the_next_pass_repairs_a_manual_change_in_litellm(gateway, change):
    await settle(gateway)
    drift, repaired = DRIFT[change]
    drift(gateway)
    assert not repaired(gateway)
    await sync.reconcile()
    assert repaired(gateway)
    # Nobody else is written to.
    assert not [
        body for _, body in gateway.writes() if {"ben", "cat", "dan", "ben-key", "cat-key", "dan-key"} & {body.get("user_id"), body.get("key")}
    ]


@pytest.mark.asyncio
async def test_an_unblocked_extra_key_is_blocked_again_before_budgets(gateway):
    gateway.keys["ann-old"] = gateway.key("ann", "eng", token="ann-old", spend=4.0, blocked=True, last_active="2020-01-01T00:00:00Z")
    gateway.keys["ann-key"]["last_active"] = "2026-01-01T00:00:00Z"
    await sync.reconcile()
    await sync.reconcile()
    gateway.log.clear()
    await sync.reconcile()
    assert gateway.writes() == []  # A blocked extra beside the working key is a settled state.
    assert gateway.keys["ann-key"]["max_budget"] == 46
    gateway.keys["ann-old"]["blocked"] = False
    await sync.reconcile()
    assert gateway.keys["ann-old"]["blocked"] is True and gateway.keys["ann-key"]["max_budget"] == 46
    assert gateway.writes()[0] == ("/key/update", {"key": "ann-old", "blocked": True})


@pytest.mark.asyncio
async def test_a_listing_that_changed_while_it_was_read_is_not_trusted(gateway):
    await settle(gateway)
    gateway.page_size = 2
    gateway.keys["cat-key"]["spend"] = 60.0

    def remove_first_key():  # Deleting a key on page 1 moves cat's key off page 2.
        gateway.keys.pop("ann-key", None)

    gateway.during_listing = remove_first_key
    with pytest.raises(HTTPException):
        await key_listing.list_all_keys(complete=True)
    gateway.keys["ann-key"] = gateway.key("ann", "eng")
    assert await key_listing.owned_keys(4) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["total_count", "spend", "max_budget", "team_id", "blocked", "expires", "budget_reset_at"])
async def test_a_litellm_version_whose_listing_lacks_a_fact_is_read_per_person(gateway, missing):
    """Other LiteLLM versions may list less than /user/info returns."""
    await settle(gateway)
    complete = gateway.key_list

    def reduced(params):
        result = complete(params)
        if missing == "total_count":
            return {"keys": result["keys"]}
        return {**result, "keys": [{field: value for field, value in key.items() if field != missing} for key in result["keys"]]}

    gateway.key_list = reduced
    gateway.keys["ann-key"].update(max_budget=999.0, spend=7.0)
    await sync.reconcile()
    assert {params["user_id"] for params in gateway.per_person() if "user_id" in params} == set(PEOPLE)
    assert gateway.keys["ann-key"]["max_budget"] == 50 and enforcement.spent()["ann"] == 7_000_000


@pytest.mark.asyncio
async def test_without_bulk_reads_every_person_is_read_and_drift_repaired(gateway):
    await settle(gateway)
    gateway.fail = {"/key/list"}
    gateway.keys["ann-key"].update(max_budget=999.0, spend=7.0)
    await sync.reconcile()
    assert {params["user_id"] for params in gateway.per_person() if "user_id" in params} == set(PEOPLE)
    assert gateway.keys["ann-key"]["max_budget"] == 50 and enforcement.spent()["ann"] == 7_000_000


@pytest.mark.asyncio
async def test_no_cap_changes_while_spend_is_unknown(gateway, monkeypatch):
    await settle(gateway)
    monkeypatch.setattr(settings, "organization_hierarchy", tree({"groupTotal": 180}))
    gateway.fail = {"/key/list", "/user/info"}
    with pytest.raises(HTTPException):
        await sync.reconcile()
    gateway.fail = set()
    gateway.keys["ben-key"]["spend"] = None
    with pytest.raises(HTTPException):
        await sync.reconcile()
    assert gateway.keys["ann-key"]["max_budget"] == 50 and enforcement.spent()["ben"] == 1_000_000
    gateway.keys["ben-key"]["spend"] = 2.0
    await sync.reconcile()
    assert gateway.keys["ann-key"]["max_budget"] == 90


@pytest.mark.asyncio
async def test_a_known_key_missing_from_the_listing_is_confirmed_with_its_owner(gateway, monkeypatch):
    await settle(gateway)
    gateway.keys["ben-key"]["spend"] = 30.0
    complete = key_listing.owned_keys

    async def without_ben(people):
        listing = await complete(people)
        return {user: keys for user, keys in listing.items() if user != "ben"}

    monkeypatch.setattr(key_listing, "owned_keys", without_ben)
    await sync.reconcile()
    assert enforcement.spent()["ben"] == 30_000_000


@pytest.mark.asyncio
async def test_every_decrease_is_verified_before_any_increase(gateway):
    def override(ann, ben):
        budget_store.edit(budget_store.read()["revision"], lambda state: state.update(overrides={"ann": ann * 1_000_000, "ben": ben * 1_000_000}))

    override(20, 80)
    await sync.reconcile()
    override(80, 20)
    gateway.log.clear()
    await sync.reconcile()
    steps = [(path, body.get("key"), body.get("max_budget")) for _, path, body in gateway.log if path in ("/key/update", "/key/info")]
    assert steps[:3] == [("/key/update", "ben-key", 20), ("/key/info", "ben-key", None), ("/key/update", "ann-key", 80)]


@pytest.mark.asyncio
async def test_one_persons_failure_leaves_the_others_settled(gateway):
    await settle(gateway)
    gateway.caps["eng", "ann"] = 5
    gateway.fail = {"/team/member_update"}
    await sync.reconcile()
    assert store.get("ann")["sync_error"] and not any(store.get(user)["sync_error"] for user in ("ben", "cat", "dan"))
    gateway.fail = set()
    await sync.reconcile()
    assert store.get("ann")["sync_error"] is None and gateway.caps["eng", "ann"] is None


@pytest.mark.asyncio
async def test_a_bulk_read_never_replaces_a_newer_observation(gateway):
    since = enforcement.observations()
    await enforcement.observe("ann", [{"spend": 9.0}])
    await enforcement.observe_listing({"ann": [{"spend": 3.0}], "ben": [{"spend": 2.0}], "cat": []}, since)
    assert enforcement.spent() == {"ann": 9_000_000, "ben": 2_000_000}


@pytest.mark.asyncio
async def test_waiting_operations_share_one_listing_that_started_after_they_asked(monkeypatch):
    started, release = [], asyncio.Event()

    async def listing(max_keys, *, complete):
        started.append(number := len(started) + 1)
        await release.wait()
        return [{"token": "t", "user_id": "ann", "spend": number}]

    monkeypatch.setattr(key_listing, "list_all_keys", listing)
    first = asyncio.create_task(OWNED_KEYS(20))
    await asyncio.sleep(0)
    later = [asyncio.create_task(OWNED_KEYS(20)) for _ in range(3)]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, *later)
    assert [result["ann"][0]["spend"] for result in results] == [1, 2, 2, 2]
    assert await OWNED_KEYS(1) is None and len(started) == 2


@pytest.mark.asyncio
async def test_sign_ins_before_the_first_pass_verify_everyones_spend(gateway, monkeypatch):
    # A restart: shares and caps are stored, but no spend has been observed yet.
    await settle(gateway)
    for name, value in {"_spent": {}, "_snapshot": None}.items():
        monkeypatch.setattr(enforcement, name, value)
    monkeypatch.setattr(budget_pass, "_clean", 0)
    assert (await sync.synchronize_user("cat")).team_id == "ops"  # Settled people do not wait or read anything.
    assert gateway.log == []
    gateway.keys["ben-key"]["spend"] = 95.0
    store.failed("ann", "retry")
    gateway.fail = {"/key/list", "/user/info"}
    with pytest.raises(HTTPException):
        await sync.synchronize_user("ann")
    assert gateway.keys["ann-key"]["max_budget"] == 50
    gateway.fail = set()
    await sync.synchronize_user("ann")
    assert gateway.keys["ann-key"]["max_budget"] == 5  # Ann's 1 plus the 4 left in the team's budget.
    assert budget_pass.cross_group_pending()


@pytest.mark.asyncio
async def test_the_first_pass_starts_at_once_and_keeps_edits_made_meanwhile(monkeypatch):
    monkeypatch.setattr(sync, "MIN_PASS_SPACING", 0)
    monkeypatch.setattr(extra_keys, "start_people_pass", lambda: None)
    passes = AsyncMock(side_effect=lambda: sync.request_reconciliation() if passes.await_count == 1 else None)
    monkeypatch.setattr(sync, "reconciliation_attempt", passes)
    loop = asyncio.create_task(sync.run_reconciliation(first=True))
    await asyncio.sleep(0.05)
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    assert passes.await_count == 2


@pytest.mark.asyncio
async def test_people_leave_a_pinned_parent_team_but_unknown_members_and_kept_keys_stay(gateway):
    """Earlier versions put everyone in every team above theirs."""
    await settle(gateway)
    gateway.roster["dept"] = [*PEOPLE, "stranger"]
    gateway.keys["cat-second"] = gateway.key("cat", "dept", token="cat-second")
    await organization_retirement.empty_parent_teams()
    # LiteLLM deletes a removed member's keys in that team, so cat stays until the key has moved.
    assert gateway.roster == {"dept": ["cat", "stranger"], "eng": ["ann", "ben"], "ops": ["cat", "dan"]}
    del gateway.keys["cat-second"]
    await organization_retirement.empty_parent_teams()
    assert gateway.roster["dept"] == ["stranger"]
    assert {path for path, _ in gateway.writes()} == {"/team/member_delete"}
    assert [key["max_budget"] for key in gateway.keys.values()] == [50] * 4


@pytest.mark.asyncio
async def test_a_parent_team_that_sign_in_settings_name_keeps_its_people(gateway, monkeypatch):
    await settle(gateway)
    gateway.roster["dept"] = list(PEOPLE)
    monkeypatch.setattr(settings, "sso_default_team_id", "dept")
    await organization_retirement.empty_parent_teams()
    assert gateway.roster["dept"] == list(PEOPLE)
