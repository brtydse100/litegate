import json
import os
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from app.budget_windows import BudgetWindows
from app.organization import OrganizationHierarchy

_BACKEND_DIR = Path(__file__).resolve().parent.parent  # …/backend/


def _load_yaml_config() -> dict:
    """Read the first project config file without mutating process state."""
    try:
        import yaml
    except ImportError:
        return {}

    for candidate in [_BACKEND_DIR / "config.yaml", _BACKEND_DIR.parent / "config.yaml"]:
        if candidate.exists():
            data = yaml.safe_load(candidate.read_text()) or {}
            if not isinstance(data, dict):
                raise ValueError(f"Configuration root must be a mapping: {candidate}")
            return {key: value for key, value in data.items() if value is not None}
    return {}


class YamlConfigSettingsSource(PydanticBaseSettingsSource):
    """Pydantic settings source with environment variables taking precedence."""

    def get_field_value(self, field: FieldInfo, field_name: str):
        data = _load_yaml_config()
        value = data.get(field_name)
        return value, field_name, False

    def __call__(self) -> dict:
        data = _load_yaml_config()
        _reject_removed_mapping(data)
        # The environment wins over YAML whichever of the two names each one uses.
        if any(name.lower() in _ADMIN_GROUP_NAMES for name in os.environ):
            data = {key: value for key, value in data.items() if key not in _ADMIN_GROUP_NAMES}
        if isinstance(data.get("key_models"), list):
            data["key_models"] = json.dumps(data["key_models"])
        if "organizationHierarchy" in data:
            data["organization_hierarchy"] = data.pop("organizationHierarchy")
        if "budgetWindows" in data:
            data["budget_windows"] = data.pop("budgetWindows")
        return data


_ADMIN_GROUP_NAMES = ("sso_admin_groups", "admin_groups")

# Settings removed with leaf-only organization teams, and what replaces each.
_REMOVED_SETTINGS = {
    "organization_access_designations": "declare owners: on organization groups",
    "organization_group_admins": "declare owners: on organization groups",
    "organization_cleanup_enabled": "remove it; cleanup of retired organization teams is always on",
    "hierarchical_budgets_enabled": "remove it; budget planning is available whenever organizationHierarchy is configured",
    "hierarchical_budgets_enforced": "remove it; organization budgets are enforced whenever organizationHierarchy is configured",
}


def _reject_removed_mapping(data: dict) -> None:
    for key in ("organization_mapping", "organization_mapping_file"):
        value = data.get(key) or os.environ.get(key.upper())
        if value and value != "{}":
            raise ValueError(f"{key} was removed in 2.15.1; migrate email assignments to organizationHierarchy.levels[].groups[].members[].userIds")
    for key, replacement in _REMOVED_SETTINGS.items():
        if key in data or key.upper() in os.environ:
            raise ValueError(f"{key} ({key.upper()}) was removed; {replacement}")


