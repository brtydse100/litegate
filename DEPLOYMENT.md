# LiteGate — Deployment Guide

LiteGate is a self-hosted portal that lets your team generate and manage their own LiteLLM API keys through a simple one-click interface. It ships as **a single Docker image** containing both the React frontend and the FastAPI backend.

---

## How it works

```
Browser → host port 80 → nginx (container port 8080)
              ├── /api/* → FastAPI backend (internal port 8000)
              └── /*     → React frontend (static files)
```

Everything runs in one container. You point it at your existing LiteLLM instance.
Also restrict key creation in that LiteLLM so people cannot create unlimited
keys around LiteGate: see [Lock down key creation in LiteLLM](docs/litellm-key-lockdown.md).

---

## Method 1 — Docker Compose (recommended for local/single-server)

### Prerequisites
- Docker Desktop (Windows/Mac) or Docker Engine + Compose (Linux)
- A running LiteLLM proxy (can be on the same machine or a remote server)

### Step 1 — Edit config.yaml

```bash
cd deploy/docker-compose
```

Open `config.yaml` and fill in your values:

```yaml
litellm_master_key: "sk-your-litellm-master-key"   # required
jwt_secret: "any-random-string-at-least-32-chars"   # required

litellm_url: "http://host.docker.internal:4000"     # local LiteLLM on same machine
# litellm_url: "http://192.168.1.100:4000"          # remote LiteLLM

# Admin account (remove in production, or change the password)
local_auth_username: "admin"
local_auth_password: "changeme"

# SSO — fill in to enable, leave blank to use only the local account
oidc_issuer_url: ""
oidc_client_id: ""
oidc_client_secret: ""
oidc_redirect_uri: "http://localhost/api/auth/callback"

# Optional: map ID-token groups to existing LiteLLM team IDs
oidc_groups_claim: "groups"
oidc_group_team_mapping:
  Engineering: "team-engineering"
oidc_require_team_mapping: false

root_url: "http://localhost"
```

### Step 2 — Pull the package and start

The `linux/amd64` and `linux/arm64` release image is published to GitHub Container Registry. The
image Compose file defaults to `latest`; set `LITEGATE_VERSION` to pin a release.
Other architectures can use the local build path below.

```bash
docker compose -f docker-compose.image.yml up -d
```

To build locally from the checked-out source instead:

```bash
docker compose up --build
```

The portal opens at **http://localhost**.

### Organization hierarchy and budgets in Docker Compose

Docker supports the same hierarchy, membership mappings, key allowances,
and administrative usage graphs as Helm. Add `organizationHierarchy` at the top
level of `deploy/docker-compose/config.yaml`, alongside `litellm_url`:

```yaml
organizationHierarchy:
  levels:
    - name: Division
      groups:
        - members:
            - name: Engineering
              litellmTeamId: engineering
              owners: [alice@example.com]
              budget: { duration: "30d", groupTotal: 5000 }
    - name: Team
      groups:
        - parent: Engineering
          members:
            - name: Platform
              userIds: [alice@example.com, "local:operator"]
              budget: { perUser: 50 }
            - name: Applications
              ssoGroups: [engineers]
              budget: { perUser: 100 }
```

