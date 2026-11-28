"""The LiteLLM team policy organization sync expects on its teams.

Without budget windows a group team has no shared cap and resets on the
group's period. With ``TEAM_BUDGET_WINDOWS`` the window timer owns the team's
``max_budget`` and the reset period is cleared, so LiteLLM never resets team
spend in the middle of a window.
"""

from app.config import settings


def team_policy(duration: str | None) -> dict:
    if settings.team_budget_windows is not None:
        return {"budget_duration": None}
    return {"max_budget": None, "budget_duration": duration}


def policy_mismatch(team: dict, duration: str | None) -> bool:
    return any(team.get(field) != value for field, value in team_policy(duration).items())
