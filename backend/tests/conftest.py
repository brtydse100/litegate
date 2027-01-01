import os
from types import SimpleNamespace

# Safe defaults for modules imported during test collection. Individual config
# tests override these values when testing precedence and parsing.
os.environ.setdefault("LITELLM_MASTER_KEY", "sk-test")
os.environ.setdefault("JWT_SECRET", "test-secret-at-least-32-characters")

from types import SimpleNamespace

import pytest
from fastapi import HTTPException


@pytest.fixture(autouse=True)
def isolated_initialized_database(tmp_path, monkeypatch):
    """Direct API/store tests use the schema normally initialized by lifespan."""
    from app.services import local_users

    monkeypatch.setattr(local_users.settings, "local_users_db_path", str(tmp_path / "default.db"))
    local_users.init_db()


@pytest.fixture(autouse=True)
def isolated_litellm_health(monkeypatch):
    """The last known LiteLLM status and people list are process-wide."""
    from app.services import litellm_client, people

    monkeypatch.setattr(people, "_everyone", None)

    monkeypatch.setattr(litellm_client, "_health", None)
    monkeypatch.setattr(litellm_client, "_health_check", None)


@pytest.fixture
def unenforced_budgets(monkeypatch):
    """Budgets are always enforced with a hierarchy; isolate synchronization-only checks.

    Enforced allocation and its fail-closed guards are covered by the budget tests.
    """
    from app.services import budget_enforcement

    monkeypatch.setattr(budget_enforcement, "enforced", lambda: False)


@pytest.fixture(autouse=True)
def isolated_team_issues(monkeypatch):
    """Team problems shown to administrators are process-wide."""
    from app.services import organization_bindings, organization_retirement, organization_teams

    monkeypatch.setattr(organization_bindings, "_same_named", {})
    monkeypatch.setattr(organization_retirement, "_issues", [])
    monkeypatch.setattr(organization_teams, "_issues", {})


@pytest.fixture(autouse=True)
def isolated_report_and_pass_state(monkeypatch):
    """Overview status caching and verified budget passes are process-wide."""
    from app.services import budget_enforcement, budget_pass, extra_keys, key_listing, litellm_roles, litellm_snapshot
    from app.services import organization_bindings, organization_members, organization_reports

    monkeypatch.setattr(organization_reports, "_status_cache", {})
    monkeypatch.setattr(litellm_roles, "_viewers", set())
    monkeypatch.setattr(extra_keys, "_blocked", {})
    monkeypatch.setattr(budget_enforcement, "_left", set())
    monkeypatch.setattr(extra_keys, "_reported", {})
    litellm_snapshot.clear()
    key_listing.clear()
    organization_members.clear()

    # Bulk listings are unavailable unless a test provides them, so existing
    # tests exercise the per-item fallback without network access.
    async def unavailable():
        raise HTTPException(status_code=503, detail="Bulk listing disabled in tests")

    monkeypatch.setattr(extra_keys, "key_listing", SimpleNamespace(list_all_keys=unavailable))

    async def person_by_person(people):
        return None

    monkeypatch.setattr(key_listing, "owned_keys", person_by_person)
    for snapshot in (litellm_snapshot.teams, litellm_snapshot.keys_by_user):
        monkeypatch.setattr(snapshot, "_load", unavailable)
    monkeypatch.setattr(organization_bindings, "litellm_snapshot", SimpleNamespace(load_teams=unavailable))
    monkeypatch.setattr(budget_enforcement, "_observed_at", {})
    monkeypatch.setattr(budget_pass, "_generation", 1)
    monkeypatch.setattr(budget_pass, "_clean", 0)


@pytest.fixture(autouse=True)
def isolated_budget_windows(monkeypatch):
    """The feature test, schedule in use and window spend are process-wide."""
    from app.services import window_runtime, window_usage

    for name, value in {"_checked": False, "_active": None, "_until": None, "_applied": False}.items():
        monkeypatch.setattr(window_runtime, name, value)
    monkeypatch.setattr(window_usage, "_rows", {})
    monkeypatch.setattr(window_usage, "_unsaved", set())
