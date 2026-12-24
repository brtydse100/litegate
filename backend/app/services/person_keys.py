"""One key per person: tell a person's working key from their blocked or expired ones."""

from datetime import datetime, timezone
from decimal import ROUND_FLOOR, Decimal

from app.services import key_rotation_freeze, litellm


def parsed(value) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _past(value) -> bool:
    moment = parsed(value)
    return moment is not None and moment <= datetime.now(timezone.utc)


def usable(key: dict) -> bool:
    """Neither blocked nor expired. A key LiteGate paused for its own rotation still counts."""
    return not key_rotation_freeze.original(key).get("blocked") and not _past(key.get("expires"))


def split(keys: list[dict]) -> tuple[list[dict], list[dict]]:
    """The person's own key (or keys) and the leftovers beside it.

    Without a working key every key is primary, so a person whose key an
    administrator blocked is treated exactly as having that one blocked key.
    """
    working = [key for key in keys if usable(key)]
    return (working, [key for key in keys if not usable(key)]) if working else (keys, [])


def blocked_extras(keys: list[dict]) -> list[dict]:
    return [key for key in split(keys)[1] if key_rotation_freeze.original(key).get("blocked")]


def label(key: dict) -> str:
    """A name that is safe to show; never the secret or the whole hash."""
    return str(key.get("key_alias") or key.get("key_name") or "unnamed key")


def period_spend(keys: list[dict]) -> float:
    """Current-period spend over all keys, blocked and expired ones included.

    LiteLLM stops resetting a key once it expires, so an expired key whose
    reset time has passed holds only an earlier period's spend.
    """
    return litellm.total_key_spend([key for key in keys if not (_past(key.get("expires")) and _past(key.get("budget_reset_at")))])


def remaining(per_user: float | None, extras: list[dict]) -> float | None:
    """The working key's cap: blocked extras already used part of the person's allowance."""
    used = period_spend(extras)
    if per_user is None or not used:
        return per_user
    # Rounded down: rounding up would leave a used-up person room for one more request.
    left = Decimal(str(per_user)) - Decimal(str(used))
    return max(0.0, float(left.quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)))
