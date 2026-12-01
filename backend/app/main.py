import asyncio
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import observability
from app.config import settings
from app.routers import analytics as analytics_router
from app.routers import api_v1, auth, keys, logs, organization, users
from app.routers import people
from app.routers import budgets
from app.routers import api_v1_budget_windows
from app.routers import api_v1_window_split
from app.services import analytics, litellm, litellm_roles, local_users, organization_bindings, organization_limits, organization_sync
from app.services import team_budget_window_sync
from app.version import VERSION


@asynccontextmanager
async def lifespan(_: FastAPI):
    local_users.init_db()
    if settings.organization_hierarchy.levels:
        organization_limits.apply()
        organization_bindings.load()
    await litellm.start_client()
    organization_task = None
    analytics_task = None
    # One pass that switches known people to LiteLLM's view-only role; it runs
    # beside startup, and anyone it misses switches at their next sign-in.
    roles_task = asyncio.create_task(litellm_roles.restrict_known_users())
    # Keeps every team's LiteLLM cap on the open budget window (or removes the caps).
    windows_task = asyncio.create_task(team_budget_window_sync.run())
    try:
        if settings.organization_hierarchy.levels or settings.organization_cleanup_enabled:
            started = await organization_sync.reconciliation_attempt()
            organization_task = asyncio.create_task(organization_sync.run_reconciliation(failed=started is False))
        if settings.analytics_enabled:
            analytics_task = asyncio.create_task(analytics.run())
        yield
    finally:
        if organization_task:
            organization_task.cancel()
            await asyncio.gather(organization_task, return_exceptions=True)
        roles_task.cancel()
        windows_task.cancel()
        await asyncio.gather(roles_task, windows_task, return_exceptions=True)
        if analytics_task:
            analytics_task.cancel()
            await asyncio.gather(analytics_task, return_exceptions=True)
        await litellm.close_client()


app = FastAPI(
    title="LiteGate",
    version=VERSION,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def add_request_observability(request: Request, call_next):
    correlation_id = observability.request_id(request.headers.get("x-request-id"))
    started = perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = correlation_id
        return response
    finally:
        observability.observe(request, status_code, started, correlation_id)


@app.middleware("http")
async def protect_cookie_sessions_from_csrf(request: Request, call_next):
    """Reject cross-site mutations authenticated only by the portal cookie."""
    if (
        request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and request.cookies.get("litegate_session")
        and not request.headers.get("authorization")
        and not request.headers.get("x-api-key")
    ):
        origin = request.headers.get("origin", "").rstrip("/")
        request_host = request.headers.get("host", "").casefold()
        origin_host = ""
        if "://" in origin:
            origin_host = origin.split("://", 1)[1].split("/", 1)[0].casefold()
        configured_origins = {value.rstrip("/") for value in settings.cors_origins_list}
        if origin and origin_host != request_host and origin not in configured_origins:
            return JSONResponse({"detail": "Cross-site mutation rejected"}, status_code=403)
        if not origin and request.headers.get("sec-fetch-site", "").casefold() == "cross-site":
            return JSONResponse({"detail": "Cross-site mutation rejected"}, status_code=403)
    return await call_next(request)


app.include_router(auth.router, prefix="/api")
app.include_router(keys.router, prefix="/api")
app.include_router(logs.router, prefix="/api")
app.include_router(users.router, prefix="/api")
app.include_router(analytics_router.router, prefix="/api")
app.include_router(people.router, prefix="/api/v1")
app.include_router(budgets.router, prefix="/api")
app.include_router(api_v1.router, prefix="/api")
app.include_router(api_v1_budget_windows.router, prefix="/api")
app.include_router(api_v1_window_split.router, prefix="/api")
app.include_router(organization.router, prefix="/api")


@app.get("/api/portal-config")
async def portal_config():
    """Public config the frontend reads on load — no auth required."""
    return {
        "support_ticket_url": settings.support_ticket_url,
        "logo_url": settings.logo_url,
        "my_key_text": settings.my_key_text,
        "litellm_ui_url": settings.litellm_ui_url,
        "setup_guide_url": settings.setup_guide_url.strip(),
        "api_docs_url": "/api/docs",
        "local_users_enabled": settings.local_users_enabled,
        "save_api_keys_in_db": settings.save_api_keys_in_db,
        "analytics_enabled": settings.analytics_enabled,
        "organization_delegation_enabled": bool(settings.organization_access_designations),
        "hierarchical_budgets_enabled": settings.hierarchical_budgets_enabled,
        "hierarchical_budgets_enforced": settings.hierarchical_budgets_enforced,
        "litellm_enterprise_enabled": settings.litellm_enterprise_enabled,
        "team_budget_windows": settings.team_budget_windows.public(caps=False) if settings.team_budget_windows else None,
    }


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/health/live")
async def liveness():
    return {"status": "ok"}


@app.get("/api/health/ready")
async def readiness():
    litellm_status, database_status = await asyncio.gather(
        litellm.healthcheck(),
        asyncio.to_thread(local_users.healthcheck),
    )
    ready = bool(litellm_status["ok"] and database_status["ok"])
    public_litellm_status = {
        "ok": bool(litellm_status["ok"]),
        "detail": litellm_status["detail"] if litellm_status["ok"] else "LiteLLM is unavailable",
    }
    payload = {
        "status": "ready" if ready else "not_ready",
        "dependencies": {"litellm": public_litellm_status, "database": database_status},
    }
    return JSONResponse(payload, status_code=200 if ready else 503)
