"""LiteLLM contracts for organization budgets, keys, and daily aggregates."""

import asyncio
import copy
import math
from uuid import uuid4

import httpx
from fastapi import HTTPException

from app.config import settings
from app.services.team_window_policy import team_policy
from app.organization import OrganizationNode
from app.services import key_cleanup, key_secrets, litellm
from app.services.litellm_client import cached_teams, client, headers, transport_error


async def request(method: str, path: str, *, payload: dict | None = None, params: dict | None = None) -> dict:
    try:
        async with client() as pooled:
            response = await pooled.request(method, f"{settings.litellm_url}{path}", json=payload, params=params, headers=headers(), timeout=20)
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict):
            raise HTTPException(status_code=502, detail="LiteLLM returned an invalid organization response")
        return value
    except httpx.TransportError as exc:
        transport_error(exc)
    except (ValueError, httpx.HTTPStatusError) as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else "invalid JSON"
        raise HTTPException(status_code=502, detail=f"LiteLLM organization operation failed ({status})") from exc


async def team_info(team_id: str) -> dict:
    cache = cached_teams()
    if cache is not None and team_id in cache:
        return copy.deepcopy(cache[team_id])
    info = await request("GET", "/team/info", params={"team_id": team_id, "key_limit": 1})
    if cache is not None:
        cache[team_id] = copy.deepcopy(info)
    return info


async def sync_root(root: OrganizationNode) -> dict:
    existing = await litellm.get_team(root.team_id)
    policy = team_policy(root.duration)
    if existing is None:
        from app.services import organization_bindings, organization_retirement

        await organization_bindings.require(root)
        adopted = settings.organization_hierarchy.nodes.get(root.id)
        if adopted is not None and adopted.team_id != root.team_id:
            return await sync_root(adopted)

        marker = uuid4().hex
        created = await litellm.create_team(
            {"team_id": root.team_id, "team_alias": root.member.name, "metadata": {"litegate_creation": marker}, **policy}
        )
        if (
            isinstance(created, dict)
            and created.get("team_id") == root.team_id
            and isinstance(created.get("metadata"), dict)
            and created["metadata"].get("litegate_creation") == marker
        ):
            await asyncio.to_thread(organization_retirement.mark_created, root.team_id)
    # Existing caps are finalized only after individual key policies are verified.
    return await team_info(root.team_id)


def membership(info: dict, user_id: str) -> dict | None:
    return next((item for item in info.get("team_memberships", []) if item.get("user_id") == user_id), None)


def default_member_budget(info: dict) -> float | None:
    team = info.get("team_info") or {}
    budget = team.get("team_member_budget_table")
    if budget is None:
        if (team.get("metadata") or {}).get("team_member_budget_id"):
            raise HTTPException(status_code=502, detail="Could not verify LiteLLM's default team-member budget")
        return None
    if not isinstance(budget, dict) or "max_budget" not in budget:
        raise HTTPException(status_code=502, detail="LiteLLM returned an invalid default team-member budget")
    value = budget.get("max_budget")
    return finite_number(value) if value is not None else None


def member_budget(info: dict, user_id: str) -> dict:
    member = membership(info, user_id)
    if member is None:
        roster = (info.get("team_info") or {}).get("members_with_roles")
        owner = next((item for item in roster if item.get("user_id") == user_id), None) if isinstance(roster, list) else None
        if not isinstance(info.get("team_memberships"), list) or owner is None or owner.get("budget_id") or owner.get("litellm_budget_table"):
            raise HTTPException(status_code=502, detail="Could not read your managed LiteLLM membership")
        # LiteLLM can keep uncapped members only in the roster, without a budget row.
        return {"per_user": default_member_budget(info), "duration": None, "spend": None}
    budget = member.get("litellm_budget_table")
    if (
        "litellm_budget_table" not in member
        or (budget is None and member.get("budget_id"))
        or (budget is not None and (not isinstance(budget, dict) or "max_budget" not in budget))
    ):
        raise HTTPException(status_code=502, detail="Could not verify the team-member budget record")
    budget = budget or {}
    value = budget.get("max_budget")
    return {
        "per_user": finite_number(value) if value is not None else default_member_budget(info),
        "duration": budget.get("budget_duration"),
        "spend": finite_number(member.get("spend")),
    }


async def sync_member(node: OrganizationNode, user_id: str, info: dict) -> None:
    member = membership(info, user_id)
    budget = member.get("litellm_budget_table") or {} if member else {}
    if member is None:
        await litellm.add_team_member(node.team_id, user_id)
    from app.services import team_window_split

    if team_window_split.replaces_key_caps(node.team_id):
        return  # The window split owns this member's team budget.
    if member is None or budget.get("max_budget") is not None:
        await request(
            "POST",
            "/team/member_update",
            payload={
                "team_id": node.team_id,
                "user_id": user_id,
                "max_budget_in_team": None,
            },
        )
        verified_info = await team_info(node.team_id)
        info = verified_info
    actual = member_budget(info, user_id)
    if actual["per_user"] is not None:
        raise HTTPException(status_code=502, detail="LiteLLM did not remove the separate team-member budget; check its version")


