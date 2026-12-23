# Configuration reference

For custom organizational levels, lowest-team key assignment, inherited key
allowances, and ancestor usage tracking, see [Organization hierarchy](organization.md).
`organizationHierarchy` is a top-level Helm value. Direct deployments accept
the same YAML block or JSON in `ORGANIZATION_HIERARCHY` (default `{"levels":[]}`).
Alternatively, set `organization_hierarchy_file` / `ORGANIZATION_HIERARCHY_FILE`
(default empty) to a UTF-8 JSON file containing that same hierarchy value.
Relative paths resolve against `backend/`, not the working directory. Files load
once during startup; restart after editing. Missing, unreadable, malformed, or
invalid files fail startup with the path and validation error. Nonempty inline
`levels` and a file path cannot be combined; the default empty hierarchy is allowed.
Settings precedence remains constructor values, environment, YAML, then file secrets.
An empty file setting preserves inline YAML and environment JSON behavior.
For Helm, use top-level `organizationHierarchyFile`; see [file setup](organization.md#json-file-input).

LiteGate reads `config.yaml` and environment variables. Environment variables
take precedence and use uppercase names; for example, `management_api_key`
becomes `MANAGEMENT_API_KEY`.

Start from [`deploy/docker-compose/config.yaml`](../deploy/docker-compose/config.yaml)
for Docker Compose or [`.env.example`](../.env.example) for local development.
The bundled Docker and Helm files list only the settings most installations
need; add any other setting from this page when you need it.

## Helm values

Every setting on this page goes under `config` in camelCase: `logo_url` becomes
`config.logoUrl`. The exception is `oidc_require_team_mapping`, which is
`config.ssoRequireTeamMapping`. `organizationHierarchy` and
`organizationHierarchyFile` stay at the top level, as does
[`budgetWindows`](#budget-windows-nightly). A setting you leave out uses
the default listed here. Sync, analytics and key-rotation timing settings are in
[governance and analytics](governance-and-analytics.md#configuration-parity).

The chart also accepts these top-level values, which its `values.yaml` does not list:

| Value | Default | Purpose |
| --- | --- | --- |
| `nameOverride`, `fullnameOverride` | empty | Kubernetes resource names |
| `resources`, `nodeSelector`, `tolerations`, `affinity` | empty | Pod resources and scheduling |
| `extraVolumes`, `extraVolumeMounts` | empty | Additional pod volumes |
| `extraObjects` | empty | Additional Kubernetes resources, such as an OpenShift Route |
| `customCA` | empty | [CA bundle](../DEPLOYMENT.md#custom-cas-and-additional-resources) from a ConfigMap or Secret |
| `organizationHierarchyFile` | empty | [Hierarchy JSON](organization.md#json-file-input) from a ConfigMap |
| `persistence.accessMode` | `ReadWriteOnce` | Access mode of the created volume claim |

## Core and authentication settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `litellm_url` | `http://localhost:4000` | LiteLLM proxy and management URL |
| `litellm_master_key` | required | LiteLLM administrator key |
| `litellm_enterprise_enabled` | `false` | Manually expose per-model key budgets; requires a licensed LiteLLM Enterprise proxy |
| `ssl_verify` | `true` | Verify certificates on outgoing LiteLLM and SSO HTTPS connections |
| `jwt_secret` | required | Portal-session signing secret |
| `jwt_previous_secrets` | empty | Comma-separated prior session secrets accepted only for verification during rotation |
| `jwt_algorithm` | `HS256` | Portal-session signing algorithm |
| `jwt_expire_minutes` | `1440` | Portal-session lifetime |
| `root_url` | `http://localhost` | Public LiteGate URL |
| `cors_origins` | local origins | Comma-separated browser origins |
| `oidc_issuer_url` | empty | OIDC provider; empty disables OIDC mode |
| `oidc_client_id` | empty | OIDC client ID |
| `oidc_client_secret` | empty | OIDC client secret |
| `oidc_redirect_uri` | empty | Registered callback URI |
| `oidc_scopes` | `openid email profile` | Space-separated requested scopes |
| `oidc_authorization_endpoint` | empty | Manual authorization endpoint; set with the token and JWKS endpoints to bypass discovery |
| `oidc_token_endpoint` | empty | Manual token endpoint; set with the authorization and JWKS endpoints |
| `oidc_jwks_uri` | empty | Manual signing-key endpoint; set with the authorization and token endpoints |
| `oidc_groups_claim` | `groups` | Group path in the verified ID token or generic UserInfo; dot notation supported |
| `oidc_group_team_mapping` | `{}` | SSO group to existing LiteLLM team ID or team-ID list |
| `oidc_require_team_mapping` | `false` | Deny SSO login when no configured team matches and no default team is set |
| `sso_default_team_id` | empty | Existing LiteLLM team added to every SSO user in addition to group-mapped teams |
| `inherit_litellm_admin` | `false` | Grant LiteGate admin access to a matching full LiteLLM `proxy_admin` |
| `admin_emails` | empty | Comma-separated SSO administrator emails |
| `sso_admin_groups` | empty | Comma-separated SSO administrator groups; `admin_groups`, its earlier name, still works |
| `local_auth_username` | empty | Bootstrap administrator username |
| `local_auth_password` | empty | Bootstrap administrator password |
| `local_users_enabled` | `true` | Allow administrator-created local accounts and show their administration page |
| `local_users_db_path` | `data/litegate.db` | SQLite account database path |
| `audit_retention_days` | `90` | Days to retain audit events before automatic cleanup |
| `audit_cleanup_batch_size` | `1000` | Maximum expired audit rows removed per new audit event |
| `management_api_key` | empty | Trusted-agent administrator credential for `/api/v1` |

The management key grants administrator access, including administrator-only
bulk key editing. It is not a user credential or a scoped token.

LiteLLM administrator status is used only when `inherit_litellm_admin` is
enabled. It recognizes the full `proxy_admin` role; read-only, organization, and
team administrator roles are not promoted to installation-wide LiteGate admin.
Otherwise, SSO administrators come from `admin_emails` or `sso_admin_groups`, and a
local account must have LiteGate's `admin` role. Team mapping never grants
administrator access.

OIDC discovery is used by default. Providers that do not expose usable discovery
metadata can instead set all three manual endpoint settings. Partial manual
configuration is rejected at startup so login cannot silently mix modes.

### Generic OAuth SSO

Generic mode authenticates through the configured UserInfo endpoint using the
access token returned by the token endpoint. Configure all five required
credentials/endpoints and leave the OIDC issuer and manual endpoints blank.
Incomplete or conflicting configuration is rejected at startup. Provider and
callback URLs require HTTPS; HTTP is permitted only for localhost development.

| Setting | Default | Purpose |
| --- | --- | --- |
| `generic_client_id` | empty | Required OAuth client ID |
| `generic_client_secret` | empty | Required OAuth client secret |
| `generic_authorization_endpoint` | empty | Required authorization endpoint |
| `generic_token_endpoint` | empty | Required token endpoint |
| `generic_userinfo_endpoint` | empty | Required authenticated UserInfo endpoint |
| `generic_redirect_uri` | empty | Callback override; empty uses `root_url` + `/api/auth/callback` |
| `generic_scope` | `openid profile email` | Space-separated requested scopes |
| `generic_user_id_attribute` | `sub` | Stable user ID field in UserInfo; dot notation supported |
| `generic_user_email_attribute` | `email` | Email field in UserInfo; dot notation supported |
| `generic_client_use_pkce` | `false` | Enable PKCE with S256 |
| `generic_include_client_id` | `true` | Send client credentials in the token request body; `false` uses HTTP Basic |
| `generic_require_verified_email` | `true` | Reject a provided email when UserInfo explicitly reports `email_verified: false`; `false` permits it |

These settings accept their uppercase `GENERIC_*` environment equivalents,
including LiteLLM's endpoint and user-attribute names. Environment variables
override YAML. `generic_redirect_uri` is LiteGate's callback override, and
`root_url` is its public base URL; LiteLLM's `PROXY_BASE_URL` is not used.

See [generic SSO setup](authentication.md#generic-oauth-sso) for a YAML example,
provider limitations, and the supported compatibility scope.

### Outgoing HTTPS certificate verification

`ssl_verify` (`SSL_VERIFY`, Helm `config.sslVerify`) defaults to `true` for
LiteLLM requests and SSO discovery, token, JWKS, and UserInfo requests. Set it
to `false` to skip server certificate verification. HTTPS remains encrypted,
but the server's identity is no longer authenticated. Prefer a trusted CA bundle
(`SSL_CERT_FILE`, or Helm `customCA`) for private certificates. This setting
does not change the portal's ingress TLS or the HTTPS requirement for generic
SSO URLs. Restart LiteGate after changing it.

### Audit-history retention

Audit events are retained for 90 days by default. When LiteGate records a new
audit event, it removes up to `audit_cleanup_batch_size` events older than
`audit_retention_days` in the same SQLite transaction. This bounds cleanup work
while eventually removing expired history; if no audit events are written,
cleanup resumes on the next audit write. Use the verified SQLite backup
procedure in the [deployment guide](../DEPLOYMENT.md#backup-and-restore) before
the retention period when longer-term archival is required.

### SSO team mapping

Use a YAML object in `config.yaml`. A group may map to one existing LiteLLM team
or several:

```yaml
oidc_groups_claim: "realm_access.roles"
oidc_group_team_mapping:
  Engineering: "team-engineering"
  AI-Platform:
    - "team-platform"
    - "team-shared-services"
oidc_require_team_mapping: false
```

The equivalent environment variable is a JSON object on one line:

```bash
OIDC_GROUP_TEAM_MAPPING={"Engineering":"team-engineering","AI-Platform":["team-platform","team-shared-services"]}
OIDC_REQUIRE_TEAM_MAPPING=false
```

Set `sso_default_team_id` to add every SSO user to one existing LiteLLM team in
addition to their group-mapped teams. Group-mapped teams remain first in the
list and therefore take precedence as the primary team for generated keys; the
default team becomes primary only when no group matches.

Group names match case-insensitively. Membership sync is additive on login, and
the first matched team in configuration order becomes the primary team for new
or regenerated keys. Existing keys require regeneration or an administrator
update. Teams and their budget/model policy must already exist in LiteLLM. A
mapping error fails login; enabling `oidc_require_team_mapping` also rejects an
SSO user with no group mapping, organization-email mapping or default team. See
[Authentication and security](authentication.md#mapping-sso-groups-to-litellm-teams)
for lifecycle and removal behavior.

### Email organization mapping

Use the existing `organizationHierarchy` (`organization_hierarchy` or
`ORGANIZATION_HIERARCHY` for backend configuration). Each member's `userIds`
accepts exact existing user IDs and SSO email addresses. Email matching trims
whitespace and ignores case; existing ID matching remains exact. Authenticated SSO claims can match by email. Startup can also discover an
existing remote account as an operator assignment; local accounts require exact IDs.

Email and `ssoGroups` matches use the same single-path resolver. Compatible
ancestor matches select the deepest team and its budget policy. Conflicting
paths reject access rather than selecting one by order. Team membership, key
migration, and enforced allowances use the existing hierarchy lifecycle. A
person with conflicting or removed mappings does not fail the organization sweep
for everyone else; their key keeps its current cap until the mapping is fixed. To
free their share of the budget, block or delete their key in LiteLLM.

The first hierarchy synchronization runs beside startup: LiteGate loads its
database and hierarchy, serves requests at once, and readiness does not wait for
the pass. It then sweeps every `organization_sync_interval_seconds` (default `900`,
allowed `60`–`86400`). Changes to people's amounts wake the sweep early. A failed or
unverified pass retries after a minute, then backs off by doubling up to the
interval while the problem persists; passes are always at least 60 seconds
apart. Sign-in and key operations synchronize their own user immediately. Period
resets, newly listed explicit users and drift made directly in LiteLLM are
repaired on the next full sweep.

Exact existing user IDs take precedence, including
IDs containing `@`. Unresolved email selectors search all matching LiteLLM pages
(case-insensitive substring search), then require one normalized exact match and
a fresh lookup by actual user ID. Discovery uses at most five concurrent lookups,
100 pages of 100 users per email, a 60-second scan deadline, and existing request
timeouts. Missing users are skipped and retried; no users, keys, SSO bindings or
reservations are created by this pass.

Email discovery is an operator-configured organization assignment
(`configured_email`), not SSO identity proof. Local/admin email-only matches,
ambiguous or incomplete results, changed emails and incompatible paths are
skipped with actionable errors. Remote-derived assignments are revalidated before
every reconciliation pass; failed validation blocks policy writes and never
silently reuses the previous team. Verified SSO/local claims, including rejected
claims, remain authoritative. Subject-based login, email verification and existing
bindings are unchanged; new SSO users are provisioned keylessly only at login.

Existing keys keep their secrets, aliases, model access and spend during policy
migration. Per-user errors remain visible; finishing the first attempt does
not guarantee every remote write succeeded. Review synchronization errors and
retry after correcting upstream availability or conflicting assignments.
A large migration does not delay the health probes. Until the first pass has
verified everyone's spend, people already synchronized sign in immediately, and a
sign-in or key operation that changes a budget reads everyone's spend first; if
that read fails, no cap changes. No new backend setting is required.

In 2.15.1, `organization_mapping`, `organization_mapping_file`,
`config.organizationMapping`, and `config.organizationMappingFile` are removed.
Remove those options and optional JSON mounts. Move old `members` emails into
`userIds` of the corresponding hierarchy member; move `team_id` to
`litellmTeamId`, and express parent links through the existing `groups` bundles.
The old flat/object-based groups schema is not accepted. Nonempty removed
options fail with a migration message. Preserve the SQLite volume: existing
2.15.0 provider/subject bindings keep their canonical users, keys, spend, and
memberships. Unbound reservations require durable remote ownership evidence;
unproven pending candidates require their authenticated existing subject.
No users are deleted and no key ownership is transferred.

See [YAML example](examples/organization-hierarchy.yaml) and
[JSON hierarchy value](examples/organization-hierarchy.json). JSON is the value
of `ORGANIZATION_HIERARCHY` or the contents of `organization_hierarchy_file`;
it uses the existing hierarchy schema, not the removed standalone mapping schema.

## Budget windows (nightly)

One weekly schedule for every team in `organizationHierarchy`. Each window has
its own budget, and spend starts at $0 when a window opens. Set it as the
top-level Helm value `budgetWindows`, as the same block in `config.yaml`, or as
JSON in `BUDGET_WINDOWS`. It is empty (off) by default.

```yaml
budgetWindows:
  timezone: Europe/Berlin
  windows:
    morning:   {days: mon-fri, hours: "08:00-13:00", budget: 40}
    afternoon: {days: mon-fri, hours: "13:00-18:00", budget: 40}
    weekend:   {days: sat-sun, budget: 10}   # no hours = all day
```

- `timezone` is an IANA name such as `Europe/Berlin` or `UTC`.
- `days` are weekdays, ranges or a comma-separated mix; without it, every day.
  `hours` that end at or before their start end on the next day. Windows may not
  overlap.
- `budget` is each team's default in dollars. A window without one is unlimited.
  Times that no window covers have no limit.

A team can set its own amounts in `organizationHierarchy`. A window it does not
name keeps the default:

```yaml
budget: {groupTotal: 200, windows: {morning: 15, weekend: unlimited}}
```

The default applies to teams that hold people. A team with sub-teams has a window
budget only if it sets one, and it then covers everyone below it.

### LiteLLM support

Windows need a LiteLLM with scheduled team budgets
([BerriAI/litellm#56337](https://github.com/BerriAI/litellm/pull/56337), not yet in
a release). At startup LiteGate tests the feature itself, not the version: it
creates a temporary team `litegate-window-probe-…`, reads it back and deletes it.
Patched images therefore work.

| LiteLLM | What applies |
| --- | --- |
| Supports windows | Windows replace `groupTotal`, `perUser` and `duration` |
| Does not support them | LiteGate starts normally, logs a warning, ignores the windows and uses `groupTotal`, `perUser` and `duration`. The warning names teams that have no budget limit then |
| Cannot be reached | LiteGate starts with the last known answer and tests again every minute |

Keep `groupTotal` configured as the fallback. After upgrading LiteLLM, restart
LiteGate so that it tests again.

### How limits apply

- LiteLLM stops each team at its window budget. LiteGate enforces parent teams'
  windows and people's shares through key caps about once a minute, so spend can
  go slightly over those. Run a single replica.
- An amount changed in configuration applies at once. A changed schedule applies
  when the open window ends.
- LiteLLM teams outside `organizationHierarchy` are not touched, and
  `budgetWindows` without a hierarchy only logs a warning.

### Splitting a window among people

Until someone saves a split, a team's people share its window budget without
personal limits. Administrators and team owners split it on the Organization page,
in percent or dollars, for every window or for one:

- Someone without a share gets an equal one (the budget divided by the number of
  people). **Reset to equal split** gives everyone that.
- Shares may add up to more than 100%; the team still stops at its own budget.
- Dollars are saved as a share of the window they were entered for. For every
  window, that is the open window or the next one with a limit.
- An unlimited window has no personal limits.
- Owners cannot change the team's window budget or raise their own share.

While windows are on, splits replace the amounts set per person. Those amounts are
kept and apply again when windows are off.

## Key defaults

### Per-model key budgets (LiteLLM Enterprise)

LiteGate hides per-model budget editing by default. To enable it, first activate
a valid [LiteLLM Enterprise license](https://docs.litellm.ai/docs/enterprise/activate)
on your LiteLLM proxy, then set this in the **LiteGate** environment and restart:

```dotenv
LITELLM_ENTERPRISE_ENABLED=true
```

For Docker Compose's mounted `config.yaml`, set
`litellm_enterprise_enabled: true`. For Helm, set
`config.litellmEnterpriseEnabled=true` (default `false`), for example with
`helm upgrade --install litegate deploy/helm/litegate --set config.litellmEnterpriseEnabled=true`
alongside your usual values and credentials. Environment variables take
precedence over YAML.

This is a manual feature switch: LiteGate does not detect or activate an
Enterprise license. LiteLLM remains responsible for license validation and budget
enforcement. Enabling the switch without a valid upstream license does not grant
Enterprise functionality; failed updates are reported per key. Turning it off
hides the editor and rejects new per-model budget API writes, including clears;
it does not remove existing upstream limits.

In **Key policies**, select keys, enable **Replace per-model budgets**, and add a
row such as model `claude-opus`, amount `25`, period `2h`. Use your exact LiteLLM
model alias. Each model's spend counts toward the overall key budget as well as
its own limit. The model's period is independent of the overall key reset; the
earliest exhausted applicable budget blocks requests. LiteLLM controls when
windows begin and reset. This configures selected existing keys, not defaults for
future keys.

Self-service key regeneration returns HTTP 409 while a key has per-model
budgets, even if this feature switch is later turned off. LiteGate cannot safely
carry LiteLLM's per-model usage windows to a replacement token. An administrator
must handle rotation in LiteLLM with the existing usage limits accounted for.
No key is renamed, created, or revoked by a rejected regeneration.

Replacement overwrites the entire per-model mapping on each selected key. All
omitted models lose their separate limit; removing every row clears all
per-model limits. An unchecked replacement option leaves them untouched. Amounts
must be strictly positive USD; periods are positive integers followed by `s`,
`m`, `h`, or `d`. The API accepts at most 100 models. See the [bulk API contract](../API.md).
Zero is rejected by the editor and API because LiteLLM treats a zero model budget
as unlimited. To deny access, change the key's allowed models. To remove a model
limit, omit it from the replacement mapping.

The public demo exposes this editor with synthetic data only and never connects
to a real LiteLLM instance.

### Optional API key storage

Key secrets are shown only at creation by default. Set `save_api_keys_in_db: true`
in Docker Compose's `config.yaml`, `SAVE_API_KEYS_IN_DB=true` as an environment
variable, or `config.saveApiKeysInDb: true` in Helm values to retain full API keys
in LiteGate's existing SQLite database (`local_users_db_path`). The default is
`false`.

When enabled, **Show API key** replaces **Regenerate key** for keys with a stored
copy. Owners can reveal their own keys, and administrators can reveal keys from
the installation key list. Keys created before enabling storage, or outside
LiteGate, have no recoverable copy; owners must regenerate them once to save a
replacement. Revealing a key does not rotate it or reset its spend. While
enforced organization budgets apply (whenever `organizationHierarchy` is
configured), a managed key cannot be replaced, so the page explains this instead of offering
**Regenerate key**; the existing key keeps working.

Stored secrets are plaintext, so the database, its volume, and its backups contain
usable credentials. Keep the existing persistent volume and restrict access to
it and its backups. Disabling the setting stops saving and revealing keys but
does not erase previously stored copies. Deleting or regenerating a key through
LiteGate removes its stored copy; reveal requests also verify the key still
exists in LiteLLM. If SQLite cleanup fails after successful revocation, LiteGate
logs a warning and preserves the working replacement. A revoked copy can remain
in SQLite but cannot be revealed. Secrets are fetched only on demand, excluded from key listings
and audit events, and returned with `Cache-Control: no-store`.

### Generated-key policy

These values are applied when LiteGate creates a key. Leave an optional setting
unset to use the corresponding LiteLLM default.

```yaml
key_max_budget: 25.0
key_budget_duration: "30d"
key_models:
  - gpt-4o-mini
key_duration: "90d"
key_tpm_limit: 100000
key_rpm_limit: 100
key_max_parallel_requests: 10
key_team_id: "team-id"
```

| Setting | Default | Purpose |
| --- | --- | --- |
| `key_max_budget` | unset | Maximum spend per generated key |
| `key_budget_duration` | unset | Budget reset period, such as `30d` |
| `key_models` | `[]` | Allowed model names |
| `key_duration` | unset | Generated key lifetime, such as `90d` |
| `key_tpm_limit` | unset | Tokens-per-minute limit |
| `key_rpm_limit` | unset | Requests-per-minute limit |
| `key_max_parallel_requests` | unset | Positive integer limiting simultaneous requests per generated key |
| `key_team_id` | unset | Fallback LiteLLM team for generated keys without an SSO-mapped primary team |

Set `key_max_parallel_requests` in YAML, `KEY_MAX_PARALLEL_REQUESTS` in the
environment, or `config.keyMaxParallelRequests` in Helm. It applies to newly
created and regenerated keys, including organization-managed keys. Omit it to
leave LiteLLM's default in effect; zero and negative values are invalid. Existing
keys are unchanged until regenerated. LiteLLM enforces the limit; this is a
per-key concurrency setting, separate from requests per minute. For a
deployment-wide policy, LiteLLM also supports
[key-generation defaults and upper bounds](https://docs.litellm.ai/docs/proxy/virtual_keys#default-keygenerate-params).

For one individual allowance per user, configure `key_max_budget` (and optionally
`key_budget_duration`) and leave LiteLLM personal-user and team-member budget
defaults unset. Keep shared team budgets configured as desired. LiteGate does
not copy the key budget onto the user, but upstream defaults can independently
introduce user/member caps. Sending an unset budget during user creation does
not reliably override those defaults.

Administrators can override supported settings later with the portal bulk editor
or `PATCH /api/v1/keys/bulk`. Normal users cannot bulk-edit keys. See
[Features and access model](features.md#administrator-only-bulk-editing).

Regeneration carries the accumulated spend from the old credential into its
replacement. This prevents users from refreshing a per-key allowance by rotating
the key. LiteLLM also tracks spend at user and team scope; configure those budgets
as an additional shared ceiling when a person may own keys outside LiteGate.

## Portal integration settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `logo_url` | empty | Shared login-page and portal logo: HTTPS image URL or served path |
| `login_text` | empty | Plain text below the login title; empty keeps the default subtitle |
| `my_key_text` | empty | Independent plain text below My key actions; empty hides it |
| `litellm_ui_url` | empty | Full browser-accessible LiteLLM model-hub URL; used as configured |
| `setup_guide_url` | empty | Your own guide for using a key; adds **Setup guide** to the My key top bar; empty hides it |
| `support_ticket_url` | empty | Support button destination |

Set `litellm_ui_url` to the complete destination, for example
`https://litellm.example.com/ui/model_hub` (Helm: `config.litellmUiUrl`).
LiteGate does not append a path or change query strings or fragments. Leave it
empty to hide the button. When upgrading from a version that appended
`/ui/model_hub_table`, replace any base-only URL with your desired full link.

### Login-page customization

Set `login_text` to replace the subtitle below the **LiteGate** login title and
`logo_url` to replace the login icon. The same logo also appears in the signed-in
portal. Both settings are optional: an empty or whitespace-only `login_text`
keeps **Sign in to your LiteLLM access portal**, and an empty `logo_url` keeps the
default LiteGate mark (an arched gateway with a key slot). The page title,
sign-in methods, and access rules stay the same.
The logo fills the same rounded square tile as the default mark on the sign-in
page and in the sidebar, and it also becomes the browser-tab icon. A square
image with its own background fits best; wider images are cropped to the square.

Use these backend settings in `config.yaml` (for Docker Compose, edit
`deploy/docker-compose/config.yaml`):

```yaml
login_text: |
  Welcome to Example's AI portal.
  Sign in with your work account to manage your API keys.
logo_url: "https://images.example.com/logo.svg"
```

Text is rendered as plain text, with line breaks preserved and long lines
wrapped. HTML and Markdown appear literally; links in the text are not made
clickable. Login customization is public through `GET /api/auth/config`, so use
only information appropriate for unauthenticated visitors.

Environment variables take precedence over YAML. For a single-line message:

```dotenv
LOGIN_TEXT="Welcome to Example's AI portal. Sign in with your work account."
LOGO_URL=https://images.example.com/logo.svg
```

Set environment variables in the backend process or container; these are runtime
settings and require no frontend rebuild. An explicitly empty `LOGIN_TEXT` or
`LOGO_URL` overrides a YAML value and restores that setting's default appearance.
Restart the backend after changing configuration, then reload the login page.
For the repository's Compose deployment, recreate the container to apply changes:

```bash
docker compose -f deploy/docker-compose/docker-compose.yml up -d --force-recreate
```

For Helm, place the values in your override file and use your usual upgrade
command. The chart injects them as `LOGIN_TEXT` and `LOGO_URL`:

```yaml
config:
  loginText: |
    Welcome to Example's AI portal.
    Sign in with your work account.
  logoUrl: "https://images.example.com/logo.svg"
```

Restart the deployment after the upgrade so the backend reads the updated
ConfigMap environment. For a release named `litegate` in the current namespace:

```bash
helm upgrade --install litegate deploy/helm/litegate -f values-custom.yaml
kubectl rollout restart deployment/litegate
```

The logo must be an image that the visitor's browser can fetch before sign-in.
Use HTTPS or a same-origin served path such as `/logo.svg`; the shipped content
security policy allows same-origin, HTTPS, and data images, and blocks external
HTTP images. Use a trusted image host because browsers request external images
directly. A filesystem path on the server is not a browser URL.

To bundle a logo in a source build, put the image at
`frontend/public/logo.svg`, set `logo_url: "/logo.svg"`, and rebuild the frontend
or Docker image. For a prebuilt container, serve the image from an HTTPS host or
mount it read-only into the image's nginx static directory, for example
`./logo.svg:/usr/share/nginx/html/logo.svg:ro` in the Compose service's `volumes`.
Set `logo_url: "/logo.svg"` and recreate the container. Keep the image available
at that path; configuring a URL does not upload or copy a file. See the
[deployment guide](../DEPLOYMENT.md) for the deployment workflows.

### My key guidance

Set `my_key_text` to display guidance below the **Create API key** button on
**My key**. The message remains below the action area after key creation and
when stored-key mode hides regeneration. It is independent of `login_text`,
which appears only on the login page.

In Docker Compose's `config.yaml`:

```yaml
my_key_text: |
  Keep this key private and use it only for approved work.
  Contact the platform team if you need help.
```

The environment equivalent is `MY_KEY_TEXT`; environment values override YAML.
For Helm, use:

```yaml
config:
  myKeyText: |
    Keep this key private and use it only for approved work.
    Contact the platform team if you need help.
```

Empty or whitespace-only values hide the message, and an explicitly empty
environment value overrides YAML. Text preserves line breaks and wraps long
lines; HTML and Markdown are displayed literally. The setting is returned by
the public `GET /api/portal-config` endpoint, so keep its contents suitable for
unauthenticated visitors even though My key requires sign-in. It does not
change any key policy or permission.

Restart the backend or recreate the Compose container, then reload the page.
For Helm, upgrade your values and restart the deployment as described above.
No frontend rebuild is needed to change the message.

## Minimal production-shaped example

```yaml
litellm_url: "https://litellm.internal.example"
litellm_master_key: "replace-me"
jwt_secret: "replace-with-at-least-32-random-characters"
root_url: "https://litegate.example.com"

oidc_issuer_url: "https://accounts.example.com"
oidc_client_id: "litegate"
oidc_client_secret: "replace-me"
oidc_redirect_uri: "https://litegate.example.com/api/auth/callback"

sso_admin_groups: "litegate-admins"
oidc_group_team_mapping:
  Engineering: "team-engineering"
oidc_require_team_mapping: true
management_api_key: "replace-with-a-separate-long-random-secret"
```

Do not commit real credentials. Store configuration and secrets using the
controls appropriate to the deployment platform. Continue with
[Authentication and security](authentication.md) or the
[deployment guide](../DEPLOYMENT.md).

### Rotate the session secret without signing everyone out

Move the current value to `jwt_previous_secrets`, install a new random
`jwt_secret`, and restart LiteGate. New sessions use only the new secret while
existing sessions continue to verify with the prior value. After the configured
`jwt_expire_minutes` has elapsed, remove the prior value and restart again.
Never reuse a previous secret for signing new sessions.


## Scoped access and hourly analytics

See [governance and analytics configuration](governance-and-analytics.md) for the
matching Helm, Docker/YAML and environment settings, SSO-only database persistence,
license-independent group roles, hourly snapshots, and opt-in budget proposals.
