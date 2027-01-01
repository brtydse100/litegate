"""Administrator-only, read-only registered people directory."""

from fastapi import APIRouter, Depends, Query

from app.routers.api_actor import ApiActor, get_api_actor, require_api_admin
from app.services import people

router = APIRouter(tags=["people"])


@router.get("/people")
async def directory(
    page: int = Query(default=1, ge=1, le=100000),
    size: int = Query(default=25, ge=1, le=100),
    search: str = Query(default="", max_length=200),
    starts_with: bool = Query(default=False),
    actor: ApiActor = Depends(get_api_actor),
):
    require_api_admin(actor)
    return await people.directory(page=page, size=size, search=search.strip(), starts_with=starts_with)