async def generate_key(user_id: str, email: str, team_id: str, **options) -> dict:
    name = email.split("@")[0] if email else user_id.split(":")[-1]
    payload = {
        "user_id": user_id,
        "team_id": team_id,
        "key_alias": options.get("key_alias") or f"{name}'s key",
        "max_budget": options.get("max_budget"),
        "budget_duration": options.get("budget_duration"),
    }
    for field in ("tpm_limit", "rpm_limit", "max_parallel_requests", "duration"):
        value = getattr(settings, f"key_{field}")
        if value is not None:
            payload[field] = value
    if settings.key_models_list:
        payload["models"] = settings.key_models_list
    if options.get("initial_spend", 0) > 0:
        payload["spend"] = options["initial_spend"]
    result = await request("POST", "/key/generate", payload=payload)
    if not isinstance(result.get("key"), str) or not result["key"]:
        raise HTTPException(status_code=502, detail="LiteLLM did not return a key")
    try:
        # LiteLLM deployment defaults may add a key cap even to a null request.
        info = await litellm.get_key_info(result["key"])
        if not info or info.get("user_id") != user_id or info.get("team_id") != team_id:
            raise HTTPException(status_code=502, detail="Could not verify the managed key's ownership")
        expected = {field: payload[field] for field in ("max_budget", "budget_duration")}
        if any(info.get(field) != value for field, value in expected.items()):
            await litellm.update_key(result["key"], {field: value for field, value in expected.items() if info.get(field) != value})
            verified = await litellm.get_key_info(result["key"])
            if (
                not verified
                or verified.get("user_id") != user_id
                or verified.get("team_id") != team_id
                or any(verified.get(field) != value for field, value in expected.items())
            ):
                raise HTTPException(status_code=502, detail="LiteLLM's key defaults conflict with organization budgets")
        if settings.save_api_keys_in_db:
            await asyncio.to_thread(key_secrets.save, result["key"], user_id)
    except BaseException:
        await key_cleanup.revoke_created_key(result["key"])
        raise
    return result


def finite_number(value, *, integer: bool = False) -> float | int:
    try:
        number = float(value or 0)
        if not math.isfinite(number) or number < 0:
            raise ValueError
        return int(number) if integer else number
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=502, detail="LiteLLM returned invalid usage metrics")


async def daily_usage(user_id: str, start: str, end: str) -> list[dict]:
    return await _daily_activity("/user/daily/activity", {"user_id": user_id}, start, end, "one user")


async def team_daily_usage(team_ids: list[str], start: str, end: str) -> list[dict]:
    """Daily activity of several teams, broken down per key with each key's owner."""
    return await _daily_activity("/team/daily/activity", {"team_ids": ",".join(team_ids)}, start, end, "these teams")


async def _daily_activity(path: str, scope: dict, start: str, end: str, subject: str) -> list[dict]:
    rows, expected_pages = [], None
    page_size, max_pages = 1000, 20
    limit_error = f"Usage exceeds {max_pages} upstream pages for {subject}; select a shorter date range"
    try:
        async with asyncio.timeout(60):
            for page in range(1, max_pages + 1):
                data = await request(
                    "GET",
                    path,
                    params={**scope, "start_date": start, "end_date": end, "page": page, "page_size": page_size},
                )
                batch, metadata = data.get("results"), data.get("metadata") or {}
                if not isinstance(batch, list) or len(batch) > page_size or not isinstance(metadata, dict):
                    raise HTTPException(status_code=502, detail="LiteLLM returned an incomplete usage aggregate")
                pages = data.get("total_pages", metadata.get("total_pages"))
                more = metadata.get("has_more", False)
                actual_page = metadata.get("page", data.get("page", page))
                if (
                    type(actual_page) is not int
                    or actual_page != page
                    or type(more) is not bool
                    or (pages is not None and (type(pages) is not int or pages < 0 or (pages > 0 and page > pages) or (pages == 0 and batch)))
                    or (expected_pages is not None and pages != expected_pages)
                ):
                    raise HTTPException(status_code=502, detail="LiteLLM returned invalid analytics pagination")
                if pages is not None:
                    expected_pages = pages
                    if pages > max_pages:
                        raise HTTPException(status_code=422, detail=limit_error)
                    more = more or page < pages
                if more and not batch:
                    raise HTTPException(status_code=502, detail="LiteLLM returned an incomplete usage aggregate")
                rows.extend(batch)
                if not more:
                    return rows
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="LiteLLM analytics exceeded the 60-second report deadline") from exc
    raise HTTPException(status_code=422, detail=limit_error)
