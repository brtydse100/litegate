"""Administrative key search over a bounded, briefly cached installation key set.

A search, team or blocked filter needs every key, because LiteLLM cannot
search all key fields itself. Pages after the first are read concurrently, and
the result is reused for ``TTL`` seconds so paging through results or selecting
"all matching" does not reread the installation. Any key write made through
LiteGate invalidates it; changes made directly in LiteLLM appear within ``TTL``.

Budget passes use ``owned_keys`` instead: a listing that starts after they ask,
is checked for completeness, and is only shared by callers waiting together.
"""

import asyncio
import logging
from time import monotonic
from weakref import WeakKeyDictionary

from fastapi import HTTPException

from app.services import litellm

_logger = logging.getLogger(__name__)

TTL = 15
PAGE_SIZE = 100
CONCURRENCY = 4

# Without one of these a key's owner, spend, cap or working state is unknown, not zero or unset.
_FACTS = {
    "token",
    "user_id",
    "team_id",
    "spend",
    "max_budget",
    "budget_duration",
    "budget_reset_at",
    "blocked",
    "expires",
    "metadata",
}

_cache: dict = {}
_lock = asyncio.Lock()


def clear() -> None:
    _cache.clear()


def _limit(max_keys: int) -> HTTPException:
    return HTTPException(status_code=409, detail=f"This installation has more than the administrative safety limit of {max_keys} keys")


async def list_all_keys(max_keys: int = 5000, *, complete: bool = False) -> list[dict]:
    """Read an explicitly requested, safety-bounded installation key set.

    ``complete`` refuses a listing that changed while its pages were read, where
    offset paging can skip a key.
    """
    first = await litellm.list_keys(page=1, size=PAGE_SIZE)
    total_pages = max(1, int(first.get("total_pages", 1)))
    if int(first.get("total", 0)) > max_keys or total_pages > (max_keys + PAGE_SIZE - 1) // PAGE_SIZE:
        raise _limit(max_keys)
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def page(number: int) -> dict:
        async with semaphore:
            return await litellm.list_keys(page=number, size=PAGE_SIZE)

    results = [first, *await asyncio.gather(*(page(number) for number in range(2, total_pages + 1)))]
    records: list[dict] = []
    seen: set[str] = set()
    for result in results:
        for key in result.get("keys", []):
            if not isinstance(key, dict):
                continue
            # Offset paging can repeat a key that was added during the read.
            token = key.get("token")
            if isinstance(token, str):
                if token in seen:
                    continue
                seen.add(token)
            records.append(key)
    if len(records) > max_keys:
        raise _limit(max_keys)
    if complete and any(not result.get("counted") or int(result["total"]) != len(records) for result in results):
        raise HTTPException(status_code=502, detail="LiteLLM's key listing is incomplete or changed while it was read")
    if complete and any(not _FACTS <= key.keys() for key in records):
        raise HTTPException(status_code=502, detail="LiteLLM's key listing lacks fields that budgets depend on")
    return records


class _Shared:
    """One listing at a time; everyone who waited for it to start shares it."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.started = self.waiting = self.limit = 0
        self.value: dict[str, list[dict]] | None = None

    async def read(self, max_keys: int) -> dict[str, list[dict]] | None:
        wanted = self.started + 1  # One already running may predate the caller's locks.
        self.waiting += 1
        try:
            async with self.lock:
                if self.started < wanted or (self.value is None and self.limit < max_keys):
                    self.started += 1
                    self.limit, self.value = max_keys, None
                    self.value = await _by_owner(max_keys)
                return self.value
        finally:
            self.waiting -= 1
            if not self.waiting:
                self.value = None


async def _by_owner(max_keys: int) -> dict[str, list[dict]] | None:
    try:
        listed = await list_all_keys(max_keys, complete=True)
    except HTTPException as exc:
        if exc.status_code != 409:
            _logger.warning("LiteLLM bulk key listing unavailable (%s); reading person by person", exc.detail)
        return None
    except (TypeError, ValueError):
        _logger.warning("LiteLLM bulk key listing was unreadable; reading person by person", exc_info=True)
        return None
    owners: dict[str, list[dict]] = {}
    for key in litellm.without_ui_sessions(listed):
        if isinstance(key.get("user_id"), str):
            owners.setdefault(key["user_id"], []).append(key)
    return owners


_shared: WeakKeyDictionary = WeakKeyDictionary()


async def owned_keys(people: int) -> dict[str, list[dict]] | None:
    """Every key by owner, as current as reading each of ``people`` people now.

    None when that needs fewer requests or no complete listing is available;
    callers then read person by person. It never means that nobody has keys.
    """
    if people < 2:
        return None
    shared = _shared.setdefault(asyncio.get_running_loop(), _Shared())
    return await shared.read(PAGE_SIZE * (people - 1))


async def _cached_keys(max_keys: int) -> list[dict]:
    async with _lock:
        writes = litellm.key_writes()
        if _cache.get("writes") == writes and _cache.get("max_keys") == max_keys and monotonic() - _cache["at"] < TTL:
            return _cache["keys"]
        keys = await list_all_keys(max_keys=max_keys)
        _cache.update(keys=keys, writes=writes, max_keys=max_keys, at=monotonic())
        return keys


def _filter_keys(
    keys: list[dict],
    *,
    search: str = "",
    starts_with: bool = False,
    team_id: str = "",
    blocked: bool | None = None,
) -> list[dict]:
    normalized_search = search.strip().casefold()
    normalized_team = team_id.strip().casefold()
    filtered: list[dict] = []
    for key in keys:
        if normalized_search:
            values = (
                key.get("key_alias"),
                key.get("user_email"),
                key.get("user_id"),
                key.get("team_id"),
                key.get("token"),
                key.get("api_key"),
                key.get("key"),
            )
            texts = [str(value).casefold() for value in values if value]
            if not any(text.startswith(normalized_search) if starts_with else normalized_search in text for text in texts):
                continue
        if normalized_team and str(key.get("team_id") or "").casefold() != normalized_team:
            continue
        if blocked is not None and bool(key.get("blocked")) is not blocked:
            continue
        filtered.append(key)
    return filtered


async def list_keys_filtered(
    *,
    page: int = 1,
    size: int = 50,
    search: str = "",
    starts_with: bool = False,
    team_id: str = "",
    blocked: bool | None = None,
    max_keys: int = 5000,
) -> dict:
    """Return a global filtered page; unfiltered requests stay natively paginated."""
    if not search.strip() and not team_id.strip() and blocked is None:
        return await litellm.list_keys(page=page, size=size)
    filtered = _filter_keys(await _cached_keys(max_keys), search=search, starts_with=starts_with, team_id=team_id, blocked=blocked)
    start = (page - 1) * size
    total = len(filtered)
    return {
        "keys": filtered[start : start + size],
        "page": page,
        "size": size,
        "total": total,
        "total_pages": max(1, (total + size - 1) // size),
    }


async def list_key_identifiers(
    max_keys: int = 5000,
    *,
    search: str = "",
    starts_with: bool = False,
    team_id: str = "",
    blocked: bool | None = None,
) -> list[str]:
    """Return every matching key identifier."""
    identifiers: list[str] = []
    seen: set[str] = set()
    for key in _filter_keys(await _cached_keys(max_keys), search=search, starts_with=starts_with, team_id=team_id, blocked=blocked):
        identifier = key.get("token") or key.get("api_key") or key.get("key")
        if identifier and str(identifier) not in seen:
            seen.add(str(identifier))
            identifiers.append(str(identifier))
    return identifiers
