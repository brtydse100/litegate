"""Key updates under the owner lock, and key caps kept across rotation."""

import asyncio
import math

from fastapi import HTTPException

from app.services import key_mutations, litellm, organization_store, organization_sync


async def update_key(key: str, changes: dict) -> dict:
    async with key_mutations.locked_key(key):
        await organization_sync.guard_key(key, changes)
        return await litellm.update_key(key, changes)


async def preserve_rotation_budget(user_id: str, existing: list[dict], replacement: str) -> None:
    """Keep a known individual key cap until its replacement is verified."""
    if len(existing) != 1:
        return
    source = existing[0]
    budget = source.get("max_budget")
    if not isinstance(budget, (int, float)) or not math.isfinite(budget) or budget < 0:
        return
    identity = await asyncio.to_thread(organization_store.get, user_id)
    if (organization_sync.resolve_identity(identity) if identity else organization_sync.resolve(user_id, [])) is not None:
        return
    info = await litellm.get_key_info(replacement)
    if not info or info.get("user_id") != user_id:
        raise HTTPException(status_code=502, detail="Could not verify the replacement key")
    changes = {"max_budget": budget, "budget_duration": source.get("budget_duration")}
    await litellm.update_key(replacement, changes)
    verified = await litellm.get_key_info(replacement)
    if not verified or verified.get("user_id") != user_id or any(verified.get(field) != value for field, value in changes.items()):
        raise HTTPException(status_code=502, detail="LiteLLM did not preserve the replacement key budget")
