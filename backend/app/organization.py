"""Validated, provider-independent organization configuration and inheritance."""

from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
import json
import re

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator


class OrganizationBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration: str | None = None
    groupTotal: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    perUser: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @field_validator("duration")
    @classmethod
    def valid_duration(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[1-9][0-9]*(?:s|m|h|d|mo)", value):
            raise ValueError("Budget duration must be positive, for example 30d or 1mo")
        return value


class OrganizationMember(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=128)
    litellmTeamId: str | None = Field(default=None, min_length=1, max_length=128)
    ssoGroups: list[str] = Field(default_factory=list, max_length=200)
    userIds: list[str] = Field(default_factory=list, max_length=200)
    # Organization owners: user IDs or emails that also sit on a leaf team.
    owners: list[str] = Field(default_factory=list, max_length=200)
    budget: OrganizationBudget = Field(default_factory=OrganizationBudget)

    @field_validator("ssoGroups", "userIds", "owners")
    @classmethod
    def clean_matches(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value.strip()) > 256 for value in values):
            raise ValueError("Membership mappings must contain nonempty identifiers of at most 256 characters")
        return list(dict.fromkeys(value.strip() for value in values))


class OrganizationBundle(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    parent: str | None = Field(default=None, min_length=1, max_length=128)
    members: list[OrganizationMember] = Field(min_length=1, max_length=500)


class OrganizationLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    groups: list[OrganizationBundle] = Field(min_length=1, max_length=500)


@dataclass(frozen=True)
class OrganizationNode:
    id: str
    level: int
    member: OrganizationMember
    path: tuple[str, ...]
    parent_id: str | None
    team_id: str
    per_user: float | None
    duration: str | None
    budget_source: str | None


class MembershipConflict(ValueError):
    """Names the conflicting team paths and the entries that matched them."""

    def __init__(self, paths: list[tuple[str, ...]] | None = None, entries: list[str] | None = None):
        self.paths = [list(path) for path in dict.fromkeys(paths or [])]
        self.entries = list(dict.fromkeys(entries or []))[:6]
        message = "Organization mappings conflict; each user must belong to one organizational path"
        if self.paths:
            teams = " and ".join(" / ".join(path) for path in self.paths[:4])
            matched = f" by {', '.join(self.entries)}" if self.entries else ""
            message += (
                f". This account is matched{matched}, which point to {teams}. "
                "An administrator should remove one of these entries from organizationHierarchy so they lead to one team"
            )
        super().__init__(message)


def _person_key(value: str) -> str:
    """Emails match case-insensitively; other user IDs match exactly."""
    return value.casefold() if "@" in value else value


class OrganizationHierarchy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    levels: list[OrganizationLevel] = Field(default_factory=list, max_length=8)
    # Group ID -> LiteLLM team adopted by name; explicit litellmTeamId still wins.
    _team_bindings: dict[str, str] = PrivateAttr(default_factory=dict)

    def bound(self, bindings: dict[str, str]) -> "OrganizationHierarchy":
        """A copy whose groups use the given adopted LiteLLM teams."""
        copy = self.model_copy()
        copy.__dict__.pop("nodes", None)
        copy._team_bindings = dict(bindings)
        return copy

    @property
    def team_bindings(self) -> dict[str, str]:
        return dict(self._team_bindings)

    @cached_property
    def nodes(self) -> dict[str, OrganizationNode]:
        result: dict[str, OrganizationNode] = {}
        previous: dict[str, OrganizationNode] = {}
        team_ids: set[str] = set()
        level_names: set[str] = set()
        for depth, level in enumerate(self.levels):
            if level.name.casefold() in level_names:
                raise ValueError(f"Duplicate organization level: {level.name}")
            level_names.add(level.name.casefold())
            current: dict[str, OrganizationNode] = {}
            for bundle in level.groups:
                parent = previous.get(bundle.parent) if bundle.parent else None
                if depth == 0 and bundle.parent is not None:
                    raise ValueError("Top-level groups cannot have a parent")
                if depth > 0 and parent is None:
                    raise ValueError(f"Unknown parent in the preceding level: {bundle.parent}")
                for member in bundle.members:
                    if member.name in current:
                        raise ValueError(f"Duplicate group name in {level.name}: {member.name}")
                    if not parent and not member.litellmTeamId:
                        raise ValueError(f"Top-level group {member.name} requires litellmTeamId")
                    path = (*parent.path, member.name) if parent else (member.name,)
                    node_id = sha256(json.dumps(path, ensure_ascii=False).encode()).hexdigest()[:24]
                    team_id = member.litellmTeamId or self._team_bindings.get(node_id) or f"litegate-org-{node_id}"
                    if team_id in team_ids:
                        raise ValueError("Every organization group requires a distinct LiteLLM team ID")
                    team_ids.add(team_id)
                    budget = member.budget
                    per_user = budget.perUser if "perUser" in budget.model_fields_set else parent.per_user if parent else None
                    duration = budget.duration if "duration" in budget.model_fields_set else parent.duration if parent else None
                    source = node_id if "perUser" in budget.model_fields_set else parent.budget_source if parent else None
                    node = OrganizationNode(node_id, depth, member, path, parent.id if parent else None, team_id, per_user, duration, source)
                    current[member.name] = node
                    result[node_id] = node
            previous = current
        if len(result) > 2000:
            raise ValueError("Organization hierarchy supports at most 2000 groups")
        return result

    @model_validator(mode="after")
    def validate_tree(self):
        leaf_people: set[str] = set()
        for node in self.nodes.values():
            if node.id in self.parent_ids:
                if node.member.userIds or node.member.ssoGroups:
                    raise ValueError(
                        f"Organization group {'/'.join(node.path)} has sub-teams, so it cannot have userIds or ssoGroups; "
                        "put people in a team without sub-teams"
                    )
            else:
                leaf_people.update(_person_key(value) for value in node.member.userIds)
        for node in self.nodes.values():
            for owner in node.member.owners:
                if _person_key(owner) not in leaf_people:
                    raise ValueError(f"Owner {owner} of {'/'.join(node.path)} must be listed in userIds of a team without sub-teams")
        # Also reject a single mapping that could never resolve to one path.
        matches: dict[tuple[str, str], list[OrganizationNode]] = {}
        for node in self.nodes.values():
            for kind, values in (("ssoGroups", node.member.ssoGroups), ("userIds", node.member.userIds)):
                for value in values:
                    matches.setdefault((kind, value.casefold() if kind == "ssoGroups" else _person_key(value)), []).append(node)
        for (kind, value), nodes in matches.items():
            self._compatible([(node, [f'{kind} "{value}"']) for node in nodes])
        return self

    @staticmethod
    def _compatible(matches: list[tuple[OrganizationNode, list[str]]]) -> OrganizationNode | None:
        """Matched groups, each with the userIds/ssoGroups entries that matched it."""
        if not matches:
            return None
        deepest = max((node for node, _ in matches), key=lambda node: node.level)
        if any(deepest.path[: len(node.path)] != node.path for node, _ in matches):
            raise MembershipConflict([node.path for node, _ in matches], [entry for _, entries in matches for entry in entries])
        return deepest

    def resolve(self, user_id: str, groups: list[str], *, email: str = "", source: str = "") -> OrganizationNode | None:
        claimed = {group.strip().casefold() for group in groups}
        email = email.strip().casefold() if source in {"sso", "configured_email"} else ""
        matches: list[tuple[OrganizationNode, list[str]]] = []
        for node in self.nodes.values():
            entries = [
                f'userIds "{value}"' for value in node.member.userIds if value == user_id or (email and "@" in value and value.casefold() == email)
            ]
            entries += [f'ssoGroups "{group}"' for group in node.member.ssoGroups if group.casefold() in claimed]
            if entries:
                matches.append((node, entries))
        return self._compatible(matches)

    @cached_property
    def parent_ids(self) -> frozenset[str]:
        """Groups that have at least one child group."""
        return frozenset(node.parent_id for node in self.nodes.values() if node.parent_id)

    @property
    def roots(self) -> list[OrganizationNode]:
        return [node for node in self.nodes.values() if node.parent_id is None]

    def is_managed_team(self, team_id: str | None) -> bool:
        return bool(team_id) and any(node.team_id == team_id for node in self.nodes.values())
