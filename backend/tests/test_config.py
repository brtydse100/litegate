import os

import pytest
from pydantic import ValidationError


@pytest.fixture
def reloadable_config():
    """Put the shared module back after a reload, so later tests use the app's own settings."""
    import app.config as cfg_module

    original = dict(vars(cfg_module))
    yield
    vars(cfg_module).clear()
    vars(cfg_module).update(original)


def test_yaml_list_is_loaded_without_mutating_environment(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("key_models:\n  - gpt-4\n  - gpt-3.5-turbo\n")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.delenv("KEY_MODELS", raising=False)

    import app.config as cfg_module

    monkeypatch.setattr(cfg_module, "_BACKEND_DIR", tmp_path)
    configured = cfg_module.Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
    )

    assert configured.key_models_list == ["gpt-4", "gpt-3.5-turbo"]
    assert "KEY_MODELS" not in os.environ


def test_yaml_mapping_is_loaded_as_structured_data(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        "oidc_group_team_mapping:\n  Engineering: team-engineering\n  Platform:\n    - team-platform\n    - team-shared\n"
    )
    monkeypatch.delenv("OIDC_GROUP_TEAM_MAPPING", raising=False)

    import app.config as cfg_module

    monkeypatch.setattr(cfg_module, "_BACKEND_DIR", tmp_path)
    configured = cfg_module.Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
    )

    assert configured.oidc_group_team_mapping == {
        "Engineering": "team-engineering",
        "Platform": ["team-platform", "team-shared"],
    }


def test_legacy_yaml_oidc_settings_enable_sso(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        "oidc_issuer_url: https://id.example.com\n"
        "oidc_client_id: litegate\n"
        "oidc_client_secret: secret\n"
        "oidc_redirect_uri: https://litegate.example.com/api/auth/callback\n"
    )
    monkeypatch.delenv("OIDC_ISSUER_URL", raising=False)

    import app.config as cfg_module

    monkeypatch.setattr(cfg_module, "_BACKEND_DIR", tmp_path)
    configured = cfg_module.Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
    )

    assert configured.oidc_issuer_url == "https://id.example.com"
    assert configured.oidc_client_id == "litegate"


def test_environment_takes_precedence_over_yaml(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text('litellm_master_key: "from-yaml"\n')
    monkeypatch.setenv("LITELLM_MASTER_KEY", "from-env")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)

    import app.config as cfg_module

    monkeypatch.setattr(cfg_module, "_BACKEND_DIR", tmp_path)
    configured = cfg_module.Settings(jwt_secret="x" * 32)

    assert configured.litellm_master_key == "from-env"


def test_key_models_list_parses_json(monkeypatch, reloadable_config):
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv("KEY_MODELS", '["gpt-4","gpt-3.5-turbo"]')

    # Re-import to pick up patched env
    import importlib

    import app.config as cfg_module

    importlib.reload(cfg_module)

    assert cfg_module.settings.key_models_list == ["gpt-4", "gpt-3.5-turbo"]


def test_key_models_list_empty_default(monkeypatch, reloadable_config):
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv("KEY_MODELS", "[]")

    import importlib

    import app.config as cfg_module

    importlib.reload(cfg_module)

    assert cfg_module.settings.key_models_list == []


def test_admin_identity_supports_nested_group_claim(monkeypatch, reloadable_config):
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv("ADMIN_GROUPS", "Platform Admins,LLM Operators")
    monkeypatch.setenv("OIDC_GROUPS_CLAIM", "realm_access.roles")

    import importlib

    import app.config as cfg_module

    importlib.reload(cfg_module)

    assert cfg_module.settings.is_admin_identity("user@example.com", {"realm_access": {"roles": ["viewer", "llm operators"]}})
    assert not cfg_module.settings.is_admin_identity("user@example.com", {"realm_access": {"roles": ["viewer"]}})


def test_group_team_mapping_is_case_insensitive_ordered_and_deduplicated():
    from app.config import Settings

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
        oidc_groups_claim="realm_access.roles",
        oidc_group_team_mapping={
            "Platform": ["team-platform", "team-shared"],
            "ENGINEERING": ["team-shared", "team-engineering"],
            "Finance": "team-finance",
        },
    )

    claims = {"realm_access": {"roles": [" engineering ", "platform", "PLATFORM"]}}
    assert configured.oidc_groups(claims) == ["engineering", "platform"]
    assert configured.mapped_team_ids(claims) == [
        "team-platform",
        "team-shared",
        "team-engineering",
    ]


def test_group_team_mapping_supports_single_string_claim_and_team():
    from app.config import Settings

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
        oidc_group_team_mapping={"Research": "team-research"},
    )

    assert configured.mapped_team_ids({"groups": "research"}) == ["team-research"]


def test_security_warnings_flag_weak_remote_deployment_settings():
    from app.config import Settings

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="change-me",
        root_url="http://litegate.example.com",
        local_auth_username="admin",
        local_auth_password="changeme",
        management_api_key="short-key",
    )

    warnings = configured.security_warnings
    assert len(warnings) == 4
    assert any("JWT_SECRET" in warning for warning in warnings)
    assert any("HTTPS" in warning for warning in warnings)


