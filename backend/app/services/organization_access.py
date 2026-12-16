"""Resolve organization scope from the owners configured on each group."""

from dataclasses import dataclass

from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationNode
from app.routers.api_actor import ApiActor


@dataclass(frozen=True)
class OrganizationScope:
    global_admin: bool = False
    roots: tuple[str, ...] = ()

    @property
    def first_level(self) -> int:
        tree = settings.organization_hierarchy
        return 0 if self.global_admin else min((tree.nodes[root].level for root in self.roots if root in tree.nodes), default=0)

    def levels(self) -> list[str]:
        return [level.name for level in settings.organization_hierarchy.levels[self.first_level :]]

    def root_for(self, node: OrganizationNode) -> OrganizationNode | None:
        tree = settings.organization_hierarchy
        return next(
            (tree.nodes[root] for root in self.roots if root in tree.nodes and node.path[: len(tree.nodes[root].path)] == tree.nodes[root].path), None
        )

    def allows(self, node: OrganizationNode) -> bool:
        return self.global_admin or self.root_for(node) is not None

    def path(self, node: OrganizationNode) -> list[str]:
        root = self.root_for(node)
        return list(node.path if self.global_admin or root is None else node.path[root.level :])

    def metadata(self, node: OrganizationNode) -> dict:
        tree = settings.organization_hierarchy
        source, root = tree.nodes.get(node.budget_source), self.root_for(node)
        return {
            "path": self.path(node),
            # The ID spells out the full path; hide it when part of that path is outside the scope.
            "team_id": node.team_id if self.global_admin or (root is not None and root.level == 0) else None,
            "parent_id": node.parent_id if node.parent_id in tree.nodes and self.allows(tree.nodes[node.parent_id]) else None,
            "budget_source": node.budget_source if source is not None and self.allows(source) else None,
            "level": node.level - self.first_level,
        }


GLOBAL_SCOPE = OrganizationScope(global_admin=True)


async def resolve_scope(actor: ApiActor) -> OrganizationScope:
    """Scope from the configured ``owners`` of organization groups."""
    if actor.proof_key or actor.user.auth_source == "litellm_key":
        raise HTTPException(403, "Portal organization access required")
    if actor.is_admin:
        return GLOBAL_SCOPE
    # Owners grant only organization capabilities; they never promote the
    # identity to a global or native LiteLLM admin. Like membership, an email
    # matches only for verified SSO identities.
    email = actor.user.email.strip().casefold() if actor.user.auth_source == "sso" else ""
    authorized = [
        node
        for node in settings.organization_hierarchy.nodes.values()
        if actor.user.user_id in node.member.owners or (email and any("@" in owner and owner.casefold() == email for owner in node.member.owners))
    ]
    roots = tuple(
        node.id for node in authorized if not any(other.id != node.id and node.path[: len(other.path)] == other.path for other in authorized)
    )
    if not roots:
        raise HTTPException(403, "Organization access required")
    return OrganizationScope(roots=roots)


async def capabilities(actor: ApiActor) -> dict:
    try:
        scope = await resolve_scope(actor)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return {"organization": False, "global_admin": False, "roots": []}
    roots = settings.organization_hierarchy.roots if scope.global_admin else [settings.organization_hierarchy.nodes[root] for root in scope.roots]
    return {"organization": True, "global_admin": scope.global_admin, "roots": [root.id for root in roots]}
