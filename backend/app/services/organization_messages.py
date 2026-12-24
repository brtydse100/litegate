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
TEAM_NOT_READY = (
    "LiteGate is preparing your group's LiteLLM team and could not finish yet, so your key stays where it is and keeps working. "
    "LiteGate retries automatically; an administrator can see the reason on the Organization page"
)
TEAM_ID_TAKEN = (
    "LiteLLM already has a team with this ID that LiteGate did not create, so LiteGate does not use it. "
    "Delete or rename that team in LiteLLM, or set litellmTeamId on the group to use it"
)
TEAM_OF_ANOTHER_GROUP = (
    "This LiteLLM team still belongs to a group that was renamed or removed and now has the same team ID{people}, so nobody was moved into it. "
    "Move those people and keys out or remove them, and LiteGate starts a new team; or set litellmTeamId on this group to keep the team as it is"
)
# Why a team LiteGate no longer needs is still there, by retirement reason.
_KEPT = {
    "members_present": "still has people{people}. {people_fix}. First move or delete their keys in this team: LiteLLM deletes a removed member's keys there",
    "keys_present": "has keys LiteGate does not know. Move or delete them in LiteLLM",
    "local_identity_reference": "has people who could not move yet. Fix their synchronization errors or their organizationHierarchy entries",
    "remote_check_incomplete": "could not be confirmed empty from LiteLLM's answer. Check its people and keys in LiteLLM",
    "settings_unreadable": "is empty, but its settings could not be saved for later. Review the team's settings in LiteLLM",
}
# Sign-in error codes by message prefix. Only the code reaches the login URL;
# the detailed message stays in the member's synchronization status.
_LOGIN_CODES = (
    ("Organization mappings conflict", "organization_mapping_conflict"),
    ("Your managed organization mapping was removed", "organization_mapping_removed"),
    ("The canonical SSO identity", "organization_identity_mismatch"),
    ("Your key could not move", "organization_key_move_blocked"),
    ("LiteGate is preparing your group's", "organization_team_not_ready"),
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


def team_of_another_group(people: list[str]) -> str:
    return TEAM_OF_ANOTHER_GROUP.format(people=f" (it has {_listed(people)})" if people else "")


def copy_failed(source: str, team_id: str, reason: str) -> str:
    return (
        f"The settings of LiteLLM team {source} could not be copied to {team_id}: {reason.rstrip('.')}. Nobody was moved, and LiteGate retries "
        "automatically. Correct the settings in LiteLLM if this does not clear by itself"
    )


def team_kept(reason: str, people: list[str], *, configured: bool) -> str | None:
    """Why an unneeded team was not deleted; None for a passing read failure."""
    if reason not in _KEPT:
        return None
    subject = "LiteGate does not need this LiteLLM team now" if configured else "This LiteLLM team is no longer in organizationHierarchy"
    # A group's people may only be missing from LiteGate's records until they sign in.
    people_fix = (
        "Those who sign in to LiteGate are moved automatically; remove the others from the team in LiteLLM"
        if configured
        else "Add them to organizationHierarchy, or remove them from the team in LiteLLM"
    )
    cause = _KEPT[reason].format(people=f" ({_listed(people)})" if people else "", people_fix=people_fix)
    return f"{subject}, but it {cause}. LiteGate deletes the team once it is empty"


def same_named(paths: list[tuple[str, ...]]) -> str:
    groups = _listed([" / ".join(path) for path in paths])
    return f"This LiteLLM team has the same name as {groups} but LiteGate does not manage it. To use it for that group, set litellmTeamId to its ID"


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
