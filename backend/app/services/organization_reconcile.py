"""Periodic organization reconciliation sweep, one group at a time."""

import asyncio
from collections.abc import Iterable

from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationNode
from app.services import budget_enforcement, budget_pass, extra_keys, key_listing, key_rotation_freeze, key_spend, litellm_client, litellm_snapshot
from app.services import organization_key_policy as key_policy, organization_sync as sync
from app.services import organization_client as upstream, organization_discovery as discovery, organization_store as store
from app.services import organization_bindings as bindings, organization_retirement, organization_teams, person_keys


async def reconcile() -> None:
    """Reconcile every member, one organization group at a time.

    Bulk reads first record everyone's spend and find the people whose LiteLLM
    state already matches. Only groups with someone else in them are synchronized.
    Each group's step holds only that group's lock, so sign-ins and key
    replacements elsewhere never wait for a whole pass.
    """
    if not settings.organization_hierarchy.levels:
        return
    listed = await bindings.inspect()
    verified = budget_pass.generation()
    identities = await asyncio.to_thread(store.list_identities)
    blocked = await discovery.refresh(identities, sync.lock_for, sync.resolve)
    identities = await asyncio.to_thread(store.list_identities)
    # Before budgets: a person with several working keys cannot be budgeted.
    await extra_keys.sweep()
    ready: dict[str, dict] = {}  # Team ID -> its LiteLLM record, read in this pass.
    # A team is created only for a group with a known person in it or below it.
    needed = await asyncio.to_thread(organization_teams.groups_in_use, identities, blocked)
    failures: dict[str, str] = {}
    semaphore = asyncio.Semaphore(5)

    async def prepare_root(root):
        async with semaphore:
            try:
                async with sync.lock_for("team", root.team_id):
                    info = await upstream.sync_root(root, create=root.id in needed, listed=root.team_id in listed)
                if info is not None:
                    ready[root.team_id] = info
            except HTTPException as exc:
                failures[root.id] = str(exc.detail)
                sync._logger.warning("Organization root %s synchronization failed: %s", root.team_id, exc.detail)

    await asyncio.gather(*(prepare_root(root) for root in settings.organization_hierarchy.nodes.values()))
    # Explicit litellmTeamId teams become cleanup candidates once removed from the hierarchy.
    await asyncio.to_thread(organization_retirement.mark_managed, sorted(ready))
    if budget_pass.cross_group_pending():
        # Money moved between groups: apply every decrease before any group raises.
        await budget_pass.full_pass()
    budget_pass.mark_clean(verified)

    groups: dict[str, dict[str, dict]] = {}
    for identity in identities:
        user_id = identity["user_id"]
        if user_id in blocked:
            continue
        try:
            node = sync.resolve_identity(identity)
            lineage = settings.organization_hierarchy.lineage(node) if node else []
            if node is None or any(item.team_id not in ready for item in lineage):
                unavailable = "Organization mapping or its LiteLLM team is unavailable"
                raise HTTPException(status_code=409, detail=next((failures[item.id] for item in lineage if item.id in failures), unavailable))
        except HTTPException as exc:
            await asyncio.to_thread(store.failed, user_id, str(exc.detail))
            continue
        groups.setdefault(node.id, {})[user_id] = identity
    await budget_pass.observe_unplaced(identities)
    users, unchanged = await _unchanged({key: value for members in groups.values() for key, value in members.items()}, ready)
    for node_id, members in groups.items():
        if not members.keys() <= unchanged:
            await budget_pass.group_pass(node_id, set(members), lambda node_id=node_id, members=members: _reconcile_group(node_id, members, users))

    async def finish_team(node):
        async with semaphore, sync.lock_for("team", node.team_id):
            if node.team_id in ready:
                try:
                    if not key_policy.finished(node, ready[node.team_id]):
                        await key_policy.finish_team(node)
                except HTTPException as exc:
                    sync._logger.warning("Organization team %s migration pending: %s", node.team_id, exc.detail)

    await asyncio.gather(*(finish_team(node) for node in settings.organization_hierarchy.nodes.values()))


