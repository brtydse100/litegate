# LiteGate API v1

## Public portal configuration

`GET /api/portal-config` requires no authentication. Its `litellm_ui_url` field
returns the configured full destination unchanged, or an empty string when the
Model Hub button is disabled. LiteGate does not append a Model Hub path.
`setup_guide_url` (default `""`) is the operator's own key usage guide; My key
shows a **Setup guide** link only when it is set. `api_docs_url` remains the
built-in API reference, which the portal offers to administrators only.

The response also includes `my_key_text` (default `""`), independent of
`login_text`. My key displays this plain text beneath the key action area,
before and after key creation, including when stored-key mode hides regeneration.
Line breaks are preserved; HTML and Markdown are displayed literally. Empty or
whitespace-only values hide the message. The value is public, so do not put
secrets in it. See [My key guidance](docs/configuration.md#my-key-guidance).

`GET /api/auth/config` also requires no authentication and returns only the
available sign-in methods and public login appearance:

```json
{
  "sso_enabled": true,
  "local_enabled": true,
  "login_text": "Welcome to Example. Use your work account.",
  "logo_url": "https://images.example.com/logo.svg"
}
```

`login_text` and `logo_url` default to empty strings. The login page uses its
default subtitle for empty or whitespace-only text and its default icon for an
empty logo URL. Custom text is plain text, including line breaks; HTML and
Markdown are not interpreted. `logo_url` is shared with `/api/portal-config` and
used as an image URL. These values are visible before sign-in; do not include
secrets. See [login-page customization](docs/configuration.md#login-page-customization).

## Discovered policy settings

`GET /api/v1/policy-schemas` requires an administrator portal session or the
installation management credential. Ordinary users and LiteLLM-key identities
receive HTTP 403. It reads only the configured LiteLLM `/openapi.json` endpoint
and returns sanitized request schemas for `key_update`, `team_create`, and
`team_update`:

```json
{
  "available": true,
  "schemas": {
    "key_update": { "type": "object", "properties": { "max_parallel_requests": { "type": "integer" } } },
    "team_create": { "type": "object", "properties": {} },
    "team_update": { "type": "object", "properties": {} }
  }
}
```

The example is abbreviated; actual properties come from the installed proxy.
Failures return HTTP 200 with `available: false`, empty `schemas`, and a generic
`detail`. Successful discovery is cached for five minutes; failures for 30 seconds.
Only local references are resolved. Request identifiers, owner/member bindings,
spend counters, credential lifecycle, secret-bearing/opaque configuration,
read-only and write-only properties, and defaults are excluded. Unknown schema
constraints are omitted safely rather than weakened.

Key bulk settings and team creation/update payloads accept an optional
`advanced_settings` mapping. For example:

```json
{
  "keys": ["key-1"],
  "settings": {
    "advanced_settings": {
      "max_parallel_requests": 3,
      "mcp_rpm_limit": { "configured-mcp-alias": 10 }
    }
  }
}
```

Only fields advertised for that operation are accepted. Unknown, protected,
duplicate core/Advanced fields, or invalid values return HTTP 422; unavailable
discovery returns HTTP 503 before mutation. A mapping accepts at most 100 fields
and 64 KiB of serialized JSON. Nested values are schema-validated and replace the
complete field; explicit null is accepted only where the schema permits it.
LiteLLM defines clearing semantics and cross-field behavior. Existing fixed
controls work without schema discovery when no Advanced settings are supplied.

Advanced values are flattened into the native request before existing hierarchy
and Enterprise checks. Organization-controlled allowances cannot be replaced by
new budget-related knobs. Known per-model budget amounts remain positive and
require `LITELLM_ENTERPRISE_ENABLED=true`. Team Advanced updates preserve existing
metadata and member allowances; inability to verify an existing member allowance
returns HTTP 503 without applying the update. Only user-edited field names are
audited, without submitted values. See [the focused guide](docs/dynamic-policy-editors.md).

## Organization reporting

System administrators retain full access. Designated users who administer a
configured root through LiteGate roles or a current native LiteLLM role can read
that subtree. Every endpoint scopes groups, users, usage, totals, and metadata;
an omitted selector never widens a delegated user's access. LiteLLM key actors
cannot use these capabilities. See [configuration](docs/governance-and-analytics.md).

- `GET /api/v1/organization/access`: authenticated capability response with
  `organization`, `global_admin`, and authorized root IDs. This does not grant
  access to other administrative APIs.

- `GET /api/v1/organization/children?parent=<id>`: lightweight direct-child
  metadata. Omit `parent` for roots. Returns `enabled`, `levels`, `groups`,
  `total_users` and `issues`; groups include `has_children` and configured
  allowance/membership metadata, with no live spend or descendant LiteLLM reads.
- `GET /api/v1/organization/groups/{id}`: the selected group's metadata and
  current team spend/status. Reads only that team's live details; returns
  `has_children` and `spend_scope: "team"`. `group_spend` here is that team's own
  spend, not a descendant aggregate. Upstream failures appear as that group's
  `sync_error` and unavailable spend so other branches remain navigable.
- `GET /api/v1/organization`: configured levels/groups, effective allowances,
  aggregate team/descendant cycle spend, tracking targets, member counts, and synchronization issues. When disabled,
  returns `enabled: false`.
- `GET /api/v1/organization/users?node=<id>&page=1&page_size=25`: paginated users,
  current paths, per-key allowances, and key spend. Page size is at most 100.
  Repeat `node` (up to 50 groups) to combine several groups; omit it for every
  group the caller may see. Each group is checked against the caller's scope.
- `GET /api/v1/organization/usage?node=<id>&start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`:
  daily/group/model spend, tokens, and logged requests. `node` repeats like the
  users endpoint; one group breaks down by its children, several by the selected
  groups themselves. Defaults to 30 days through
  today. Supports up to 90 days between UTC dates and 5000 users per report.
  LiteGate reads LiteLLM's per-team daily activity for every managed team (one
  request per 50 teams, cached for a minute) and counts each key's usage for its
  owner, wherever that key was. Usage of keys outside managed teams is not part
  of the organization report.
  Each `by_group` entry also carries an additive `daily` array (`date`, `spend`,
  `tokens`, `requests`) for that group over the same range.
  The additive `by_user` array contains each selected member's `id` (user ID),
  `name` (email, or user ID when unavailable), `spend`, `tokens`, and `requests`
  for the same date range. Inactive members remain included with zero metrics.

Omit `node` for all mapped users within the caller's authorized scope. These
read-only routes accept system administrators and qualifying scoped portal users;
unqualified users and LiteLLM-key identities receive `403`. Unknown or inaccessible
nodes receive `404`, invalid ranges `422`, and upstream
failures return an error without partial totals. Reports use current membership.
Analytics follows up to 20 upstream pages of 1,000 records per user. Exceeding
this bound returns `422` and asks for a shorter date range; exceeding a user's
60-second analytics deadline returns `504`. Only complete, validated fetches are
cached. Missing, non-finite, negative, or fractional count metrics return `502`.
An end date too early for the default range requires an explicit start date;
otherwise the request returns `422`.
On a report failure or cancellation, remaining user fetches are cancelled and
awaited. Each `by_group` row includes an opaque group `id` and display `name`.
The bucket for users assigned directly to the selected group has `id: null` and
the label `Direct members`; a child with that name has its own non-null ID.

Helm-managed team budget changes, deletion, and member moves receive `409`.
When `TEAM_BUDGET_WINDOWS` is set (nightly), team create and update accept
`window_budgets` (`{"weekday-morning": amount, null or "config"}`, keyed by
window id; null = unlimited, `"config"` = follow the configuration). This also
works on Helm-managed teams. LiteGate records custom choices in the team's
LiteLLM metadata (`litegate_window_budgets`) and sets the team's `max_budget`
for the open window (its spend when the window opened plus the cap; null when
unlimited), with the window state in `litegate_window_state`; a created team
gets every configured cap it does not override. Changing a window that the configuration's `team_budget_overrides` block sets for
that team returns `409`. Unknown windows, `window_budgets` without a configured
schedule, and `max_budget`, `budget_duration` or `budget_limits` while windows
are configured return `422`. Team list responses
include each team's custom choices as `window_budgets` and its
configuration-set caps as `window_config`. `GET /api/v1/budget-windows`
(administrators) returns the schedule with each window's `id` and
`default_team_budget`.
`GET /api/v1/teams/{team_id}/budget-windows` (administrators) returns each
window's `max_budget`, `source` (`config` or `custom`), `locked` (set by
`team_budget_overrides`), `current_spend` (spend since the open window opened;
0 for other windows), `active` and `next_start` (when the window next opens). `GET /api/portal-config`
returns the schedule without caps as `team_budget_windows`; its `timezone` is
as configured (for example `UTC+2`) and `zone` is the IANA zone LiteGate uses
(`Etc/GMT-2`).

