"""Plain-language synchronization errors, shown to the member and to administrators.

Each message says what happened and what an administrator should change. They
name only the member's own identifiers and team settings, never secrets.
"""

import re

from app.config import settings

OUTSIDE = "a team outside your scope"
# The unmanaged team named by ``move_blocked``, quoted alias with ID or a bare ID.
_TEAM_LABEL = re.compile(r'(team )("[^"]*" \([^)]*\)|[^\s:;,]+)( is not managed| in LiteLLM)')


CANONICAL_PATH = (
    "The canonical SSO identity must retain its organizationHierarchy path: this sign-in would join an existing account "
    "that organizationHierarchy places in a different team. An administrator should list this account's user ID and email in the same team"
)
# Sign-in error codes by message prefix. Only the code reaches the login URL;
# the detailed message stays in the member's synchronization status.
_LOGIN_CODES = (
    ("Organization mappings conflict", "organization_mapping_conflict"),
    ("Your managed organization mapping was removed", "organization_mapping_removed"),
    ("The canonical SSO identity", "organization_identity_mismatch"),
    ("Your key could not move", "organization_key_move_blocked"),
    ("Multiple keys require aggregate", "organization_multiple_keys"),
    ("Your SSO groups are not mapped", "team_not_mapped"),
)


def login_error_code(detail: object) -> str | None:
    text = detail if isinstance(detail, str) else ""
    return next((code for prefix, code in _LOGIN_CODES if text.startswith(prefix)), None)


def _listed(values: list[str], limit: int = 5) -> str:
    shown = ", ".join(f'"{value}"' for value in values[:limit])
    return shown + (f" and {len(values) - limit} more" if len(values) > limit else "")


def mapping_removed(user_id: str, email: str = "", groups: list[str] | None = None) -> str:
    identifiers = [f'user ID "{user_id}"']
    if email and email != user_id:
        identifiers.append(f'email "{email}"')
    if groups:
        identifiers.append(f"sign-in groups {_listed(groups)}")
    return (
        f"Your managed organization mapping was removed: no team in organizationHierarchy lists {', '.join(identifiers)}. "
        "Your key stays in its previous team. An administrator should add one of these to a team's userIds or ssoGroups"
    )


def move_blocked(team: str, settings: list[str], destination: tuple[str, ...]) -> str:
    return (
        f"Your key could not move to {' / '.join(destination)}: its current LiteLLM team {team} is not managed by LiteGate "
        f"and sets {', '.join(settings)}, which would stop applying after the move. An administrator should remove "
        f"these settings from team {team} in LiteLLM; the move then finishes on the next synchronization"
    )


def scoped(message: str, scope) -> str:
    """An owner's copy: in-scope paths as the owner sees them, everything else hidden."""
    if scope.global_admin:
        return message
    nodes = {" / ".join(node.path): node for node in settings.organization_hierarchy.nodes.values()}
    if nodes:
        alternatives = "|".join(re.escape(path) for path in sorted(nodes, key=len, reverse=True))
        pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?! / )(?!\w)")

        def replace(match: re.Match) -> str:
            node = nodes[match.group(0)]
            return " / ".join(scope.path(node)) if scope.allows(node) else OUTSIDE

        message = pattern.sub(replace, message)
    return _TEAM_LABEL.sub(r"\g<1>(outside your scope)\g<3>", message)
