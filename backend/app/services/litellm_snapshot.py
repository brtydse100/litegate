"""Shared, short-lived bulk reads of LiteLLM teams and keys for reports.

Organization reports read these instead of sending one LiteLLM request per
group or person. Each snapshot refreshes at most once per ``TTL`` seconds and
concurrent callers share a single refresh, so the number of open pages does not
multiply upstream load. A failed refresh is remembered for the same ``TTL`` so
an outage or an oversized installation does not trigger a listing per caller.
Key writes and budget enforcement keep reading live.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import monotonic
from weakref import WeakKeyDictionary

from fastapi import HTTPException

from app.services import litellm, organization_client

_logger = logging.getLogger(__name__)

TTL = 60
PAGE_SIZE = 100
# Larger installations fall back to per-item reads. Keys stop at the same 5,000
# as the administrative key listing, so a cold load stays a few seconds long.
TEAM_PAGES = 200
KEY_PAGES = 50


class Snapshot:
    def __init__(self, load: Callable[[], Awaitable[dict]]):
        self._load = load
        self._value: dict | None = None
        self._error: HTTPException | None = None
        self._loaded_at: float | None = None
        self._locks: WeakKeyDictionary = WeakKeyDictionary()

    def _fresh(self) -> bool:
        return self._loaded_at is not None and monotonic() - self._loaded_at < TTL

    def _result(self) -> dict:
        if self._error is not None:
            # A fresh exception per caller, so tracebacks do not pile up on one
            # cached object for the whole TTL.
            raise HTTPException(status_code=self._error.status_code, detail=self._error.detail)
        return self._value

    async def get(self) -> dict:
        if self._fresh():
            return self._result()
        lock = self._locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        async with lock:
            if not self._fresh():
                try:
                    self._value, self._error = await self._load(), None
                except HTTPException as exc:
                    # An installation over the bound is a steady state, not an outage.
                    log = _logger.info if exc.status_code == 409 else _logger.warning
                    log("LiteLLM bulk listing unavailable (%s); reports fall back to per-item reads", exc.detail)
                    self._value, self._error = None, exc
                except (TypeError, ValueError):
                    # A malformed listing must fall back like an outage, not 500.
                    _logger.warning("LiteLLM bulk listing was unreadable; reports fall back to per-item reads", exc_info=True)
                    self._value, self._error = None, HTTPException(status_code=502, detail="LiteLLM returned an unreadable listing")
                # Reuse counts from the end of the load, so a slow listing is not
                # immediately stale and reloaded back to back.
                self._loaded_at = monotonic()
            return self._result()

    def clear(self) -> None:
        self._value, self._error, self._loaded_at = None, None, None


async def _pages(fetch: Callable[[int], Awaitable[dict]], items: str, max_pages: int) -> list[dict]:
    records: list[dict] = []
    for page in range(1, max_pages + 1):
        result = await fetch(page)
        total_pages = max(1, int(result.get("total_pages") or 1))
        if total_pages > max_pages:
            break
        records.extend(item for item in result.get(items) or [] if isinstance(item, dict))
        if page >= total_pages:
            return records
    raise HTTPException(status_code=409, detail="Too many LiteLLM records for a bulk snapshot")


async def load_teams() -> dict:
    teams = await _pages(lambda page: litellm.list_teams(page=page, page_size=PAGE_SIZE), "teams", TEAM_PAGES)
    return {team["team_id"]: team for team in teams if isinstance(team.get("team_id"), str)}


async def load_users(max_pages: int) -> dict[str, dict]:
    """LiteLLM user records by ID; a person missing here must be read individually."""

    async def fetch(page: int) -> dict:
        params = {"page": page, "page_size": PAGE_SIZE, "sort_by": "user_id", "sort_order": "asc"}
        return await organization_client.request("GET", "/user/list", params=params)

    return {user["user_id"]: user for user in await _pages(fetch, "users", max_pages) if isinstance(user.get("user_id"), str)}


async def _load_keys() -> dict:
    keys = await _pages(lambda page: litellm.list_keys(page=page, size=PAGE_SIZE), "keys", KEY_PAGES)
    owners: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for key in keys:
        # Offset paging can repeat a key when one is added mid-listing (counted
        # once here) or skip one when a key is deleted; either corrects itself on
        # the next refresh, at most TTL seconds later.
        token = key.get("token")
        if isinstance(token, str):
            if token in seen:
                continue
            seen.add(token)
        if isinstance(key.get("user_id"), str):
            owners.setdefault(key["user_id"], []).append(key)
    return owners


teams = Snapshot(load_teams)
keys_by_user = Snapshot(_load_keys)


def clear() -> None:
    teams.clear()
    keys_by_user.clear()