Member splits (nightly) are for LiteLLM team admins of that team, organization
team owners for every team in their scope, and LiteGate administrators;
LiteLLM-key identities other than administrators get `403`.
`GET /api/v1/window-split/teams` lists the teams the caller manages, each with
`team_id`, `team_alias`, `path` (organization path from the owner's group),
`members`, `open_window`, `open_cap` and `has_split`, sorted by path. While
windows are on, `GET /api/v1/organization/budgets` reports each group's
`member_budgets_in` (`my-teams` or `member-split`) and `team_id`, members get
`can_edit: false`, and the member override `PATCH` returns `409`.
`GET /api/v1/teams/{team_id}/window-split` returns `split` (`{mode, default,
windows}` or null), `members`, each window with its `cap`, `allowances` (per
window and member; null is no limit), `open_window`, `actor_user_id` and
`can_edit_own`. `PUT` with `{mode: "percent" | "dollars", default, windows}`
saves a split and applies the open window at once; percentages above 100,
negative amounts, unknown windows and non-members return `422`, and a team
admin raising their own limit in any window returns `403`.
`POST /api/v1/teams/{team_id}/window-split/reset` clears every amount so each
member gets an equal share (same `403` rule). Both are audited.
Bulk-key budget or team changes report per-item failures for managed keys.
Personal `/api/keys` responses can add `organization_managed`, `user_budget`,
`user_spend`, `user_budget_available`, `organization_path`, and `policy_error`.
The compatibility-named budget/spend fields come from actual key metadata,
not a separate user or member allowance. Missing budget metadata still returns
healthy key metadata with `user_budget_available: false`, null budget/spend, and
a policy warning. Null budget means no individual cap only when
`user_budget_available` is true. Removed or conflicting mappings retain managed
status and report a warning. See [Organization hierarchy](docs/organization.md).
Managed keys belong to their owner's deepest mapped group. Each hierarchy group
has a unique real LiteLLM team. `group_total` is that group's informational target;
`group_spend` sums its team and descendant teams once each. Ancestor targets do
not enforce request limits. Explicit per-key migrations are rejected for managed
owners, including those awaiting provisioning; their inherited policy is synchronized automatically.
Verified removed or conflicting SSO membership is persisted before rejecting
login, and existing sessions also receive `403` on key creation or regeneration.

Interactive OpenAPI documentation is available at `/api/docs` on every LiteGate deployment. All v1 routes are under `/api/v1`.

## Authentication

Use one of these credentials:

1. The HttpOnly portal session cookie automatically used by the browser. Existing clients may also send a portal JWT as `Authorization: Bearer <portal-token>`.
2. A LiteLLM virtual key as `Authorization: Bearer <litellm-key>`. It can identify and inspect only itself; it cannot bulk-edit keys.
3. The optional `management_api_key` as `X-API-Key: <management-key>`. It has admin access and should be stored like a password.

An SSO portal session receives LiteGate's administrator role through configured
administrator emails/groups. When `inherit_litellm_admin` is enabled, a matching
full LiteLLM `proxy_admin` also receives that role. Read-only, organization, and
team administrator roles remain non-admin in LiteGate.

Portal SSO supports verified OIDC ID tokens or generic OAuth with authenticated
UserInfo. Both use `GET /api/auth/login` and `GET /api/auth/callback`; the latter
requires an authorization `code` and browser-bound signed `state` matching its
HttpOnly state cookie. `GET /api/auth/config` reports `sso_enabled: true` for
either configured mode. Generic provider failures or malformed identities return
502, an explicitly unverified email returns 403 when
`generic_require_verified_email` is enabled (the default), and invalid state
returns 400. Set that option to `false` to permit unverified email in generic SSO.
Generic UserInfo role fields never grant administrator privileges. See
[authentication setup](docs/authentication.md#generic-oauth-sso).

Organization hierarchy members' `userIds` accept exact user IDs and normalized
SSO emails. Email and group matches must share one organizational path.
`oidc_require_team_mapping` accepts either assignment; a default team alone
does not satisfy it. Local identities never inherit policy by SSO email.
First SSO login provisions the actual subject without a key. Existing 2.15.0
canonical bindings remain valid; no provisioning endpoints are added.
Generic OAuth uses `generic_require_verified_email` consistently for every
assignment. Missing claims retain existing behavior; OIDC is unchanged.
See [identity and upgrade behavior](docs/authentication.md#email-organization-mapping-and-identity).

After SSO membership synchronization, existing owned keys move in place to the
primary mapped/default team, including keys already in another team. Already
primary keys are skipped and old memberships are retained. Secrets and spend
are preserved. Hierarchy-managed users instead use the deepest configured team
and its verified key allowance. Migration supports at most 500 existing keys
per user (409 above the limit). Upstream or verification failures prevent a new
session; retrying login resumes a partial move. See
[team mapping](docs/authentication.md#mapping-sso-groups-to-litellm-teams).

Check the active identity:

```bash
curl https://litegate.example.com/api/v1/me \
  -H "Authorization: Bearer $TOKEN"
```

## Keys

### Optional portal key reveal

When `save_api_keys_in_db` is enabled, `POST /api/keys/reveal` accepts
`{"key":"<key-identifier>"}` in the request body and returns `{"key":"sk-..."}`.
This portal endpoint requires a portal session cookie or portal JWT. Owners may
reveal their own keys; administrators may reveal any stored key. LiteLLM virtual
keys and the management API credential cannot authenticate this portal endpoint.
Current ownership and key existence are checked against LiteLLM. Disabled
storage, missing keys, and keys without stored copies return 404; another user's
key returns 403 to non-admin callers. The response uses `Cache-Control: no-store`,
and the reveal is audited without recording the secret.

With storage enabled, `GET /api/keys` and the administrator
`GET /api/v1/keys?all=true` listing include `secret_available` on each key. This
boolean indicates whether LiteGate has a stored copy; listings do not return the
stored secret. Older keys require one regeneration before they can be revealed.

### Key management

List the authenticated portal user's keys:

```bash
curl https://litegate.example.com/api/v1/keys \
  -H "Authorization: Bearer $TOKEN"
```

Admins can list keys without loading the entire installation at once:

```bash
curl "https://litegate.example.com/api/v1/keys?all=true&page=1&size=50" \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Add `search`, `team_id`, or `blocked=true|false` to scope the installation
before pagination. The same filters work on the identifier endpoint, so an
administrator can select every matching result without selecting unrelated
keys:

```bash
curl "https://litegate.example.com/api/v1/keys/identifiers?search=alice&blocked=false" \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

The bulk editor's explicit **Select all keys** action uses the identifier-only
administrator endpoint. It follows LiteLLM pagination server-side and returns at
most 5,000 identifiers:

```bash
curl https://litegate.example.com/api/v1/keys/identifiers \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Create a key for the authenticated user:

```bash
curl -X POST https://litegate.example.com/api/v1/keys \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
```

An admin using `X-API-Key` can create a key for a specified user:

```bash
curl -X POST https://litegate.example.com/api/v1/keys \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{"user_id":"automation:ci","email":"ci@example.com"}'
```

Permanent deletion requires an administrator portal session or management API
credential. Ordinary portal users and LiteLLM-key identities receive `403`, even
for their own key, so deleting/recreating cannot reset spend or remove policy.
Owners replace credentials through regeneration, which retains spend and controls.
Administrators delete a key without placing the credential in access-log URLs:

```bash
curl -X DELETE https://litegate.example.com/api/v1/keys \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{"key":"sk-key-to-delete"}'
```

Bulk-edit key settings as an administrator. This endpoint requires an admin portal session or the management API key:

```bash
curl -X PATCH https://litegate.example.com/api/v1/keys/bulk \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "keys": ["key-1", "key-2"],
    "settings": {
      "models": ["gpt-4o-mini"],
      "max_budget": 25,
      "budget_duration": "30d",
      "rpm_limit": 100
    }
  }'
```

Supported bulk fields are `key_alias`, `models`, `max_budget`, `budget_duration`, `tpm_limit`, `rpm_limit`, `duration`, `blocked`, and (when enabled) `model_max_budget`. A request can contain up to 5,000 unique keys. Updates run with bounded concurrency and return a result for every key, so partial failures are visible.

Per-model budgets require `LITELLM_ENTERPRISE_ENABLED=true` in LiteGate and a
valid LiteLLM Enterprise license on the upstream proxy. The flag defaults to
`false`: any request containing `model_max_budget`, including `{}`, is rejected
with HTTP 403 before any key is updated. The flag is manual, not license detection.
`GET /api/portal-config` includes the boolean `litellm_enterprise_enabled` so the
frontend can hide the editor when disabled.

For example, add a $25 Opus allowance that resets every two hours:

```json
{
  "keys": ["key-1"],
  "settings": {
    "model_max_budget": {
      "claude-opus": { "budget_limit": 25, "time_period": "2h" }
    }
  }
}
```

Use the exact LiteLLM model alias. `budget_limit` must be finite and strictly positive;
`time_period` is a positive integer followed by `s`, `m`, `h`, or `d` (up to 32
characters). At most 100 models are accepted, with names of 1–256 characters and
no surrounding whitespace. `null` is invalid. The mapping replaces all per-model
limits on each selected key; `{}` clears them, and omitting the field leaves them
unchanged. Overall `max_budget` and `budget_duration` are unaffected unless
explicitly supplied. Model spending also counts toward the overall key budget;
both limits apply independently. LiteLLM performs accounting, resets, enforcement
and license validation. Upstream failures remain per-key failures in the response.
Zero-dollar per-model limits return HTTP 422 because LiteLLM interprets zero as
unlimited. Use an empty mapping to clear limits or edit allowed models to deny
access to a model.
`POST /api/keys/regenerate` returns HTTP 409 before mutation if any existing key
has per-model budgets. Rotation requires administrator handling in LiteLLM so
token-scoped model usage windows are not silently reset. This safeguard also
applies when `LITELLM_ENTERPRISE_ENABLED` is off.

Rotation preserves the source key's blocking, models, rate/concurrency controls
and expiration deadline without extending it (whole-second duration conversion
can shorten it by less than two seconds). Unmanaged keys retain their team and budget; managed
keys use current hierarchy policy. Multiple source keys with incompatible
controls return `409` before mutation. If replacement policy verification fails,
the replacement is revoked and the original credentials are retained.

Preservation includes MCP/tag rate limits, policies and prompts. Administrator
key updates and deletions share rotation's owner lock and recheck live ownership;
updates targeting an already replaced key return a conflict for that item.
Rotation rejects detected changes to the source policy before revoking it and
returns the verified replacement expiration. Keys with additional budget windows
also require administrator-assisted rotation to retain their usage counters.

To use the key's budget as its owner's individual allowance, explicitly include
`"use_key_budget_only": true` alongside `keys` and optional `settings`. For example:

```json
{
  "keys": ["key-1"],
  "settings": { "max_budget": 100, "budget_duration": "30d" },
  "use_key_budget_only": true
}
```

This administrator-only migration requires exactly one key for each owner and
a finite key budget. LiteGate saves and verifies the key budget, then clears
the owner's personal `max_budget` and the member's `max_budget_in_team` in
that key's team. Shared team budgets, spend, roles, rate limits and model policy
are preserved. Omit `settings` to migrate an already-budgeted key without
changing its settings. Normal edits leave user budgets untouched.

LiteGate verifies the upstream user and membership records rather than assuming
that a successful HTTP response cleared a budget. Unsupported LiteLLM versions
or incomplete verification produce a per-key failure. Key settings and some
individual caps may already have changed; retry failed keys after resolving the
reported error. The audit event records whether the migration was requested.
Migration shares the owner's lifecycle lock with key regeneration and deletion,
and rechecks ownership and managed-policy restrictions after acquiring it.
Uncapped roster-only members are accepted only when LiteLLM confirms their
membership without an unresolved budget record or inherited member cap.
Regeneration preserves a known finite individual key budget and reset interval
for unmanaged keys, along with recorded spend. An unverifiable replacement is
revoked before the old key is deleted. Managed keys retain their hierarchy policy.
The personal key list and regeneration read current owned-key counters from
LiteLLM `/key/info` with at most five concurrent reads, rather than trusting
cached `/user/info` spend. Missing, invalid, or unverifiable counters return an
upstream error. Regeneration rechecks source and replacement counters after all
budget-policy writes and before revoking originals. If LiteLLM ignores the seed
or changes the counter, regeneration fails with `502`, revokes the replacement,
and restores the original alias. It does not repair spend from historical usage.
Current key budget counters can cover a different period from historical charts.

`GET /api/v1/models` returns `{"models":["model-name"]}` to administrators only.
It reads LiteLLM's `/model/info` catalog and exposes unique, sorted model names,
without provider credentials or deployment parameters. The key and team
editors use these choices as checkboxes and also retain saved model names that
are absent from the current catalog. Model updates remain arrays; selecting
**All allowed models** explicitly submits an empty `models` array.

Reset up to 5,000 selected keys' accumulated spend to zero as an administrator.
The keys stay active, their budgets and limits are unchanged, and LiteLLM
retains their spend logs. Key identifiers are sent in the request body so
LiteGate does not expose them in its public request URL. Resets use bounded
concurrency and return a result for every key so partial failures can be retried:

```bash
curl -X POST https://litegate.example.com/api/v1/keys/reset-spend \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{"keys":["key-1","key-2"]}'
```

For compatibility with the original single-key endpoint, `{"key":"key-1"}`
is also accepted during a deprecation period and returns the original response
shape: `{"reset":true,"spend":0.0,"previous_spend":8.75}`. New integrations
should use the `keys` array and its bulk result response. Supplying both `key`
and `keys` in one request is rejected.

## Teams (admin only)

List teams with server-side pagination and optional search:

```bash
curl "https://litegate.example.com/api/v1/teams?page=1&size=25&search=platform" \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Create a team and its budget/model policy:

```bash
curl -X POST https://litegate.example.com/api/v1/teams \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "team_alias":"Platform",
    "team_id":"team-platform",
    "models":["gpt-4o-mini"],
    "max_budget":250,
    "budget_duration":"30d",
    "rpm_limit":100,
    "blocked":false
  }'
```

Edit only the fields that should change:

```bash
curl -X PATCH https://litegate.example.com/api/v1/teams/team-platform \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{"max_budget":300,"models":["gpt-4o-mini","claude-sonnet"]}'
```

Move a member and every key scoped to the source team:

```bash
curl -X POST https://litegate.example.com/api/v1/teams/team-research/members/move \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "user_id":"user-bob",
    "destination_team_id":"team-platform",
    "confirm_policy_change":true
  }'
```

The move preserves the member's LiteLLM team role. LiteGate adds the destination
membership, migrates and verifies up to 500 source-team keys, then removes the
source membership. A failed key migration leaves the source membership in
place. Moves out of teams referenced by `oidc_group_team_mapping` or
`KEY_TEAM_ID` are rejected until configuration is changed.

Delete a team:

```bash
curl -X DELETE https://litegate.example.com/api/v1/teams/team-platform \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Team management requires an administrator portal session or the management API
key. Supported policy fields are `team_alias`, `models`, `max_budget`,
`budget_duration`, `tpm_limit`, `rpm_limit`, and `blocked`; `team_id` can be set
only while creating a team. An empty `models` list means all models.

Deleting a team also deletes its LiteLLM team-scoped API keys. LiteGate refuses
to delete teams referenced by `oidc_group_team_mapping` or `KEY_TEAM_ID`; remove
the reference first and restart LiteGate with the new configuration.

## Local users (admin only)

The configured bootstrap administrator username is reserved, case-insensitively;
creating a database account with it returns `409`. Bootstrap sessions report
`auth_source: "bootstrap"`. Both `/api/users` compatibility routes and
`/api/v1/users` record account creation and updates in the administrator audit log.

List local users:

```bash
curl https://litegate.example.com/api/v1/users \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Create a local user:

```bash
curl -X POST https://litegate.example.com/api/v1/users \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "username":"alice",
    "email":"alice@example.com",
    "password":"temporary-long-password",
    "role":"user"
  }'
```

Disable a user or reset a password:

```bash
curl -X PATCH https://litegate.example.com/api/v1/users/alice \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{"active":false}'
```

Local-user passwords use salted PBKDF2-SHA256 hashes. Disabling a local user invalidates existing portal sessions on their next request.

## Operations and audit (admin only)

Check LiteLLM connectivity and the writable local database:

```bash
curl https://litegate.example.com/api/v1/status \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Read the latest secret-safe management events:

```bash
curl "https://litegate.example.com/api/v1/audit-events?limit=100" \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

Scrape low-cardinality Prometheus metrics. This endpoint is administrator-only;
configure the monitor to send the management key rather than putting it in the
URL. Metrics never include request headers, query strings, bodies, user IDs, or
key values.

```bash
curl https://litegate.example.com/api/v1/metrics \
  -H "X-API-Key: $LITEGATE_MANAGEMENT_KEY"
```

All API responses include `X-Request-ID`. A caller may supply a safe identifier
using the same header; LiteGate replaces malformed or overlong values. The
structured request log records that identifier, route template, method, status,
duration, and client address without logging credentials or request payloads.

Audit details redact credential-shaped fields and store only counts for bulk key
targets. Public probes are `GET /api/health/live` for process liveness and
`GET /api/health/ready` for LiteLLM plus database readiness; readiness returns
HTTP 503 when either dependency is unavailable and uses a generic LiteLLM
failure detail. Authenticated administrators can use the status API for detailed
dependency diagnostics.

### Startup hierarchy reconciliation and stored keys

When hierarchy policy is configured, startup awaits its first reconciliation
attempt, then sweeps every `ORGANIZATION_SYNC_INTERVAL_SECONDS` (default 900)
and sooner after budget edits. Existing accounts may be discovered by an
unresolved configured email after complete paginated exact-match validation.
This is an operator assignment, not proof of an SSO login identity; unknown users
are skipped. Ambiguity, local/admin conflicts and failed revalidation block
assignment writes and appear in synchronization errors. Endpoint authorization
and subject-based login do not change.

Personal key listing preserves the original owned-key identifier fields while
refreshing metadata and counters. Stored-secret availability still uses the
persisted SQLite copy; reveal checks current upstream ownership and stored owner.
Keep the same database volume during upgrades. Null or masked metadata identifiers
do not require regenerating an otherwise stored key.


## Personal analytics

`GET /api/analytics?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` accepts an
ordinary portal session and always uses its canonical user ID. An owner query
parameter cannot select another person's data. Management and LiteLLM key
credentials do not authenticate this endpoint. Dates default to the most recent
30 days within the configured retention window; invalid ranges return 422,
and a disabled feature returns 404.

Responses contain `totals`, `daily`, `models`, `budgets`, `available`,
`last_refreshed_at`, `stale`, `refresh_failed`, `coverage_start`, and
`coverage_end`. Metrics are `requests`, `tokens`, `input_tokens`, `output_tokens`,
and `cost`; unavailable token splits are null. A first snapshot is unavailable,
not a successful zero-usage report. A failed refresh retains the last good data.
These reads use SQLite snapshots only and do not trigger remote aggregation.

## Registered people directory

`GET /api/v1/people?page=1&size=25&search=<email substring>` is read-only and
system-admin only. Page size is 1–100. Rows contain only `user_id`, `email`, and
`upstream_role`; response metadata is `page`, `size`, `total`, and `total_pages`.
This includes registered SSO/no-key users and preserves the separate local-user
API contract. Invalid or oversized upstream pages return a sanitized 502 error.

Advanced-settings validation now returns FastAPI-style 422 `detail` entries with
bounded `loc`, safe `msg`, and `type`. Locations identify the field/nested path;
messages never include rejected values. Status codes, protected-field checks,
Enterprise requirements for upstream Enterprise-only settings, and stricter
LiteGate limits remain enforced.

## Scoped budget proposals

These routes require `hierarchical_budgets_enabled` and Organization scope:

- `GET /api/v1/organization/budgets`: revisioned scoped allocations and native
  capability limitations. `mode` is `preview` with `applied: false`, or
  `enforced` with `applied: true` when `hierarchical_budgets_enforced` is set.
  Each user's `mode` is `automatic`, `manual`, or `fixed` (an unbudgeted group's
  `perUser`); `allocation` is the cap enforcement applies. Only members who
  signed in or hold a key are listed.
- `PATCH /api/v1/organization/budgets/groups/{id}`: `{revision, amount}` assigns
  a child allocation within its parent's existing budget. A team administrator
  cannot change their own team's assigned total; only a parent-scope or system
  administrator may assign that total. Direct requests to change it return 403.
- `PATCH /api/v1/organization/budgets/groups/{id}/users/{user_id}`:
  `{revision, amount}` sets a manual direct-user override. Null restores auto.
- `POST /api/v1/organization/budgets/activate`: `{revision}` is system-admin
  only and currently returns 503. Enforcement is enabled by configuration.
- Each group also reports `per_user` (the effective per-user limit),
  `per_user_config` (the configured `perUser`), `per_user_override` (set in the
  portal, or null) and `can_edit_per_user` (system administrators only).

`PATCH /api/v1/organization/groups/{id}/per-user` with `{"amount": "25"}` sets a
group's per-user limit, overriding its configured `perUser`; `{"amount": null}`
restores the configured value. Child groups inherit it like a configured value.
It requires a system administrator (403 otherwise), works whether or not budget
planning is enabled, is audited as `organization.per_user_limit`, and returns
`{node_id, per_user, per_user_config, per_user_override}`. Keys follow within
about a minute. Team listings add `organization_node_id`,
`organization_per_user` and `organization_per_user_override` for
configuration-managed teams.

Amounts have at most six decimal places. Conflicting revisions/over-allocation
return 409. A delegate cannot increase their own personal allocation indirectly.
Inaccessible groups/direct users return 404. Qualified delegated portal users
can use these scoped routes; other ordinary users and LiteLLM-key identities
are denied. Activation requires a system administrator.
Each group includes `allocation_error` (string or null). Invalid legacy groups
remain readable with null `allocated`, `remainder`, and automatic user `allocation`;
manual allocations remain numeric. System administrators and delegates may
repair existing deficits incrementally without increasing any group's deficit;
a deficit in another group does not block an unrelated edit. When hierarchical
budgets are disabled, these routes return 404 before any access lookup.
See [current enforcement and retirement limitations](docs/governance-and-analytics.md).

### Enforced budget mutation guards

When `hierarchical_budgets_enforced` is enabled, managed key deletion, manual
spend reset and additional key creation return 409. `POST /api/keys/regenerate`
blocks the managed key, waits `KEY_ROTATION_SETTLE_SECONDS` (12 by default) for
spend to settle, then replaces
it with the spend carried over; on failure the original key is unblocked and kept.
It returns 409 while another replacement for the same user is running, for
several managed keys, or when the user must sign in again after a restart that
lost their organization details. A key in a member's previous managed group is
moved to the current group rather than blocking budget writes.
Multiple-key owners block enforcement migration until aggregate accounting is
reviewed. Existing controls remain in place. Budget writes collect current spend
and verify decreases before permitting increases; failed verification prevents
increases. Disabled deployments retain their existing behavior.