def test_security_warnings_accept_strong_local_settings():
    from app.config import Settings

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
        root_url="http://localhost:8080",
        local_auth_username="admin",
        local_auth_password="a-strong-local-password",
        management_api_key="m" * 32,
    )

    assert configured.security_warnings == []


def test_security_warnings_reject_a_weak_previous_session_secret():
    from app.config import Settings

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
        jwt_previous_secrets="short-old-secret",
        root_url="http://localhost:8080",
    )

    assert any("JWT_PREVIOUS_SECRETS" in warning for warning in configured.security_warnings)


def test_audit_retention_settings_require_positive_values():
    from app.config import Settings

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
        audit_retention_days=1,
        audit_cleanup_batch_size=1,
    )
    assert configured.audit_retention_days == 1
    assert configured.audit_cleanup_batch_size == 1

    with pytest.raises(ValidationError):
        Settings(litellm_master_key="sk-test", jwt_secret="x" * 32, audit_retention_days=0)


def test_manual_oidc_endpoints_must_be_complete():
    from app.config import Settings

    with pytest.raises(ValidationError, match="must be configured together"):
        Settings(
            litellm_master_key="sk-test",
            jwt_secret="x" * 32,
            oidc_authorization_endpoint="https://idp.example/authorize",
        )

    configured = Settings(
        litellm_master_key="sk-test",
        jwt_secret="x" * 32,
        oidc_authorization_endpoint="https://idp.example/authorize",
        oidc_token_endpoint="https://idp.example/token",
        oidc_jwks_uri="https://idp.example/keys",
    )
    assert configured.oidc_manual_endpoints_enabled is True


def test_sso_team_and_admin_inheritance_defaults_are_opt_in():
    from app.config import Settings

    configured = Settings(litellm_master_key="sk-test", jwt_secret="x" * 32)

    assert configured.sso_default_team_id == ""
    assert configured.oidc_require_team_mapping is False
    assert configured.inherit_litellm_admin is False


def test_key_storage_defaults_to_disabled_and_environment_overrides_yaml(tmp_path, monkeypatch):
    import app.config as cfg_module

    monkeypatch.setattr(cfg_module, "_BACKEND_DIR", tmp_path)
    monkeypatch.delenv("SAVE_API_KEYS_IN_DB", raising=False)
    assert cfg_module.Settings().save_api_keys_in_db is False
    (tmp_path / "config.yaml").write_text("save_api_keys_in_db: true\n")
    assert cfg_module.Settings().save_api_keys_in_db is True
    monkeypatch.setenv("SAVE_API_KEYS_IN_DB", "false")
    assert cfg_module.Settings().save_api_keys_in_db is False


@pytest.mark.parametrize("setting", ["ssl_verify", "generic_require_verified_email"])
def test_verification_defaults_and_environment_override_yaml(tmp_path, monkeypatch, setting):
    import app.config as cfg_module

    monkeypatch.setattr(cfg_module, "_BACKEND_DIR", tmp_path)
    monkeypatch.delenv(setting.upper(), raising=False)
    assert getattr(cfg_module.Settings(), setting) is True
    (tmp_path / "config.yaml").write_text(f"{setting}: false\n")
    assert getattr(cfg_module.Settings(), setting) is False
    monkeypatch.setenv(setting.upper(), "true")
    assert getattr(cfg_module.Settings(), setting) is True
    monkeypatch.setenv(setting.upper(), "false")
    assert getattr(cfg_module.Settings(), setting) is False


@pytest.mark.parametrize("current, earlier", [("Admins", ""), ("", "Admins"), ("Admins", " admins ")])
def test_sso_admin_groups_accepts_its_earlier_name(current, earlier):
    from app.config import Settings

    value = Settings(litellm_master_key="sk-test", jwt_secret="x" * 32, sso_admin_groups=current, admin_groups=earlier)
    assert value.admin_groups_set == {"admins"}


def test_different_groups_under_both_names_are_refused():
    from app.config import Settings

    with pytest.raises(ValueError, match="renamed to sso_admin_groups"):
        Settings(litellm_master_key="sk-test", jwt_secret="x" * 32, sso_admin_groups="Admins", admin_groups="Former")


@pytest.mark.parametrize(
    "variable, value, expected", [("SSO_ADMIN_GROUPS", "", set()), ("SSO_ADMIN_GROUPS", "New", {"new"}), ("ADMIN_GROUPS", "", set())]
)
@pytest.mark.parametrize("yaml_name", ["admin_groups", "sso_admin_groups"])
def test_admin_groups_from_the_environment_win_over_yaml_under_either_name(monkeypatch, variable, value, expected, yaml_name):
    from app import config

    for name in ("SSO_ADMIN_GROUPS", "ADMIN_GROUPS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "_load_yaml_config", lambda: {yaml_name: "Legacy"})
    assert config.Settings(litellm_master_key="sk-test", jwt_secret="x" * 32).admin_groups_set == {"legacy"}
    monkeypatch.setenv(variable, value)
    assert config.Settings(litellm_master_key="sk-test", jwt_secret="x" * 32).admin_groups_set == expected
