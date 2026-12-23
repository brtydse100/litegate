"""Each person's key spend inside the open window.

LiteLLM only knows a key's running total, so LiteGate adds up what each total
grew by since the window opened. A key cap is then ``base + share``, where
``base`` is the part of the total that belongs to earlier windows. A total that
shrinks (a deleted extra key, a reset in LiteLLM) never gives spend back.
"""

from app.services import window_store as store

# Person -> (occurrence, last seen total, spend inside that occurrence), in micro-dollars.
_rows: dict[str, tuple[str, int, int]] = {}
_unsaved: set[str] = set()


def load() -> None:
    _rows.clear()
    _unsaved.clear()
    _rows.update(store.load_usage())


def _advanced(user_id: str, total: int, occurrence: str) -> tuple[str, int, int]:
    row = _rows.get(user_id)
    if row is None or row[0] != occurrence:
        return occurrence, total, 0
    return occurrence, total, row[2] + max(0, total - row[1])


def record(user_id: str, total: int, occurrence: str) -> None:
    row = _advanced(user_id, total, occurrence)
    if _rows.get(user_id) != row:
        _rows[user_id] = row
        _unsaved.add(user_id)


def flush() -> None:
    """Persist before any key is written, so a restart never refills a window."""
    pending = {user_id: _rows[user_id] for user_id in list(_unsaved)}
    if pending:
        store.save_usage(pending)
        _unsaved.difference_update(user_id for user_id, row in pending.items() if _rows[user_id] == row)


def floors(occurrence: str) -> tuple[dict[str, int], dict[str, int]]:
    """Everyone's spend in this occurrence, and the base their key caps start from."""
    rows = dict(_rows)
    used = {user_id: row[2] if row[0] == occurrence else 0 for user_id, row in rows.items()}
    return used, {user_id: row[1] - used[user_id] for user_id, row in rows.items()}


def current(user_id: str, total: int, occurrence: str) -> tuple[int, int]:
    """One person's (spend, base) for a total read just now, without recording it."""
    _, _, used = _advanced(user_id, total, occurrence)
    return used, total - used
