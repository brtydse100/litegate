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
| `oidc_require_team_mapping` | `false` | Deny SSO login when no configured team matches |
| `sso_default_team_id` | empty | Existing LiteLLM team added to every SSO user in addition to group-mapped teams |
| `inherit_litellm_admin` | `false` | Grant LiteGate admin access to a matching full LiteLLM `proxy_admin` |
| `admin_emails` | empty | Comma-separated SSO administrator emails |
| `admin_groups` | empty | Comma-separated SSO administrator groups |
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
Otherwise, SSO administrators come from `admin_emails` or `admin_groups`, and a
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
SSO user with neither a group nor organization-email mapping. See
[Authentication and security](authentication.md#mapping-sso-groups-to-litellm-teams)
for lifecycle and removal behavior.

### Email organization mapping

Use the existing `organizationHierarchy` (`organization_hierarchy` or
`ORGANIZATION_HIERARCHY` for backend configuration). Each member's `userIds`
accepts exact existing user IDs and SSO email addresses. Email matching trims
whitespace and ignores case; existing ID matching remains exact. Authenticated SSO claims can match by email. Startup can also discover an
existing remote account as an operator assignment; local accounts require exact IDs.

Email and `ssoGroups` matches use the same single-path resolver. Compatible
ancestor matches select the deepest team and its inherited budget. Conflicting
paths reject access rather than selecting one by order. Ancestor membership,
key migration, and enforced allowances use the existing hierarchy lifecycle.

Startup awaits the first hierarchy reconciliation attempt before serving requests,
then sweeps every `organization_sync_interval_seconds` (default `900`, allowed
`60`–`86400`). Budget and per-user limit edits wake the sweep early. A failed or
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
migration. Per-user errors remain visible; finishing the startup attempt does
not guarantee every remote write succeeded. Review synchronization errors and
retry after correcting upstream availability or conflicting assignments.
The Helm startup probe allows 30 minutes before liveness checks begin; installations
with larger migrations must allow more startup time. No new backend setting is
required.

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
enforced organization budgets apply (`hierarchical_budgets_enforced`), a managed
key cannot be replaced, so the page explains this instead of offering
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

For existing keys with duplicate individual caps, administrators can explicitly
select **Use key budget as the individual allowance** in the key editor. It
requires exactly one key per owner and verifies removal of personal and
team-member caps while preserving shared team budgets. This also works for
newly generated keys that inherited an upstream cap. Later external policy or
default changes may reintroduce those caps; align LiteLLM defaults with the
per-key policy rather than relying on migration alone. See
[administrator-only bulk editing](features.md#administrator-only-bulk-editing).

Administrators can override supported settings later with the portal bulk editor
or `PATCH /api/v1/keys/bulk`. Normal users cannot bulk-edit keys. See
[Features and access model](features.md#administrator-only-bulk-editing).

Regeneration carries the accumulated spend from the old credential into its
replacement. This prevents users from refreshing a per-key allowance by rotating
the key. LiteLLM also tracks spend at user and team scope; configure those budgets
as an additional shared ceiling when a person may own keys outside LiteGate.

### Scheduled team budget windows (nightly)

`team_budget_windows` (Helm `config.teamBudgetWindows`, or `TEAM_BUDGET_WINDOWS`
as JSON) defines one schedule of budget windows that every team shares. When a
window opens, the team's spend in it starts at $0 under that window's cap; when
it ends, the next window's cap applies. Outside every window there is no cap.

```yaml
team_budget_windows:
  timezone: UTC+2              # or an IANA name such as Europe/Berlin
  windows:
    - id: weekday-morning
      days: [mon, tue, wed, thu, fri]
      start: "08:00"
      end: "13:00"
      default_team_budget: 40  # every team's cap here; leave out for unlimited
    - id: weekday-afternoon
      days: [mon, tue, wed, thu, fri]
      start: "13:00"
      end: "18:00"
      default_team_budget: 40
    - id: weekend
      days: [sat, sun]         # any days: weekends, one day, every day
      start: "00:00"
      end: "00:00"             # the same start and end is a whole day
      default_team_budget: 10
  team_budget_overrides:       # only teams whose caps differ
    product:
      weekday-morning: 15
    research:
      weekend: null            # unlimited
```

- `id` names the window. It is required, unique, and made of lowercase letters,
  digits, `-` and `_`. The UI labels windows by their days and hours and shows
  the id on hover.
- `days` defaults to every day. An end at or before the start wraps past
  midnight.
- `default_team_budget` is the cap every team gets in that window. Without it,
  the window is unlimited.
- `team_budget_overrides` sets the cap for specific team IDs, listing only the
  windows that differ; `null` is unlimited. Every other window keeps its
  `default_team_budget`.

A team's cap in a window comes from, in order:

1. Its entry under `team_budget_overrides`. These are read-only in the admin UI, and API changes
   to them return `409`.
2. A custom cap or unlimited chosen in the team dialog or with the team API.
3. The window's `default_team_budget`.

`timezone` takes an IANA name (`Europe/Berlin`, `America/New_York`, `UTC`) or
a whole-hour offset from `UTC-12` to `UTC+14` (`UTC+2`, `UTC-5`). An offset is a
fixed clock that never changes for daylight saving; LiteGate uses the matching
`Etc/GMT` zone (`UTC+2` becomes `Etc/GMT-2`, since `Etc/GMT` inverts the
sign). Use an IANA name when windows should follow
daylight saving. Half-hour offsets such as `UTC+5:30` are not supported.

Startup validates the schedule (a known timezone, `HH:MM`
times, no overlapping windows) and rejects duplicate ids and `team_budget_overrides`
entries that name an unknown window.

The windows are enforced in one of two modes, chosen at every LiteGate start:

- **Native (LiteLLM with scheduled team budgets).** LiteLLM builds that include
  [BerriAI/litellm#56337](https://github.com/BerriAI/litellm/pull/56337)
  (not in a LiteLLM release yet) enforce the windows themselves. Each team's
  capped windows become `budget_limits` entries with the window's `schedule`;
  an unlimited window has no entry, and LiteGate leaves the team's own
  `max_budget` empty. LiteLLM keeps one spend counter per window period, so a
  restart or a cap change never refills a window, and the Teams page reads the
  open window's spend from LiteLLM's `budget_limits_usage`. Plain (unscheduled)
  `budget_limits` entries a team already has are kept; scheduled entries belong
  to the windows.
- **LiteGate (any other LiteLLM).** LiteGate enforces the windows itself through
  the team `max_budget` LiteLLM already enforces, as described below.

At every start LiteGate briefly creates a team named
`litegate-window-probe-<hex>` with one scheduled budget and deletes it again
(webhooks or reports watching LiteLLM teams may see it). If LiteLLM stores the schedule under its `sched:` label,
LiteGate uses native mode; if LiteLLM rejects it or drops the schedule, LiteGate
mode. The result is logged once and kept until the next start; while LiteLLM
cannot be reached, LiteGate mode applies and the check is repeated every minute.
A team changes mode only outside every window, or at the edge of a window
LiteGate has not started counting for it, so no team gets an open window's cap
twice; a team created in native mode starts native at once.
In native mode a changed cap applies at once (LiteLLM keeps the period's spend
under the same window), but a changed schedule (window days or hours) reaches a
team only once no window is open for it; until then its old scheduled entries
stay, with the new caps on the windows that did not change. If LiteGate finds
at startup that LiteLLM no longer supports scheduled budgets (for example after
a downgrade) while a native team's window is open, it fails closed: the team's
`max_budget` is set to its current spend, so it cannot spend more, until that
window ends (recorded in `litegate_window_state`, so a restart keeps it). From
the next window LiteGate enforces the windows itself. Member splits are
always applied by LiteGate at window edges, so teams with a split still need
LiteGate's window timer and a single replica in native mode.

In LiteGate mode:

- When a window opens, LiteGate records the team's spend and sets its
  `max_budget` to that spend plus the window's cap, so the team can spend
  exactly its cap in the window. An unlimited window, and the time outside every
  window, clear `max_budget`. Spend left in one window does not carry over.
- LiteGate stores the open window and the spend at its start in the team's
  LiteLLM metadata (`litegate_window_state`); there is no extra database.
  Restarting LiteGate never refills a window, and edges missed while it was
  down are applied when it starts. Until then the previous cap stays in force.
- Changing a team's cap while its window is open keeps the spend already used
  in that window, including a change from or to Unlimited.
- While windows are on they are the authority: every team's own reset period
  is cleared (organization groups included, so a group's spend on the
  Organization page becomes all-time spend), its own `max_budget` is hidden in
  the team dialog, and `max_budget`, `budget_duration` or `budget_limits` in a
  team create or update return `422`.
- LiteLLM records spend in batches, so a team can go slightly over its cap
  before it is blocked, as with any LiteLLM budget. A cap changed directly in
  LiteLLM is corrected at the next window edge, team save or restart.
- Windows never reset a team's or key's total spend, and they cap the team as a
  whole. Per-person allowances keep their own budgets and reset periods; a
  person is blocked by whichever limit they reach first.

- In the team dialog, each window offers **Config** (the configured cap),
  **Custom** (an amount) or **Unlimited**; windows that `team_budget_overrides`
  sets for the team show "Set in config for this team" instead. The team API takes the same
  choice as `window_budgets`, keyed by window id, for example
  `{"weekday-morning": 15, "weekday-afternoon": "config", "weekend": null}`.
  Custom choices are stored in the team's LiteLLM metadata under
  `litegate_window_budgets`.
- The Teams page lists every window with the one open now highlighted (or, outside
  every window, when the next one opens), with each window's budget and the
  time until the open one resets. Each team row shows only the open window:
  spend of its cap, what is left, when it resets, and a `config` or `custom`
  tag. Outside every window, the row says so and names the next window and the
  team's cap in it. The team dialog shows the cap each choice gives the team.
  While windows are on, a team's own budget and reset period are not shown.
  Organization-managed teams get the same team-level window caps on top of their
  per-user key budgets.
- At startup and at every window edge, LiteGate puts every team on the open
  window, writing only the teams that differ (in native mode, only teams that
  change mode or caps, and teams with a member split). This applies changed
  `default_team_budget` and `team_budget_overrides` values and gives teams
  created outside LiteGate (directly in LiteLLM or by the organization sync)
  their caps. Failed writes are retried every minute until the next edge. Each
  pass is audited once as `team.budget_windows_applied`. Team IDs under
  `team_budget_overrides` that LiteLLM does not have are logged as a warning.
- In LiteGate mode, scheduled `budget_limits` entries (from native mode or
  earlier nightly builds) are removed; plain `budget_limits` entries are kept.
- Removing `team_budget_windows` clears, at the next start, the `max_budget`
  and scheduled `budget_limits` LiteGate set on each team and its window state. The team's earlier budget and
  reset period are not restored.
- LiteGate runs the window timer in its own process, so run one replica (as
  production already requires).

#### Member splits

While windows are on, each team's window budget is split among its members on
the **Organization** page, in the people card of the team you open. Opening a
team of people shows its split editor directly. Opening a group with sub-teams
lists its teams (and its own direct members, if any) as collapsed sections,
nested down to the people; opening a section shows that team's editor, saved
per team. For team owners an opened team's usage report opens only from its
**Usage report** button, and closing it keeps the team and its editor open.
Administrators can also open **Member split** on the Teams page, for teams
outside the organization.

- A team's split is edited by LiteGate administrators, by organization team
  owners for their own team and every team below it, and by the team's LiteLLM
  team admins, their own share included. They cannot change the team's budget
  itself: window caps stay with administrators, and an organization group's
  budget with a parent owner or administrator.
- A split is in **percent of the window** or **dollar amounts**. A percent
  follows each window's size (60% of a $100 window is $60, of a $50 window
  $30). Switching between them clears the amounts.
- One split applies to **every window**; a window can have **its own split**
  that replaces it there. Members left empty get an equal share
  (window budget ÷ members).
- Splits may add up to more than the window budget. The team's window cap still
  applies, so once the team reaches it nobody on the team can spend until the
  next window. Unlimited windows and the time between windows have no member
  limits. The editor sums it up in one warning line; its details open on
  request, and that choice is remembered in the browser.
- Until a split is saved, only the team's window cap applies. **Reset to equal
  split** clears every amount, per-window splits included, so each member gets
  an equal share.
- Each member's limit is a LiteLLM team-member budget (`max_budget_in_team`),
  shared by all their keys in that team. At every window edge LiteGate records
  each member's team spend and sets their limit to that spend plus their
  allowance, so a restart never refills a window. The split is stored in the
  team's metadata as `litegate_window_split`, the per-window starts as
  `litegate_window_members`. Saves and resets are audited as
  `team.window_split_updated` and `team.window_split_reset`.
- Organization member overrides are not used while windows are on: the
  override endpoint returns `409`.
- On a team with a split, the split replaces organization per-person key caps:
  managed keys in that team are left without their own `max_budget`, and
  LiteGate stops clearing team-member budgets there. People lists show those
  allowances as "Replaced by window split".
- Like team caps, a member limit can be passed by requests already in flight
  when it is reached.

This setting is in nightly `dev-*` images only.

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

admin_groups: "litegate-admins"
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