def _names(value: str) -> set[str]:
    return {name.strip().casefold() for name in value.split(",") if name.strip()}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")
    litellm_url: str = "http://localhost:4000"
    litellm_master_key: str
    litellm_enterprise_enabled: bool = False
    ssl_verify: bool = True

    oidc_issuer_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = ""
    oidc_scopes: str = "openid email profile"
    oidc_authorization_endpoint: str = ""
    oidc_token_endpoint: str = ""
    oidc_jwks_uri: str = ""
    generic_client_id: str = ""
    generic_client_secret: str = ""
    generic_authorization_endpoint: str = ""
    generic_token_endpoint: str = ""
    generic_userinfo_endpoint: str = ""
    generic_redirect_uri: str = ""
    generic_scope: str = "openid profile email"
    generic_user_id_attribute: str = "sub"
    generic_user_email_attribute: str = "email"
    generic_client_use_pkce: bool = False
    generic_include_client_id: bool = True
    generic_require_verified_email: bool = True
    oidc_groups_claim: str = "groups"
    oidc_group_team_mapping: dict[str, str | list[str]] = Field(default_factory=dict)
    oidc_require_team_mapping: bool = False
    sso_default_team_id: str = ""
    organization_hierarchy: OrganizationHierarchy = Field(default_factory=OrganizationHierarchy)
    organization_hierarchy_file: str = ""
    # One schedule for every organization team; ignored when LiteLLM has no scheduled team budgets.
    budget_windows: Optional[BudgetWindows] = None
    inherit_litellm_admin: bool = False

    jwt_secret: str
    jwt_previous_secrets: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440

    key_max_budget: Optional[float] = None
    key_budget_duration: Optional[str] = None
    key_models: str = "[]"
    key_tpm_limit: Optional[int] = None
    key_rpm_limit: Optional[int] = None
    key_max_parallel_requests: Optional[int] = Field(default=None, ge=1)
    key_duration: Optional[str] = None
    key_team_id: Optional[str] = None
    save_api_keys_in_db: bool = False
    # Full organization sweep cadence; sign-ins and budget edits sync sooner.
    organization_sync_interval_seconds: int = Field(default=900, ge=60, le=86_400)
    analytics_enabled: bool = True
    analytics_retention_days: int = Field(default=90, ge=1, le=366)
    analytics_batch_concurrency: int = Field(default=5, ge=1, le=20)
    # Seconds a member's old key stays paused before its spend is copied;
    # match LiteLLM's proxy_batch_write_at (10 seconds by default) plus a margin.
    key_rotation_settle_seconds: float = Field(default=12, ge=0, le=120)

    root_url: str = "http://localhost"
    cors_origins: str = "http://localhost,http://localhost:5173,http://localhost:3000"

    local_auth_username: Optional[str] = None
    local_auth_password: Optional[str] = None
    local_users_enabled: bool = True
    local_users_db_path: str = "data/litegate.db"
    audit_retention_days: int = Field(default=90, ge=1)
    audit_cleanup_batch_size: int = Field(default=1000, ge=1, le=10_000)
    admin_emails: str = ""
    sso_admin_groups: str = ""
    admin_groups: str = ""  # Earlier name of sso_admin_groups; still accepted.
    management_api_key: Optional[str] = None

    support_ticket_url: str = ""
    logo_url: str = ""
    login_text: str = ""
    my_key_text: str = ""
    litellm_ui_url: str = ""
    setup_guide_url: str = ""

    @model_validator(mode="before")
    @classmethod
    def reject_removed_mapping(cls, data):
        _reject_removed_mapping(data)
        return data

    @model_validator(mode="after")
    def load_organization_hierarchy_file(self):
        if not self.organization_hierarchy_file:
            return self
        if self.organization_hierarchy.levels:
            raise ValueError("Configure either organization_hierarchy or organization_hierarchy_file, not both")
        path = Path(self.organization_hierarchy_file)
        if not path.is_absolute():
            path = _BACKEND_DIR / path
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            self.organization_hierarchy = OrganizationHierarchy.model_validate(value)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Invalid organization_hierarchy_file {path}: {exc}") from exc
        return self

    @field_validator("budget_windows", mode="before")
    @classmethod
    def empty_budget_windows(cls, value):
        return value or None

    @model_validator(mode="after")
    def validate_window_names(self):
        if self.budget_windows is not None:
            for node in self.organization_hierarchy.nodes.values():
                unknown = sorted(node.member.budget.windows.keys() - self.budget_windows.windows.keys())
                if unknown:
                    raise ValueError(f"{'/'.join(node.path)} sets budgets for windows that budgetWindows does not define: {', '.join(unknown)}")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        return (
            init_settings,
            env_settings,
            YamlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )

    @property
    def local_auth_enabled(self) -> bool:
        return bool(self.local_auth_username and self.local_auth_password)

    @model_validator(mode="after")
    def validate_manual_oidc_endpoints(self):
        endpoints = (
            self.oidc_authorization_endpoint,
            self.oidc_token_endpoint,
            self.oidc_jwks_uri,
        )
        if any(endpoints) and not all(endpoints):
            raise ValueError("OIDC_AUTHORIZATION_ENDPOINT, OIDC_TOKEN_ENDPOINT, and OIDC_JWKS_URI must be configured together")
        return self

    @property
    def oidc_manual_endpoints_enabled(self) -> bool:
        return bool(self.oidc_authorization_endpoint)

    @model_validator(mode="after")
    def validate_generic_sso(self):
        required = (
            self.generic_client_id,
            self.generic_client_secret,
            self.generic_authorization_endpoint,
            self.generic_token_endpoint,
            self.generic_userinfo_endpoint,
        )
        if not any(required):
            return self
        if not all(value.strip() for value in required):
            raise ValueError("Generic SSO requires client ID, client secret, authorization, token, and UserInfo endpoints together")
        if self.oidc_issuer_url or self.oidc_manual_endpoints_enabled:
            raise ValueError("Configure either generic SSO or OIDC, not both")
        for endpoint in (*required[2:], self.generic_callback_uri):
            url = urlparse(endpoint)
            local = url.hostname in {"localhost", "127.0.0.1", "::1"}
            if not url.hostname or url.username or url.password or url.fragment or (url.scheme != "https" and not (local and url.scheme == "http")):
                raise ValueError("Generic SSO URLs require HTTPS (HTTP is allowed only on localhost) and no credentials or fragments")
        if any(
            not field.strip() or any(not segment for segment in field.split("."))
            for field in (self.generic_user_id_attribute, self.generic_user_email_attribute)
        ):
            raise ValueError("Generic SSO user attributes must be nonempty field paths")
        return self

    @property
    def generic_sso_enabled(self) -> bool:
        return bool(self.generic_authorization_endpoint)

    @property
    def sso_enabled(self) -> bool:
        return self.generic_sso_enabled or bool(self.oidc_issuer_url)

    @property
    def generic_callback_uri(self) -> str:
        return self.generic_redirect_uri or f"{self.root_url.rstrip('/')}/api/auth/callback"

    @property
    def admin_emails_set(self) -> set[str]:
        return {email.strip().lower() for email in self.admin_emails.split(",") if email.strip()}

    def is_admin_email(self, email: str) -> bool:
        return bool(email) and email.strip().lower() in self.admin_emails_set

    @property
    def jwt_verification_secrets(self) -> List[str]:
        """Current signing secret followed by prior verification-only secrets."""
        values = [self.jwt_secret, *self.jwt_previous_secrets.split(",")]
        secrets: List[str] = []
        for value in values:
            secret = value.strip()
            if secret and secret not in secrets:
                secrets.append(secret)
        return secrets

    @property
    def admin_groups_set(self) -> set[str]:
        return _names(self.sso_admin_groups) or _names(self.admin_groups)

    @model_validator(mode="after")
    def validate_admin_groups(self):
        current, earlier = _names(self.sso_admin_groups), _names(self.admin_groups)
        if current and earlier and current != earlier:
            raise ValueError("admin_groups was renamed to sso_admin_groups; they list different groups, so remove admin_groups")
        return self

    def oidc_groups(self, claims: dict) -> list[str]:
        """Read the configured (optionally dotted) OIDC groups claim."""
        value: object = claims
        for segment in self.oidc_groups_claim.split("."):
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(segment)

        raw_groups = [value] if isinstance(value, str) else value if isinstance(value, list) else []
        groups: list[str] = []
        seen: set[str] = set()
        for raw_group in raw_groups:
            group = str(raw_group).strip()
            normalized = group.casefold()
            if group and normalized not in seen:
                seen.add(normalized)
                groups.append(group)
        return groups

    def mapped_team_ids(self, claims: dict) -> list[str]:
        """Resolve SSO groups to team IDs in mapping declaration order."""
        claimed_groups = {group.casefold() for group in self.oidc_groups(claims)}
        team_ids: list[str] = []
        seen: set[str] = set()
        for configured_group, configured_team_ids in self.oidc_group_team_mapping.items():
            if configured_group.strip().casefold() not in claimed_groups:
                continue
            values = [configured_team_ids] if isinstance(configured_team_ids, str) else configured_team_ids
            for raw_team_id in values:
                team_id = raw_team_id.strip()
                if team_id and team_id not in seen:
                    seen.add(team_id)
                    team_ids.append(team_id)
        return team_ids

    def is_admin_identity(self, email: str, claims: dict) -> bool:
        if self.is_admin_email(email):
            return True
        groups = {group.casefold() for group in self.oidc_groups(claims)}
        return bool(groups & self.admin_groups_set)

    @property
    def key_models_list(self) -> List[str]:
        try:
            parsed = json.loads(self.key_models)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",")]

    @property
    def security_warnings(self) -> List[str]:
        """Return actionable deployment warnings without making local development fail."""
        warnings: List[str] = []
        normalized_secret = self.jwt_secret.strip().casefold()
        if len(self.jwt_secret) < 32 or "change-me" in normalized_secret or normalized_secret == "changeme":
            warnings.append("JWT_SECRET should be a unique random value of at least 32 characters.")
        previous_secrets = [value.strip() for value in self.jwt_previous_secrets.split(",") if value.strip()]
        if any(len(secret) < 32 or "change-me" in secret.casefold() or secret.casefold() == "changeme" for secret in previous_secrets):
            warnings.append("JWT_PREVIOUS_SECRETS contains a weak or placeholder session secret.")
        if self.local_auth_enabled:
            normalized_password = (self.local_auth_password or "").strip().casefold()
            if len(self.local_auth_password or "") < 12 or normalized_password in {"changeme", "change-me", "password"}:
                warnings.append("The bootstrap local administrator password is weak or still uses a placeholder.")
        if self.management_api_key and len(self.management_api_key) < 32:
            warnings.append("MANAGEMENT_API_KEY should contain at least 32 random characters.")
        hostname = (urlparse(self.root_url).hostname or "").casefold()
        if not self.root_url.casefold().startswith("https://") and hostname not in {"localhost", "127.0.0.1", "::1"}:
            warnings.append("ROOT_URL should use HTTPS outside local development.")
        return warnings


settings = Settings()