async def _unchanged(people: dict[str, dict], teams: dict[str, dict]) -> tuple[dict[str, dict], set[str]]:
    """Record everyone's spend from bulk reads; return LiteLLM's user records and who needs no writes.

    This takes no locks: it only decides who can be skipped. Everyone else is read
    again under their group's lock before anything changes. Without a complete
    listing nobody is skipped.
    """
    since = budget_enforcement.observations()
    keys = await key_listing.owned_keys(len(people)) if budget_enforcement.enforced() else None
    if keys is None:
        return {}, set()
    try:
        users = await litellm_snapshot.load_users(len(people))
    except (HTTPException, TypeError, ValueError) as exc:
        sync._logger.warning("LiteLLM users could not be listed (%s); synchronizing person by person", getattr(exc, "detail", exc))
        return {}, set()
    holders, verified = budget_enforcement.spent(), {}
    for user_id in people:
        try:
            for key in keys.get(user_id, ()):
                key_spend.counter(key)  # Unknown spend must never become zero.
        except HTTPException:
            continue
        if user_id in keys or user_id not in holders:
            verified[user_id] = keys.get(user_id, [])
    await budget_enforcement.observe_listing(verified, since)
    token = await budget_enforcement.pin()
    try:
        return users, {user_id for user_id, owned in verified.items() if _matches(people[user_id], owned, teams, users.get(user_id))}
    finally:
        budget_enforcement.unpin(token)


def _matches(identity: dict, keys: list[dict], teams: dict[str, dict], user: dict | None) -> bool:
    """Whether synchronizing this person would change nothing in LiteLLM or LiteGate.

    Checks everything ``sync_identity`` and ``finalize_identity`` correct. Anything
    missing or unreadable counts as a difference.
    """
    node, user_id = sync.settled(identity), identity["user_id"]
    if node is None:
        return False
    tree = settings.organization_hierarchy
    try:
        if not all(upstream.is_member(teams[group.team_id], user_id) for group in tree.lineage(tree.nodes[node.id])):
            return False
        if not keys:
            return True
        primary, extras = person_keys.split(keys)
        allowed = key_policy.beside(node, extras)
        return (
            not any(key_rotation_freeze.frozen(key) for key in keys)
            and len([key for key in primary if person_keys.usable(key)]) <= 1
            and all(key_policy.matches(key, allowed) for key in primary)
            and all(key.get("team_id") == node.team_id and key_policy.protected(key, node) for key in extras)
            and key_policy.finished(node, teams[node.team_id])
            and upstream.member_budget(teams[node.team_id], user_id)["per_user"] is None
            and user is not None
            and user.get("max_budget", 0) is None
        )
    except (HTTPException, KeyError):
        return False


async def _in_sync(identity: dict, node: OrganizationNode, user: dict | None) -> bool:
    """The same check with the keys and teams read under the group's lock."""
    if sync.settled(identity) is None:
        return False
    teams = {group.team_id: await upstream.team_info(group.team_id) for group in settings.organization_hierarchy.lineage(node)}
    return _matches(identity, await budget_pass.keys(identity["user_id"]), teams, user)


async def _reconcile_group(node_id: str, members: Iterable[str], users: dict[str, dict]) -> None:
    prepared: dict[str, OrganizationNode] = {}
    semaphore = asyncio.Semaphore(5)

    async def sync_one(user_id: str):
        async with semaphore, sync.lock_for("user", user_id):
            try:
                identity = await asyncio.to_thread(store.get, user_id)
                node = sync.resolve_identity(identity)
                if node is None or node.id != node_id:
                    raise HTTPException(status_code=409, detail="Organization assignment changed during migration; retrying next pass")
                if await _in_sync(identity, node, users.get(user_id)):
                    return
                await sync.sync_identity(identity, await upstream.team_info(node.team_id), defer_finalization=True)
                prepared[user_id] = node
            except HTTPException as exc:
                await asyncio.to_thread(store.failed, user_id, str(exc.detail))

    # Establish every member's key policy before attempting to remove shared caps.
    # Otherwise the first users in a team stay failed until the next sweep.
    async def finalize_one(user_id: str):
        async with semaphore, sync.lock_for("user", user_id):
            try:
                identity = await asyncio.to_thread(store.get, user_id)
                node = sync.resolve_identity(identity)
                if node is None or (node.id, node.team_id) != (prepared[user_id].id, prepared[user_id].team_id):
                    raise HTTPException(status_code=409, detail="Organization assignment changed during migration; retrying next pass")
                await sync.finalize_identity(identity, node, await budget_pass.keys(user_id))
            except HTTPException as exc:
                await asyncio.to_thread(store.failed, user_id, str(exc.detail))

    with litellm_client.team_cache():
        await asyncio.gather(*(sync_one(user_id) for user_id in members))
        await asyncio.gather(*(finalize_one(user_id) for user_id in prepared))
