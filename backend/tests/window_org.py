"""A small organization with budget windows, for the window tests."""

from datetime import datetime, timezone

from app.budget_windows import BudgetWindows
from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import budget_enforcement as enforcement, organization_store, window_runtime as runtime, window_store

WINDOWS = {
    "timezone": "UTC",
    "windows": {
        "morning": {"days": "mon-fri", "hours": "08:00-13:00", "budget": 40},
        "afternoon": {"days": "mon-fri", "hours": "13:00-18:00", "budget": 20},
        "weekend": {"days": "sat-sun"},
    },
}
# 2026-12-21 is a Monday.
MORNING, AFTERNOON = datetime(2026, 12, 21, 9, tzinfo=timezone.utc), datetime(2026, 12, 21, 14, tzinfo=timezone.utc)
EVENING, TUESDAY = datetime(2026, 12, 21, 20, tzinfo=timezone.utc), datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
PEOPLE = ("ann", "ben", "cat")


def hierarchy(root=None, leaf_a=None, leaf_b=None) -> OrganizationHierarchy:
    return OrganizationHierarchy.model_validate(
        {
            "levels": [
                {"name": "Division", "groups": [{"members": [{"name": "Root", "litellmTeamId": "root", "budget": root or {}}]}]},
                {
                    "name": "Team",
                    "groups": [
                        {
                            "parent": "Root",
                            "members": [
                                {"name": "LeafA", "litellmTeamId": "a", "userIds": ["ann", "ben"], "budget": leaf_a or {}},
                                {"name": "LeafB", "litellmTeamId": "b", "userIds": ["cat"], "budget": leaf_b or {}},
                            ],
                        }
                    ],
                },
            ]
        }
    )


def install(monkeypatch, *, at=MORNING, supported=True, config=WINDOWS, **budgets) -> None:
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy(**budgets))
    monkeypatch.setattr(settings, "budget_windows", BudgetWindows.model_validate(config))
    monkeypatch.setattr(runtime, "clock", lambda: at)
    for name, value in {"_spent": {}, "_primed": True, "_snapshot": None, "_marked": set()}.items():
        monkeypatch.setattr(enforcement, name, value)
    window_store.create_tables()
    window_store.save(supported=supported)
    runtime.load()
    for user in PEOPLE:
        organization_store.remember(user, f"{user}@example.invalid", "explicit", [])
        enforcement.mark_participant(user)


def node(name):
    return next(item for item in settings.organization_hierarchy.nodes.values() if item.member.name == name)
