"""Bounded read-only directory; LiteLLM remains the source of registered people."""

import asyncio
from time import monotonic

import httpx
from fastapi import HTTPException

from app.services.litellm_client import get_bounded_json

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# LiteLLM only finds text anywhere in an email, so "starts with" reads everyone once
# and reuses the list while someone types. Larger installations keep LiteLLM's search.
EVERYONE_TTL = 60
EVERYONE_PAGES = 50
_everyone: tuple[float, list[dict] | None] | None = None
_lock = asyncio.Lock()
ERROR = "LiteLLM people directory is unavailable or returned an invalid page"


def _text(value, *, required=False, limit=512):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError("Invalid directory field")
    return value


def _page(data, page, size):
    if not isinstance(data, dict):
        raise ValueError("Invalid directory")
    total, pages, batch = data.get("total"), data.get("total_pages"), data.get("users")
    if (
        type(total) is not int
        or not 0 <= total <= 1_000_000_000
        or type(pages) is not int
        or pages != (total + size - 1) // size
        or type(data.get("page")) is not int
        or data["page"] != page
        or type(data.get("page_size")) is not int
        or data["page_size"] != size
        or not isinstance(batch, list)
        or len(batch) != min(size, max(0, total - (page - 1) * size))
    ):
        raise ValueError("Invalid directory pagination")
    rows, seen = [], set()
    for value in batch:
        if not isinstance(value, dict):
            raise ValueError("Invalid person")
        user_id = _text(value.get("user_id"), required=True)
        if user_id in seen:
            raise ValueError("Duplicate person")
        seen.add(user_id)
        rows.append({"user_id": user_id, "email": _text(value.get("user_email")), "upstream_role": _text(value.get("user_role"), limit=100)})
    return {"users": rows, "total": total, "total_pages": pages, "page": page, "size": size}


async def _read_everyone() -> list[dict] | None:
    """Every registered person, or None above ``EVERYONE_PAGES`` pages."""
    first = await _read(1, 100, "")
    if first["total_pages"] > EVERYONE_PAGES:
        return None
    semaphore = asyncio.Semaphore(4)

    async def rest(number: int) -> dict:
        async with semaphore:
            return await _read(number, 100, "")

    pages = [first, *await asyncio.gather(*(rest(number) for number in range(2, first["total_pages"] + 1)))]
    # Offset paging can repeat a person who was added during the read.
    return list({person["user_id"]: person for page in pages for person in page["users"]}.values())


async def _cached_everyone() -> list[dict] | None:
    global _everyone
    async with _lock:
        if _everyone is None or monotonic() - _everyone[0] >= EVERYONE_TTL:
            people = await _read_everyone()
            _everyone = (monotonic(), people)
        return _everyone[1]


async def directory(*, page: int, size: int, search: str, starts_with: bool = False) -> dict:
    if search and starts_with and (everyone := await _cached_everyone()) is not None:
        prefix = search.casefold()
        found = [person for person in everyone if (person["email"] or "").casefold().startswith(prefix)]
        return {
            "users": found[(page - 1) * size : page * size],
            "total": len(found),
            "total_pages": (len(found) + size - 1) // size,
            "page": page,
            "size": size,
        }
    return await _read(page, size, search)


async def _read(page: int, size: int, search: str) -> dict:
    params = {"page": page, "page_size": size, "sort_by": "user_id", "sort_order": "asc"}
    if search:
        params["user_email"] = search
    try:
        async with asyncio.timeout(20):
            data = await get_bounded_json("/user/list", params=params, max_bytes=MAX_RESPONSE_BYTES, timeout=15)
        return _page(data, page, size)
    except (httpx.HTTPError, ValueError, TypeError, RecursionError, TimeoutError):
        raise HTTPException(status_code=502, detail=ERROR) from None
