"""People belong only on leaf teams, owners are declared per group, and removed settings refuse to start."""

import json

import pytest
from pydantic import ValidationError

import app.config as config
from app.organization import OrganizationHierarchy


def tree(*, parent: dict | None = None, leaf: dict | None = None) -> dict:
    return {
        "levels": [
            {
                "name": "Division",
                "groups": [{"members": [{"name": "Engineering", "litellmTeamId": "engineering", **(parent or {})}]}],
            },
            {
                "name": "Team",
                "groups": [{"parent": "Engineering", "members": [{"name": "Platform", "userIds": ["local:alice"], **(leaf or {})}]}],
            },
        ]
    }


@pytest.mark.parametrize("people", [{"userIds": ["local:bob"]}, {"ssoGroups": ["engineers"]}])
def test_a_group_with_sub_teams_cannot_have_people(people):
    with pytest.raises(ValidationError, match="Engineering has sub-teams, so it cannot have userIds or ssoGroups"):
        OrganizationHierarchy.model_validate(tree(parent=people))


@pytest.mark.parametrize("owner", ["local:bob", "Local:alice", "dana@example.com"])
def test_an_owner_must_be_listed_on_a_team_without_sub_teams(owner):
    with pytest.raises(ValidationError, match=f"Owner {owner} of Engineering must be listed in userIds of a team without sub-teams"):
        OrganizationHierarchy.model_validate(tree(parent={"owners": [owner]}))


def test_owners_match_leaf_user_ids_exactly_and_emails_case_insensitively():
    value = tree(
        parent={"owners": ["local:alice", "Dana@Example.com"]}, leaf={"userIds": ["local:alice", "dana@example.COM"], "owners": ["local:alice"]}
    )
    hierarchy = OrganizationHierarchy.model_validate(value)
    assert [node.member.owners for node in hierarchy.nodes.values()] == [["local:alice", "Dana@Example.com"], ["local:alice"]]


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_BACKEND_DIR", tmp_path)
    for name in config._REMOVED_SETTINGS:
        monkeypatch.delenv(name.upper(), raising=False)
    return tmp_path


@pytest.mark.parametrize(
    "name, guidance",
    [
        ("organization_access_designations", "declare owners: on organization groups"),
        ("organization_group_admins", "declare owners: on organization groups"),
        ("organization_cleanup_enabled", "cleanup of retired organization teams is always on"),
        ("hierarchical_budgets_enabled", "budget planning is available whenever organizationHierarchy is configured"),
        ("hierarchical_budgets_enforced", "organization budgets are enforced whenever organizationHierarchy is configured"),
    ],
)
def test_removed_settings_refuse_to_start_from_yaml_or_environment(isolated_settings, monkeypatch, name, guidance):
    message = f"{name} \\({name.upper()}\\) was removed; .*{guidance}"
    (isolated_settings / "config.yaml").write_text(json.dumps({name: False}), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        config.Settings()
    (isolated_settings / "config.yaml").unlink()
    monkeypatch.setenv(name.upper(), "false")
    with pytest.raises(ValueError, match=message):
        config.Settings()
    monkeypatch.delenv(name.upper())
    assert config.Settings()