Both supplied Compose files already mount this config read-only at
`/app/backend/config.yaml`. People belong only on teams without sub-teams, and
Alice owns Engineering. Matching SSO users join Applications, where each key gets
$100; Platform members get $50. Both teams inherit the 30-day reset, but
`perUser` applies only to the team that sets it. `groupTotal` is Engineering's shared budget,
enforced on members' keys through
[enforced equal splits](docs/governance-and-analytics.md#enforced-equal-splits). RPM, TPM, and concurrent request limits
are separate controls; they are not inherited hierarchy budgets. See
[Organization hierarchy](docs/organization.md) for full policy details and the
complete [YAML](docs/examples/organization-hierarchy.yaml) and
[JSON](docs/examples/organization-hierarchy.json) examples.

You can instead supply `ORGANIZATION_HIERARCHY` as JSON in the service's
`environment` block, or use a separate JSON file with
`organization_hierarchy_file: /app/backend/organization.json` and an additional
read-only mount. The JSON root is `{"levels": [...]}`. See the runnable
[environment example](docs/organization.md#docker-and-compose) and
[file-mount example](docs/organization.md#json-file-input). Environment settings
override YAML; a nonempty file path together with nonempty inline levels fails
startup. Paths in settings refer to the container filesystem; relative hierarchy
file paths resolve against `/app/backend`.

Configuration loads at startup. After editing hierarchy settings, JSON files, or
service mounts/environment, apply the release-image deployment with:

```bash
docker compose -f docker-compose.image.yml up -d --force-recreate
```

For the local-build file, use `docker compose up -d --force-recreate` after
building the image. Invalid hierarchy input stops startup; periodic policy
reconciliation does not reload files.

`organization_mapping` and `organization_mapping_file` were removed in 2.15.1:
remove their optional mounts and migrate to the hierarchy schema. Keep the SQLite
volume for existing identity bindings. Users are provisioned without keys at first
authenticated SSO login.

### Step 3 — Stopping and updating

```bash
# Stop
docker compose down

# Pull code changes then rebuild
docker compose up --build
```

### Upgrading an existing data volume to 2.4+

LiteGate 2.4 runs as the unprivileged user `10001:10001`. Fresh volumes are
ready automatically. A volume first created by LiteGate 2.3 or earlier may be
owned by root; migrate it once before starting the new image:

```bash
docker compose -f docker-compose.image.yml run --rm --user 0 \
  --entrypoint chown litegate -R 10001:10001 /app/backend/data
docker compose -f docker-compose.image.yml up -d
```

The container listens on port `8080`; the supplied Compose mapping keeps the
browser URL on host port `80`.

Use `/api/health/live` for liveness and `/api/health/ready` for traffic
readiness. The readiness endpoint checks that LiteLLM accepts the configured
master key and that the local SQLite database is writable. The LiteLLM result is
checked in the background at most once a minute (every 10 seconds after a
failure), so an outage can take a little over a minute to show.

### Backup and restore the LiteGate database

Do not copy the active SQLite file directly. Create a transactionally consistent
and integrity-checked backup inside the running container:

```bash
docker compose exec litegate python -m app.maintenance backup \
  /app/backend/data/litegate-backup.db
docker compose exec litegate python -m app.maintenance verify \
  /app/backend/data/litegate-backup.db
```

Copy the verified file to storage outside the container or volume. Test restores
periodically. A restore must be performed while LiteGate is stopped; the command
requires `--confirm` and saves the current database before replacing it:

```bash
docker compose stop litegate
docker compose run --rm litegate python -m app.maintenance restore \
  /app/backend/data/litegate-backup.db --confirm
docker compose up -d
```

For Kubernetes, run the same module in a maintenance pod mounting the PVC, with
the LiteGate deployment scaled down. Keep the generated `pre-restore` database
until the restored service passes readiness and sign-in checks.

### Rotate the session signing key

Set the old `JWT_SECRET` as `JWT_PREVIOUS_SECRETS`, generate a new
`JWT_SECRET`, and restart. After one full `JWT_EXPIRE_MINUTES` window, remove
the previous value. Helm exposes these as `config.jwtSecret` and
`config.jwtPreviousSecrets`.

### Offline usage

Once built, the image contains everything it needs:
- No internet access is required at runtime
- All fonts are system fonts (no CDN calls)
- LiteLLM runs inside your network

**Transferring the image to an air-gapped machine:**

```bash
# On the build machine — save the image to a tar file
docker pull ghcr.io/brtydse100/litegate:latest
docker save ghcr.io/brtydse100/litegate:latest -o litegate.tar

# Copy litegate.tar to the target machine (USB, SCP, etc.)

# On the target machine — load the image
docker load -i litegate.tar

# Then start normally (no --build needed)
docker compose up
```

If your build machine has no internet, pre-pull the base images first:

```bash
docker pull node:20-alpine
docker pull python:3.12-slim
docker compose up --build
```

---

## Method 2 — Kubernetes / Helm

### Prerequisites
- Helm 3
- A LiteLLM instance reachable from inside the cluster (e.g. `http://litellm-svc.default:4000`)

### Step 1 — Build and push the image

```bash
docker build -f deploy/docker-compose/Dockerfile -t your-registry.io/litegate:2.6.1 .
docker push your-registry.io/litegate:2.6.1
```

### Step 2 — Install

The bundled [`values.yaml`](deploy/helm/litegate/values.yaml) lists only the
settings most installations need. Every setting in the
[configuration reference](docs/configuration.md#helm-values) works in your own
file too. Keep the bundled file intact, and put only what you change in your own
`values.yaml` outside the chart directory. Helm merges the two, including nested
settings.

For example, this small file uses mock credentials and local administrator login:

```yaml
config:
  litellmUrl: "http://litellm-svc:4000"
  litellmMasterKey: "sk-mock-replace-me"
  jwtSecret: "mock-session-secret-at-least-32-characters"
  rootUrl: "https://portal.example.com"
  localAuthUsername: "portal-admin"
  localAuthPassword: "mock-password-replace-me"

ingress:
  enabled: true
  hosts:
    - host: portal.example.com
      paths:
        - path: /
          pathType: Prefix
```

Install or upgrade using your file:

```bash
helm upgrade --install litegate ./deploy/helm/litegate --values values.yaml
```

Omitted options retain their bundled defaults: one replica, the pinned release
image, a ClusterIP Service on port 80, non-root security contexts, and a 1 Gi PVC.
Omitting a setting restores its default rather than disabling it. To disable
the bootstrap administrator when using SSO, explicitly set
`config.localAuthUsername: ""` and `config.localAuthPassword: ""`; removing those
keys would retain the bundled bootstrap credentials. Use explicit `false` or
empty strings for other settings you want to disable. Delete unused keys or
whole sections rather than leaving them as YAML `null` values. Lists such as
`ingress.hosts` replace the default list, so include their required nested fields.

You can also supply individual overrides with `--set`:

```bash
helm install litegate ./deploy/helm/litegate \
  --set image.repository=your-registry.io/litegate \
  --set image.tag=2.10.0 \
  --set config.litellmUrl=http://litellm-svc:4000 \
  --set config.litellmMasterKey=sk-your-key \
  --set config.jwtSecret=$(openssl rand -base64 32) \
  --set config.oidcIssuerUrl=https://accounts.google.com \
  --set config.oidcClientId=YOUR_CLIENT_ID \
  --set config.oidcClientSecret=YOUR_CLIENT_SECRET \
  --set config.oidcRedirectUri=https://portal.example.com/api/auth/callback \
  --set config.rootUrl=https://portal.example.com \
  --set ingress.hosts[0].host=portal.example.com \
  --set ingress.enabled=true
```

### Step 3 — Upgrade after changes

```bash
helm upgrade litegate ./deploy/helm/litegate --values values.yaml
```

Keep your custom file as the source of your overrides on upgrades. Avoid
`--reuse-values` when you want deleted settings to return to chart defaults,
because it retains overrides from the previous release.

### SSO roles and LiteLLM teams in Helm

For custom organizational levels and inherited budgets, configure the top-level
`organizationHierarchy` value. See [Organization hierarchy](docs/organization.md)
for inline SSO/local mappings, parent bundles, synchronization, and usage graphs.

The chart keeps application settings together under `config`. Discovery is the
normal SSO mode; the three manual endpoints are only needed for providers whose
discovery metadata cannot be used.

```yaml
config:
  oidcIssuerUrl: "https://idp.example.com/realms/company"
  oidcClientId: "litegate"
  oidcClientSecret: "replace-me"
  oidcRedirectUri: "https://litegate.example.com/api/auth/callback"
  oidcGroupsClaim: "groups"
  ssoAdminGroups: "Platform Admins,AI Operations"
  ssoDefaultTeamId: "team-everyone"
  oidcGroupTeamMapping:
    Engineering: "team-engineering"
    AI-Platform:
      - "team-platform"
      - "team-shared-services"
  ssoRequireTeamMapping: false
  inheritLitellmAdmin: false
```

Apply it with:

```bash
helm upgrade --install litegate ./deploy/helm/litegate \
  --namespace litegate --create-namespace \
  --values values.production.yaml
```

`ssoDefaultTeamId` adds every SSO user to one existing LiteLLM team in addition
to every group-mapped team. The first group-mapped team is primary for generated
keys; otherwise the default team is primary. With `ssoRequireTeamMapping: false`,
users without a mapping may still sign in. Set it to `true` to require an
SSO-group or organization-email mapping for login.

LiteGate admin access normally comes from `adminEmails`, `ssoAdminGroups`, or a
LiteGate local admin account. Set `inheritLitellmAdmin: true` to additionally
promote a matching full LiteLLM `proxy_admin`; read-only, organization, and team
administrator roles are deliberately not promoted.

Every SSO and administrator setting can be left out when you do not use it.

`ssoAdminGroups` was called `adminGroups` up to 3.0. The earlier name still works;
using both with different groups is refused.

For upgrade compatibility, the chart still accepts the deprecated
`config.oidcRequireTeamMapping` field. The optional `config.managementApiKey` field supplies
an administrator credential for `/api/v1` and defaults to empty. If either the
old or new team-mapping field is `true`, mapping remains required so conflicting upgrade
values cannot weaken login restrictions. Migrate to
`config.ssoRequireTeamMapping`, then remove the old field.

### JSON hierarchy file in Helm

Use an existing ConfigMap in the release namespace:

```yaml
organizationHierarchyFile:
  configMap: litegate-hierarchy
  key: organization.json
  mountPath: /etc/litegate/organization.json
```

The default `{}` disables file input. With `configMap` set, `key` and `mountPath`
can be omitted to use the values shown above. The chart mounts the key read-only
with `subPath` and sets `ORGANIZATION_HIERARCHY_FILE`; leave inline hierarchy
levels empty. The mount path is an absolute file destination. File options trigger
rollout when changed. External ConfigMap content changes require an explicit
`kubectl rollout restart deployment/<deployment-name>`; no watcher reloads them.
See [JSON file input](docs/organization.md#json-file-input) for creation commands
and validation behavior. This uses the existing hierarchy schema and policies.

### Email organization mapping in Helm

Use top-level `organizationHierarchy`, as in the
[YAML example](docs/examples/organization-hierarchy.yaml). `userIds` accepts
SSO emails and exact user IDs. Both email and SSO group matches must resolve
one path. The existing hierarchy checksum triggers rollout after changes.
`config.organizationMapping` and `config.organizationMappingFile` were removed;
nonempty values fail rendering with migration guidance. Remove the old JSON
mounts. Preserve the SQLite volume for 2.15.0 canonical bindings; startup no
longer creates reservations or looks up emails. See the
[migration guide](docs/configuration.md#email-organization-mapping).


### Generic OAuth SSO in Helm

Use `config:` for provider settings, with `oidcIssuerUrl` and manual OIDC
endpoints left blank:

```yaml
config:
  rootUrl: "https://litegate.example.com"
  genericClientId: "litegate"
  genericClientSecret: "replace-me"
  genericAuthorizationEndpoint: "https://login.example.com/authorize"
  genericTokenEndpoint: "https://login.example.com/token"
  genericUserinfoEndpoint: "https://login.example.com/userinfo"
  genericScope: "openid profile email"
  genericUserIdAttribute: "employee_id"
  genericUserEmailAttribute: "mail"
  genericClientUsePkce: true
```

The chart renders `genericClientSecret` into its Kubernetes Secret; other
generic settings go into the ConfigMap. Register
`https://litegate.example.com/api/auth/callback` with the provider.
`genericRedirectUri` overrides the callback derived from `rootUrl`.
`genericIncludeClientId` defaults to `true`; `false` uses HTTP Basic client
authentication at the token endpoint. Existing `oidcGroupsClaim`,
`oidcGroupTeamMapping`, administrator, and default-team settings also apply to
generic UserInfo. Partial generic configuration or simultaneous generic/OIDC
configuration fails Helm rendering and backend startup. For Docker Compose,
use the root-level snake_case equivalents in `config.yaml`.
See [generic SSO](docs/authentication.md#generic-oauth-sso) for provider details.

To allow generic SSO users whose provider explicitly reports an unverified
email, set `config.genericRequireVerifiedEmail: false` (default: `true`). A
missing email or `email_verified` claim remains accepted. OIDC email handling
is unchanged. When disabled, email-based administrator matching can use that
unverified email; configure a provider-controlled email attribute or trusted
administrator groups.

### Custom CAs and additional resources

Mount a complete CA bundle from an existing ConfigMap or Secret in LiteGate's
namespace. For a local bundle, create the source first (use your namespace and
file path):

```bash
kubectl create configmap corporate-ca --namespace <namespace> \
  --from-file=ca-bundle.crt=/path/to/ca-bundle.crt
```

Choose exactly one source; `key` defaults to `ca-bundle.crt`:

```yaml
customCA:
  configMap: corporate-ca
  key: ca-bundle.crt
  mountPath: /etc/ssl/certs/litegate-custom-ca.pem
```

Use `secret: corporate-ca` instead of `configMap` for an existing Secret. The
chart creates the pod volume and read-only file mount, and sets `SSL_CERT_FILE`
to `mountPath`. This path is the destination inside the pod; it does not read a
file from your computer or create the source ConfigMap/Secret. Setting only
`key` or `mountPath` fails Helm rendering with a source-required error. Leave
`customCA: {}` to disable the mount. Include public roots in the bundle when
LiteGate also connects to public HTTPS endpoints.

To skip certificate verification for outgoing LiteLLM and SSO HTTPS requests:

```yaml
config:
  sslVerify: false
```

The default is `true`. This covers SSO discovery, token, JWKS, and UserInfo
requests as well as LiteLLM requests. Disabling verification removes server
identity checks; prefer `customCA` for private certificates. The setting does
not change ingress TLS or generic SSO's HTTPS URL requirement. After applying
either verification setting with Helm, restart the LiteGate Deployment so the
pod picks up the updated ConfigMap environment variables.

Use `extraObjects` for arbitrary cluster resources. For example, an OpenShift
Route can target the chart's Service without a dedicated Route option:

```yaml
extraObjects:
  - apiVersion: route.openshift.io/v1
    kind: Route
    metadata:
      name: '{{ include "litegate.fullname" . }}'
    spec:
      to:
        kind: Service
        name: '{{ include "litegate.fullname" . }}'
```

The chart's default pod and container security contexts enforce the image's
non-root UID/GID, drop all capabilities, prevent privilege escalation, apply the
runtime-default seccomp profile, and use `fsGroup: 10001` for the data volume.

LiteGate currently supports exactly one application replica because local users
and audit events use SQLite and operation cooldowns are held in process. The
chart enforces `replicaCount: 1`, uses a `Recreate` deployment strategy, and
routes readiness to the dependency-aware endpoint. Keep one replica until those
stores are moved to shared PostgreSQL/Redis services.

---

## Authentication options

### SSO (OIDC)

Works with any standard OIDC provider — Google, Azure AD, Okta, Keycloak, etc.

What to register with your identity provider:
- **Redirect URI:** `https://<your-domain>/api/auth/callback`
- **Grant type:** Authorization Code
- **Scopes:** `openid email profile`

Provider issuer URLs:
| Provider | Issuer URL |
|---|---|
| Google | `https://accounts.google.com` |
| Azure AD | `https://login.microsoftonline.com/<tenant-id>/v2.0` |
| Okta | `https://<domain>.okta.com/oauth2/default` |
| Keycloak | `https://<host>/realms/<realm>` |

#### Map SSO groups to LiteLLM teams

Use `oidc_group_team_mapping` to add users to existing LiteLLM teams when they
sign in. Values can be a single team ID or a list:

```yaml
oidc_groups_claim: "groups" # dotted paths such as realm_access.roles also work
oidc_group_team_mapping:
  Engineering: "team-engineering"
  AI-Platform:
    - "team-platform"
    - "team-shared-services"
oidc_require_team_mapping: false
```

Group matching is case-insensitive. Sync is additive: LiteGate adds all matched
memberships but does not automatically remove old ones, because LiteLLM member
removal can delete that member's team keys. The first matched team in
configuration order is applied to newly created or regenerated keys, enabling
LiteLLM's team model and budget policy. Existing keys need regeneration or an
administrator update. All mapped teams must already exist, and a mapping or
membership error fails login. Set `oidc_require_team_mapping: true` to also deny
users who have no mapped group.

### Local admin account

Set `local_auth_username` and `local_auth_password` in `config.yaml`. Both the SSO button and the local login form are shown simultaneously when both are configured.

**Remove the local account in production** by deleting those two lines from `config.yaml`.

---

## Key settings

To let owners and administrators reveal saved keys, set `save_api_keys_in_db: true`
in Docker Compose's `config.yaml`, or `config.saveApiKeysInDb: true` in Helm values.
The environment override is `SAVE_API_KEYS_IN_DB=true`. Storage defaults to off.
Enabled deployments replace **Regenerate key** with **Show API key** when a stored
copy exists. Older keys need one regeneration. Full keys are stored in plaintext
in the existing SQLite database and included in its backups; see
[optional API key storage](docs/configuration.md#optional-api-key-storage).

All API keys generated through the portal share the same policy, set in `config.yaml`:

```yaml
key_max_budget: 10.0          # max spend per key in USD
key_budget_duration: "30d"    # budget resets every 30 days
key_models:                   # restrict to these models (YAML list)
  - gpt-4
  - gpt-3.5-turbo
key_duration: "90d"           # key expires after 90 days
key_tpm_limit: 100000         # tokens per minute
key_rpm_limit: 1000           # requests per minute
```

Leave a setting out to use LiteLLM's default.

When a user regenerates a key, LiteGate transfers the old key's accumulated
spend to the replacement. The configured per-key budget therefore cannot be
reset through rotation. User and team budgets in LiteLLM remain recommended as
shared ceilings across all credentials and tools.

---

## Logo

Place your logo file in `frontend/public/` (e.g. `frontend/public/logo.svg`) then set in `config.yaml`:

```yaml
logo_url: "/logo.svg"
```

You can also use an external URL. When `logo_url` is blank, a dashed **"Your Logo Here"** placeholder is shown so you know exactly where the logo will appear. The logo is displayed with a preserved aspect ratio so it will never be stretched.

---

## Support ticket button

If you have a Jira/ServiceNow form for LLM Ops requests, set:

```yaml
support_ticket_url: "https://jira.example.com/create-ticket"
```

A visible "Open Support Ticket" button will appear next to the "Open LiteLLM Hub" button.

---

## Configuration reference

All `config.yaml` keys map directly to environment variables (uppercased). You can use either — environment variables take precedence.

| config.yaml key | Environment variable | Default | Description |
|---|---|---|---|
| `litellm_master_key` | `LITELLM_MASTER_KEY` | *(required)* | LiteLLM master key |
| `litellm_url` | `LITELLM_URL` | `http://localhost:4000` | LiteLLM proxy URL |
| `jwt_secret` | `JWT_SECRET` | *(required)* | Session token secret (≥32 chars) |
| `jwt_previous_secrets` | `JWT_PREVIOUS_SECRETS` | `""` | Comma-separated prior secrets accepted temporarily during rotation |
| `jwt_algorithm` | `JWT_ALGORITHM` | `HS256` | Portal-session signing algorithm |
| `jwt_expire_minutes` | `JWT_EXPIRE_MINUTES` | `1440` | Portal-session lifetime in minutes |
| `root_url` | `ROOT_URL` | `http://localhost` | Portal public URL (used for SSO redirect) |
| `cors_origins` | `CORS_ORIGINS` | local origins | Comma-separated browser origins allowed to call LiteGate |
| `oidc_issuer_url` | `OIDC_ISSUER_URL` | `""` | OIDC provider URL (blank = SSO disabled) |
| `oidc_client_id` | `OIDC_CLIENT_ID` | `""` | OIDC client ID |
| `oidc_client_secret` | `OIDC_CLIENT_SECRET` | `""` | OIDC client secret |
| `generic_client_id` | `GENERIC_CLIENT_ID` | `""` | Generic OAuth client ID |
| `generic_client_secret` | `GENERIC_CLIENT_SECRET` | `""` | Generic OAuth client secret |
| `generic_authorization_endpoint` | `GENERIC_AUTHORIZATION_ENDPOINT` | `""` | Generic OAuth authorization endpoint |
| `generic_token_endpoint` | `GENERIC_TOKEN_ENDPOINT` | `""` | Generic OAuth token endpoint |
| `generic_userinfo_endpoint` | `GENERIC_USERINFO_ENDPOINT` | `""` | Authenticated UserInfo endpoint |
| `generic_redirect_uri` | `GENERIC_REDIRECT_URI` | `""` | Override callback derived from `root_url` |
| `generic_scope` | `GENERIC_SCOPE` | `openid profile email` | Generic OAuth scopes |
| `generic_user_id_attribute` | `GENERIC_USER_ID_ATTRIBUTE` | `sub` | Stable UserInfo identity field |
| `generic_user_email_attribute` | `GENERIC_USER_EMAIL_ATTRIBUTE` | `email` | UserInfo email field |
| `generic_client_use_pkce` | `GENERIC_CLIENT_USE_PKCE` | `false` | Enable PKCE S256 |
| `generic_include_client_id` | `GENERIC_INCLUDE_CLIENT_ID` | `true` | Body credentials; false uses HTTP Basic |
| `oidc_redirect_uri` | `OIDC_REDIRECT_URI` | `""` | Callback URI registered with IdP |
| `oidc_authorization_endpoint` | `OIDC_AUTHORIZATION_ENDPOINT` | `""` | Manual authorization endpoint; set all three manual endpoints together |
| `oidc_token_endpoint` | `OIDC_TOKEN_ENDPOINT` | `""` | Manual token endpoint; set all three manual endpoints together |
| `oidc_jwks_uri` | `OIDC_JWKS_URI` | `""` | Manual signing-key endpoint; set all three manual endpoints together |
| `oidc_group_team_mapping` | `OIDC_GROUP_TEAM_MAPPING` | `{}` | SSO group to existing LiteLLM team ID or team-ID list; environment form is JSON |
| `oidc_require_team_mapping` | `OIDC_REQUIRE_TEAM_MAPPING` | `false` | Deny SSO login when no team mapping matches |
| `sso_default_team_id` | `SSO_DEFAULT_TEAM_ID` | `""` | Existing LiteLLM team added to every SSO user alongside mapped teams |
| `inherit_litellm_admin` | `INHERIT_LITELLM_ADMIN` | `false` | Inherit only the matching LiteLLM `proxy_admin` role |
| `local_auth_username` | `LOCAL_AUTH_USERNAME` | `""` | Admin username (blank = disabled) |
| `local_auth_password` | `LOCAL_AUTH_PASSWORD` | `""` | Admin password |
| `logo_url` | `LOGO_URL` | `""` | Logo image URL or path |
| `litellm_ui_url` | `LITELLM_UI_URL` | `""` | LiteLLM web UI URL (adds hub button) |
| `setup_guide_url` | `SETUP_GUIDE_URL` | `""` | Key usage guide URL (adds **Setup guide** to My key; blank hides it) |
| `support_ticket_url` | `SUPPORT_TICKET_URL` | `""` | Support ticket URL |
| `key_max_budget` | `KEY_MAX_BUDGET` | `null` | Budget per key (USD) |
| `key_budget_duration` | `KEY_BUDGET_DURATION` | `null` | Budget reset period |
| `key_models` | `KEY_MODELS` | `"[]"` | YAML list or JSON array of allowed models |
| `key_tpm_limit` | `KEY_TPM_LIMIT` | `null` | Tokens per minute |
| `key_rpm_limit` | `KEY_RPM_LIMIT` | `null` | Requests per minute |
| `key_duration` | `KEY_DURATION` | `null` | Key TTL |
| `key_team_id` | `KEY_TEAM_ID` | `""` | Fallback team for keys without an SSO-mapped primary team |
| `save_api_keys_in_db` | `SAVE_API_KEYS_IN_DB` | `false` | Store full keys in SQLite for owners and administrators to reveal |
| `local_users_enabled` | `LOCAL_USERS_ENABLED` | `true` | Enable admin-created local accounts and their administration page |
| `local_user_creation_enabled` | `LOCAL_USER_CREATION_ENABLED` | `true` | Allow new local accounts; existing ones keep working when `false` |
| `local_users_db_path` | `LOCAL_USERS_DB_PATH` | `data/litegate.db` | SQLite account database path |
| `audit_retention_days` | `AUDIT_RETENTION_DAYS` | `90` | Days to retain audit events before automatic cleanup |
| `audit_cleanup_batch_size` | `AUDIT_CLEANUP_BATCH_SIZE` | `1000` | Maximum expired audit rows removed per new audit event |
| `admin_emails` | `ADMIN_EMAILS` | `""` | Comma-separated SSO administrator emails |
| `management_api_key` | `MANAGEMENT_API_KEY` | `null` | Optional admin credential for `/api/v1` via `X-API-Key` |
| `sso_admin_groups` | `SSO_ADMIN_GROUPS` | `""` | Comma-separated SSO groups that receive admin access (earlier name: `admin_groups`) |
| `oidc_groups_claim` | `OIDC_GROUPS_CLAIM` | `groups` | ID-token group claim path; dot notation is supported |
| `oidc_scopes` | `OIDC_SCOPES` | `openid email profile` | OIDC scopes requested during login |

## Local users and persistence

Sign in with the bootstrap local administrator or an SSO account listed in `admin_emails`, then open the **Users** tab. Local accounts are stored with salted password hashes in SQLite.

To grant admin access by SSO group, set `sso_admin_groups` and point `oidc_groups_claim` at the claim in your provider's ID token. Examples: `groups` for a flat group claim or `realm_access.roles` for Keycloak realm roles. If the provider requires a groups scope, add it to `oidc_scopes`. Group matching is case-insensitive. Providers that return group-overage references instead of group names must be configured to emit the required group directly in the ID token.

Docker Compose persists the database in the `litegate-data` named volume. The Helm chart creates a 1 Gi persistent volume claim by default; set `persistence.existingClaim` to reuse an existing claim, or set `persistence.enabled=false` only if local-account persistence is not needed.

For storage supplied outside the chart, disable the built-in claim and add the
pod volume and matching container mount directly:

```yaml
persistence:
  enabled: false

extraVolumes:
  - name: external-data
    persistentVolumeClaim:
      claimName: litegate-data

extraVolumeMounts:
  - name: external-data
    mountPath: /app/backend/data
```

The image creates `/app/backend/data` with ownership for UID/GID `10001`. A
mounted volume must also be writable by that identity; the default pod security
context supplies `fsGroup: 10001` for supported volume types.

## Automation API

Open `/api/docs` for interactive OpenAPI documentation. The stable routes are under `/api/v1`; see [API.md](API.md) for credential options, bulk key updates, and user-management examples.


## Persistent SSO data and feature configuration

SSO-only deployments still use SQLite for saved key copies, identity bindings,
audit history and analytics. Keep its volume/PVC mounted at the configured path
across upgrades; enabling a new PVC does not move existing pod data. See
[Helm/Docker configuration and backup guidance](docs/governance-and-analytics.md).
