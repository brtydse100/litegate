# Organization hierarchy and budgets

## Progressive organization navigation

The open Organization page refreshes hierarchy and membership status every
60 seconds, including migration issues. **Refresh organization** updates loaded
navigation and the selected report immediately. Usage reports remain lazy and
are refreshed on demand rather than polled in the background.

The Organization page renders from root-group metadata from LiteGate's
configured hierarchy and local identity records, then fills in spend. Root
groups appear as tabs; the selected root's direct children load immediately and
deeper groups load as you open them. The group table, budget split, metric cards
and **Needs attention** list take descendant spend totals from one request to
the organization overview, made once when the page opens, again on
**Refresh organization** and after a save in the edit panel; it reads the shared team listing described below.
Until it arrives, spend cells show placeholders and navigation stays usable.
The page does not request installation-wide usage or users before a selection.

Organization spend totals and the member table's budget-period spend come from
two shared bulk listings (all teams and all keys). Each listing is reused for a
minute after it arrives and shared by every open page; a failed listing is
retried after a minute. Opening the page therefore sends a few paged LiteLLM
requests instead of one per group or member. Installations with more than 5,000
keys or 20,000 teams skip the bulk listing and read per item, as before. When
the team listing is unavailable, or a team's entry lacks its spend, budget or
period, LiteGate reads that team individually. When the key listing is unavailable, it reads each
member's keys individually; a member absent from a successful listing has no keys
and shows no spend. Key changes and budget enforcement always read live data.

Select a group row to open its edit panel and usage report, or expand it to
fetch its direct children. When a branch would show more than three nested
levels, the table re-roots at the opened group and a breadcrumb leads back up.
The edit panel shows the group budget and per-person limit read-only: both come
only from configuration.
Deeper groups load the same way as you open them. Child lists, team
details, users and usage have separate loading/error states and retry controls;
navigation remains usable while a slow branch or chart request completes.
Fetched branches and selected data are cached for 60 seconds for quick revisits.

The edit panel splits a group's spend into its own team spend and each
sub-group's total. Select one or more top-level groups (or **All**); the cards,
**Needs attention**, spend split, group table and usage report combine the
selection. Usage charts aggregate the explicitly selected groups over the
selected date range as small cards: weekly spend and request bars, the groups
or members using the most tokens, and a donut of spend by model, each with two
summary figures. A list below ranks groups or members by spend, requests or
tokens. **Usage report**
with no group open reports on the selected top-level groups; with **All** it is
an organization-wide request, which can be more expensive. Existing hierarchy
policy and membership protections still apply. The legacy full-overview API remains available for existing clients;
the page uses it for spend totals alongside the children/detail endpoints
described in [API.md](../API.md).

LiteGate organizes users under configurable level labels and provides inherited
per-key allowances, aggregate budget tracking, and administrative usage graphs.
LiteLLM remains the source of truth for budgets, spend, and request enforcement.
This integration requires LiteLLM with a database and its key/team management APIs.
Detailed daily graphs also require `/user/daily/activity`; its availability depends
on the deployed LiteLLM version and license. Parent budget tracking does not add
request enforcement or require a nested-team enforcement feature.
LiteGate verifies the applied budgets rather than accepting ignored API fields.

## Configuration

The hierarchy is available in Docker/Compose, direct backend deployments, and
Helm with the same schema and policies. Declare `organizationHierarchy` at the
**top level** of `config.yaml` for Docker/direct deployments, or at the **top
level** of Helm values (outside `config`). The default `levels: []` disables
the feature. You can configure up to eight levels. A complete inline example:

```yaml
organizationHierarchy:
  levels:
    - name: "Division"
      groups:
        - members:
            - name: Engineering
              litellmTeamId: engineering
              owners: ["local:alice"]
              budget: { duration: "30d", groupTotal: 5000 }
            - name: Marketing
              litellmTeamId: marketing
              budget: { duration: "30d", groupTotal: 2000 }

    - name: "Business Unit"
      groups:
        - parent: Engineering
          members:
            - { name: Digital }
        - parent: Marketing
          members:
            - { name: Campaigns, ssoGroups: ["campaign-users"] }

    - name: "Squad"
      groups:
        - parent: Digital
          members:
            - { name: squad1, ssoGroups: ["squad1-users", "external-squad1"], budget: { perUser: 100 } }
            - { name: squad2, ssoGroups: ["squad2-users"], budget: { perUser: 50 } }
            - { name: squad3, userIds: ["local:alice"] }
            - { name: squad4, ssoGroups: ["squad4-users"] }
        - parent: Campaigns
          members:
            - { name: Social, ssoGroups: ["social-users"] }
```

People (`userIds` and `ssoGroups`) belong only on teams without sub-teams; a
group with sub-teams that lists people makes LiteGate refuse to start.
`owners` may be set on any group and grants Organization access to that group
and its sub-teams; each owner must also be listed in `userIds` of a team without
sub-teams (see [scoped access](governance-and-analytics.md#scoped-organization-access)).

`members` lists **groups within that level**, rather than people. Each bundle
declares its `parent` once, referencing the immediately preceding level. Root
bundles omit `parent`. Level order comes from the list. Group names must be
unique within each level. All labels and names are deployment-defined. Invalid
parents, conflicting mappings, duplicate names, and invalid budgets are rejected.

Every group has its own distinct LiteLLM team ID; the team exists only [while
someone needs it](#teams-exist-only-while-someone-needs-them). Roots require `litellmTeamId`;
children may set one explicitly or use the ID LiteGate derives from their path.
Renaming a group also requires updating its children's `parent` names.

### LiteLLM team IDs

The derived ID is `litegate-<path>`: `Engineering` / `Platform` becomes
`litegate-engineering-platform`, and `Platform Team` below `Engineering` becomes
`litegate-engineering-platform-team`. It depends only on the group's own path:
letters become lower case, accents are dropped, and spaces and punctuation
become one hyphen. Only when letters or symbols have no A-Z form (such as Hebrew
or emoji), or the path is very long, is a short hash of the path added so that
different groups stay apart.

If two groups would get the same ID, for example `Platform Team` and
`Platform-Team` or names that differ only in upper and lower case, LiteGate does
not start and names both. Rename one or set its `litellmTeamId`.

A renamed or new group can also get the ID of a group that is no longer there.
If everyone in that LiteLLM team now belongs to the new group, as after a small
rename, the team is kept with its settings (audited as
`organization.team_reassigned`). Otherwise nobody joins it: administrators see
who or what is still in it, and once it is empty LiteGate replaces it with a new
team without the former group's settings. To keep the team as it is, set
`litellmTeamId` to its ID.

LiteGate never takes over a team by its name or ID. If LiteLLM has a team with
the same name as a group, or one with the derived ID that LiteGate did not
create, it stays untouched and administrators see it under **Needs attention**.
To use that team for the group, set `litellmTeamId` to its ID.

### Each person is in one team

In LiteLLM a person belongs only to their own team, not to the teams above it.
Budgets and spend of parent groups are calculated by LiteGate from the teams
below them, so nothing is lost. Versions up to 3.0 added people to every team on
their path; LiteGate removes those memberships by itself after the upgrade. Keys,
spend and budgets do not change. Memberships in teams that LiteGate does not
manage, or that `ssoDefaultTeamId` and `oidcGroupTeamMapping` name, stay; people
below a parent team that these settings name also join it when they sign in.

Someone whose key is still in a parent team stays there until the key has moved,
because LiteLLM deletes a removed member's keys in that team. LiteGate does not
move the keys of an administrator with several keys: move those keys in LiteLLM
before removing the person yourself.

### Teams exist only while someone needs them

LiteGate creates a group's team when the
first person mapped to it exists in LiteLLM: at their first sign-in, or when the
synchronization finds a configured `userIds` entry there. Until then the group
appears with zero people and spend, and its budgets can be edited as usual.

When a configured group has no people of its own and its team has no members and
no keys, LiteGate deletes the team. That includes parent groups, unless they have
`litellmTeamId`. Spend recorded on a deleted team itself, for example from before
people moved to the teams below it, no longer counts in the group's total. Its LiteLLM settings (models, limits,
guardrails and so on) are kept in LiteGate's database and put back, under the
same ID, when someone joins again. Teams with `litellmTeamId`, and teams other
settings refer to, are never deleted while they are configured.

### Upgrading from hashed or adopted team IDs

Earlier versions named teams `litegate-org-<hash>` or reused a LiteLLM team by
name. After the upgrade LiteGate moves each group by itself:

1. It creates the team with the readable ID and copies the earlier team's
   settings: models, aliases, rate and parallel limits, blocking, guardrails,
   permissions, other metadata and default member limits.
2. It reads the new team back. Until every setting is confirmed nobody in the
   group moves, and administrators see the reason under **Needs attention**.
   People keep using their keys, but signing in to LiteGate is refused with an
   explanation until this is resolved.
3. Each person's own rate limits in the earlier team are copied, then their
   keys move with their spend.
4. The earlier team is deleted once it has no members and no keys.

An interrupted move continues on the next pass. The same steps apply when you
remove `litellmTeamId` from a group. Adding `litellmTeamId` moves people to the
team you name with the settings it already has.

LiteLLM keeps past team usage under the earlier team ID, so its own team usage
pages show the history there and the new team starts at zero. LiteGate's
organization usage report includes both. Key spend and budgets are unaffected.
Keep a database backup, and do not run the earlier version again afterwards: it
refuses to start on the upgraded database.

### Cleaning up after a restructure

LiteGate also empties and deletes teams that were part of the hierarchy (created,
adopted, or an explicit `litellmTeamId` team it synchronized) once they leave
the configuration. For example, if groups
A, B and C become A and B, and C's people move to B:

1. Each person's keys move to B with their spend, as for any group change.
2. People who moved leave the teams outside their new path
   (`organization.membership_removed`).
3. C is deleted when a fresh read shows no members and no keys
   (`organization.team_deleted`).

Teams that were never part of the hierarchy, and teams referenced by other
settings (SSO default team, key team and group mappings) are never changed.
Nothing is deleted while no groups are configured or LiteLLM cannot be read.

People who could not leave yet and keys LiteGate does not know keep a team. Administrators (not owners)
then see it on the Organization page under **Needs attention**, with who or what
is left and what to do. LiteLLM deletes a person's keys in a team when you remove
the person from it, so move keys that are still needed first. See
[removed group retirement](governance-and-analytics.md#removed-group-retirement).

### Docker and Compose

Add the block above to `deploy/docker-compose/config.yaml`, alongside settings
such as `litellm_url`. Both supplied Compose files mount that host file read-only
at `/app/backend/config.yaml`; no extra mount is needed for inline YAML. The
[smaller YAML example](examples/organization-hierarchy.yaml) is also ready to
merge into that file.

Alternatively, add an `environment` block to the existing `litegate` service in
your Compose file. `ORGANIZATION_HIERARCHY` takes a JSON object with `levels` at
its root, without the `organizationHierarchy` wrapper:

```yaml
services:
  litegate:
    environment:
      ORGANIZATION_HIERARCHY: >-
        {"levels":[
          {"name":"Division","groups":[{"members":[
            {"name":"Engineering","litellmTeamId":"engineering",
             "owners":["alice@example.com"],"budget":{"duration":"30d"}}
          ]}]},
          {"name":"Team","groups":[{"parent":"Engineering","members":[
            {"name":"Platform","userIds":["alice@example.com","local:operator"],
             "budget":{"perUser":50}},
            {"name":"Applications","ssoGroups":["engineers"],"budget":{"perUser":100}}
          ]}]}
        ]}
```

This is the same hierarchy as the complete [JSON example](examples/organization-hierarchy.json).
For plain Docker, pass the same JSON with `-e 'ORGANIZATION_HIERARCHY=<JSON>'`.
Environment variables override YAML settings; choose one inline source to avoid
stale overrides. Leave `organization_hierarchy_file` / `ORGANIZATION_HIERARCHY_FILE`
empty when using inline levels. A nonempty file path and nonempty inline levels,
even from different sources, fail startup rather than selecting one.

Settings and hierarchy files load at startup. From `deploy/docker-compose`, apply
changes to the release-image deployment with:

```bash
docker compose -f docker-compose.image.yml up -d --force-recreate
```

Use `docker compose up -d --force-recreate` for the local-build Compose file
after building its image. Recreating applies changed service environment and
mounts as well as changed file contents. Reconciliation updates configured team
and key policy periodically; it does not reload configuration from disk.

For a direct backend deployment, LiteGate reads `backend/config.yaml`, falling
back to the repository-root `config.yaml` only when the first file is absent.
Restart the backend after changes. Helm serializes top-level
`organizationHierarchy` into `ORGANIZATION_HIERARCHY` and rolls out inline changes.

## JSON file input

Instead of inline configuration, save the [JSON hierarchy value](examples/organization-hierarchy.json)
as `organization.json`. Its root is `{"levels": [...]}` without an
`organizationHierarchy` wrapper. `userIds`, `ssoGroups`, parent links, and budgets
use exactly the same validation and resolution as inline hierarchy configuration.
The [YAML sample](examples/organization-hierarchy.yaml) includes the inline wrapper;
do not save that wrapper in the JSON file.

For direct deployment, set `organization_hierarchy_file: organization.json` in
`config.yaml`, or `ORGANIZATION_HIERARCHY_FILE=organization.json`. Relative paths
resolve against `backend/`. Leave inline levels empty or omit the inline setting.
Nonempty inline levels plus a nonempty file path fail startup. Environment values
retain precedence over YAML. The file must be readable UTF-8 JSON and is validated
at startup; missing, unreadable, malformed, and invalid files stop startup with an
actionable error. There is no file watcher; restart after editing.

For Docker Compose, save `organization.json` beside `deploy/docker-compose/config.yaml`
and set this in that config file:

```yaml
organization_hierarchy_file: /app/backend/organization.json
```

Add the read-only file mount to the existing `litegate` service in the Compose
file you run, keeping the config and SQLite mounts:

```yaml
services:
  litegate:
    volumes:
      - ./config.yaml:/app/backend/config.yaml:ro
      - litegate-data:/app/backend/data
      - ./organization.json:/app/backend/organization.json:ro
```

The host file must exist and be readable by the container's UID/GID `10001`.
The setting uses the destination **inside the container**, not the host path;
relative file settings resolve against `/app/backend` there. Recreate the service
with the command above after adding a mount or changing the file. For plain
Docker, use `--mount type=bind,src=<absolute-host-path>,dst=/app/backend/organization.json,readonly`
and `-e ORGANIZATION_HIERARCHY_FILE=/app/backend/organization.json`.

Inline YAML is the recommended input. JSON input reads the **same structure** from
a separate file and adds no features; use it only when another tool generates the
hierarchy. Choose one of them.

For Helm, create a ConfigMap in the release namespace:

```bash
kubectl create configmap litegate-hierarchy --from-file=organization.json=docs/examples/organization-hierarchy.json
```

Then set this **top-level** values block:

```yaml
organizationHierarchyFile:
  configMap: litegate-hierarchy
  key: organization.json
  mountPath: /etc/litegate/organization.json
```

The default is `organizationHierarchyFile: {}` (off). With a ConfigMap selected,
`key` defaults to `organization.json` and `mountPath` to
`/etc/litegate/organization.json`. The destination must be an absolute file path.
The chart mounts the selected key read-only using `subPath` and sets
`ORGANIZATION_HIERARCHY_FILE` automatically. Nonempty inline hierarchy levels
cannot be combined with the file. A key or path without a nonempty `configMap`
is rejected. No Secret or additional enable toggle is required.

Inline configuration keeps its existing rollout checksum. File option changes
also trigger rollout, but edits to the external ConfigMap's contents do not.
Because `subPath` mounts and startup loading do not refresh automatically, restart
the deployment after updating the ConfigMap:

```bash
kubectl rollout restart deployment/<release-name>-litegate
```

Use your deployment's actual name (a name override may change it). This file input
adds no new authentication, email-verification, identity-binding, or budget policy.
The removed `organization_mapping_file` setting and its standalone schema remain
unsupported.

## Membership

`ssoGroups` matches any listed group name or ID from the verified login provider,
case-insensitively. The existing `oidcGroupsClaim` setting supports dotted claim
paths and applies to OIDC and generic OAuth. `userIds` matches exact internal IDs,
including local accounts such as `local:alice`; the Local users page shows IDs.

One group may use `ssoGroups` and `userIds` together; matching either is enough:

```yaml
- name: Platform
  ssoGroups: ["platform-users"]
  userIds: ["alice@example.com", "local:bob"]
  owners: ["alice@example.com"]   # Team admin of Platform
```

A match assigns the group; its parents follow from the hierarchy. Multiple matches must lie on
one path; the deepest compatible match wins. A higher-level match does not guess
a child. Conflicting paths reject login before a session is issued. A removed
mapping for a previously managed user blocks new login and key creation/replacement until
an administrator resolves it. A hierarchy match satisfies `ssoRequireTeamMapping`.
Verified removed or conflicting claims are saved before rejecting login, so
existing sessions also lose permission to create or replace a managed key.
Existing flat mappings remain supported, with the hierarchy's deepest match taking
priority for managed key ownership. Flat mappings and the default SSO team cannot
automatically add memberships in other managed teams; those memberships come from the
resolved hierarchy path. Mappings to other, unmanaged teams remain supported.

SSO users appear after successful login. Explicit IDs already present in LiteLLM
can synchronize before their next login. Stored claims come from the last verified
login; users sign in again after provider-side membership changes. This feature
does not add SCIM, LDAP, or identity-provider polling.

## Budgets

With [budget windows](configuration.md#budget-windows-nightly) on, a team's window
budgets and splits replace `groupTotal`, `perUser` and `duration` described here.

### Moving an existing installation into the hierarchy

1. Retain the existing SQLite data volume and LiteLLM database. Add
   `organizationHierarchy` to the deployment configuration, using existing team
   IDs where appropriate. List existing users under `userIds` by exact ID or
   SSO email; local accounts require an exact ID such as `local:alice`.
2. Restart/redeploy LiteGate. Startup discovers configured existing users,
   adds missing memberships and updates their existing keys in place. No
   account import, key regeneration, credential redistribution or spend reset
   is needed. Assignments based only on `ssoGroups` apply at the next verified
   SSO login because LiteGate cannot infer provider claims from a remote email.
3. Check the Organization page's synchronization issues. A reconciliation pass
   first applies and verifies the key policies for all discovered users, then
   finalizes individual budgets. This lets users sharing an old native team cap
   complete together in the same pass. Shared caps remain until every affected
   credential is protected; unknown or conflicting assignments require review.

Transient failures retry automatically on the next sweep and after restart,
continuing from the existing identities and key policies. Successful updates are
idempotent. Fix reported identity conflicts or unsupported upstream policy rather
than deleting/recreating users. Secrets, key IDs, aliases, spend, model access and
rate limits remain intact. Configured hierarchy budgets deliberately replace
the old key allowance; lowering the allowance below current spend can immediately
block further paid requests. Removing hierarchy configuration is not a rollback
of the remote policy changes; preserve a configuration/database backup before
rollout and review any policy reversal deliberately.

Discovery conflicts and unresolved configured selectors appear in the Organization
page's synchronization issues even before a user record can be adopted. The list
refreshes each reconciliation pass and clears resolved conflicts automatically.
Missing users remain pending until their first login or upstream provisioning;
ambiguous email matches require an exact `userIds` assignment.

Migration checks the key's previous team even when that team is outside the
new hierarchy. Blocking, model, rate or permission controls on a source team
are not inherited automatically: LiteGate retains the old key assignment and
reports the source team for administrator review. Resolve these restrictions in
LiteLLM before retrying; migration never silently replaces them with broader access.

`perUser` applies only to the group that sets it; groups below do not inherit
it. It is the key allowance of people who have neither their own amount nor a
share of a team budget, so in a team with `groupTotal` it has no effect, and it
never limits an amount an owner sets. In the example squad1's people get $100
and squad2's $50; squads 3 and 4 set none, so their people stop only at
Engineering's $5,000. A team with neither a `perUser` nor a `groupTotal` on it or
above it has no key budget limit.

Team budgets (`groupTotal`) and per-user limits come only from this
configuration (Helm values or `config.yaml`). Nobody changes them in the portal,
including system administrators; owners and system administrators set each
person's amount within them.

The `perUser` value is the allowance on each user's unique key; the
configuration name is retained for compatibility. The key belongs to the deepest
matched group, including users assigned directly to a middle level. Duplicate
personal-user and team-member caps are removed only after the key policy is
applied and verified. Normal creation remains limited to one key per user,
including concurrent creation requests. Extra keys a person made in LiteLLM are
[blocked automatically](litellm-key-lockdown.md#extra-keys-people-already-made);
what they spent lowers the cap of the person's working key.

`groupTotal` is allowed at any level. A parent's budget is split among its child
teams, a team without sub-teams shares it among its signed-in people, and spend
stops at every budgeted team on a person's path through
[enforced equal splits](governance-and-analytics.md#enforced-equal-splits).
Engineering's $5,000 target compares against direct-team and descendant-team
usage, counting each distinct team once.
Managed teams have no native shared spend cap; individual keys enforce each
person's allowance and the team budgets on their path. Native shared budgets on unrelated, unmanaged teams remain
unchanged. Detailed historical user graphs attribute usage to current membership.

Omitted or null `perUser` sets no per-user limit for that group. Tracking targets omitted or
null have no threshold. `0` is zero key allowance, not unlimited; LiteLLM can still serve
explicitly free models. `duration` inherits independently and accepts values
such as `30d` (30-day duration) or `1mo` (calendar month), using LiteLLM's reset
behavior. A null duration means no automatic reset.

LiteGate clears and verifies personal/member caps and default member caps on
managed teams. Before removing an old native shared cap, every affected key must
match its owner's configured allowance and assignment. Unknown or unmigrated
credentials keep that old cap in place and produce a synchronization warning.
Spend, model access, roles and rate limits are preserved. Missing verification
records block normalization rather than being interpreted as an unlimited budget.

LiteGate reconciles all group teams and known users on a full sweep every
`organization_sync_interval_seconds` (default 15 minutes) with bounded
concurrency, sooner after a change to a person's amount, and again during
managed login/key creation. Changes that are not edits wait for the next full
sweep: caps raised after a budget-period reset, newly listed explicit users, and
key budgets changed directly in LiteLLM are repaired within one interval.
A sweep first reads all keys, users and group teams in bulk, records everyone's
spend, and leaves people alone whose key, caps, memberships and stored state already
match. Only groups with a difference are read again under their lock and
synchronized, so an unchanged sweep sends about one request per group plus one per
100 keys, users and teams (an extra key listing is read for extra keys). If a bulk
listing fails, lacks a field budgets depend on, changes while it is read, or needs more pages than there are people,
LiteGate reads person by person instead.
An explicit-user discovery failure is logged independently and does not prevent
that cycle from updating teams and known users.
Synchronization and key issuance serialize per user. A slow user's key update
does not hold a lock across other users; team policy writes serialize only
while that shared policy is being synchronized. Each queued operation rereads
the current verified membership before applying its policy.
Policy writes preserve accrued spend and leave unchanged reset durations out of
update requests. Changing
only an allowance retains its existing reset window; changing the duration uses
LiteLLM's reset scheduling. Lowering a cap below current spend may prevent further paid
requests immediately. Failures are shown in the admin dashboard.

**Rate limits:** Hierarchy budgets are USD spending allowances, not request or token rate limits.
`perUser` sets the spend allowance of keys without a share; `groupTotal` is split and
enforced as described above. Neither field sets requests per minute (RPM), tokens per minute
(TPM), or concurrent request limits, and the hierarchy has no inherited rate-limit
fields. For newly generated keys, use root-level `key_rpm_limit`, `key_tpm_limit`,
and `key_max_parallel_requests` in `config.yaml` (or their uppercase environment
variables). Configure team and existing-key rate limits in LiteLLM. These controls
are independent of budget duration and are not aggregate hierarchy limits.

Legacy `KEY_MAX_BUDGET` and `KEY_BUDGET_DURATION` do not apply to managed keys.
All existing owned keys, including keys assigned to an unmanaged team or another
hierarchy path, adopt the deepest configured team with the inherited key
allowance during login and reconciliation. Migration supports at most 500 keys
per user and preserves existing secrets and spend. Review old and new budget
windows; LiteGate does not reset spend. Rotation carries accrued key spend into the replacement, whose
reset schedule is established by LiteLLM for that new key.
Rotation verifies live owned-key counters after replacement policy updates and
before deleting originals. If LiteLLM cannot confirm carried spend, LiteGate
rejects the rotation and revokes the replacement, retaining the original key.
### Moving people between teams

When Helm moves a person to another team, their next sign-in or the next
synchronization pass does the rest; no administrator action is needed when the
old team is one LiteGate manages (in the hierarchy now, or created, adopted or
synchronized as a hierarchy group before):

- Their keys move to the new team with their spend and take the new team's
  settings. Model, blocking, permission and rate settings of the old team (or of
  the person's membership in it) stop applying; each moved key is audited as
  `organization.key_moved` with the key alias, the old and new team and the
  settings that no longer apply. Key secrets are never recorded.
- They leave managed teams outside their new path
  (`organization.membership_removed`).
- An old team that is no longer in Helm is deleted once it is empty (see
  [Cleaning up after a restructure](#cleaning-up-after-a-restructure)).

What still needs an administrator, shown in plain language to the person on
**My key** and to administrators and owners on the **Organization** page:

- **The key is in a team LiteGate does not manage and that team sets models,
  blocking, permission or rate settings.** The message names the team and the
  exact settings (for example `models, rpm_limit`). Remove them from that team
  in LiteLLM, or set them on the new team first; the move finishes on the next
  pass.
- **Conflicting mappings.** The message names the matching `userIds`/`ssoGroups`
  entries and the team paths they point to; remove one so they lead to one team.
- **A removed mapping.** The message names the user ID, email and sign-in groups
  that no team lists any more; add one of them to a team, or retire the key.
- **More than one working key.** LiteGate blocks extra keys itself; this message
  stays only when it could not, or when it is unclear which key is extra (for
  example an administrator's keys). Block all but one on the **Keys** page. Until
  then that person's caps stay as they are and their spend still counts, while
  the rest of the team synchronizes normally. An administrator can still sign
  in meanwhile.

Managed budgets and membership are read-only in LiteGate. Managed teams cannot
be deleted or used for manual member moves. Bulk-key budget/team changes report
per-item failures. Model, rate-limit, and blocking controls remain available.
Reconciliation reasserts configured policies after drift in LiteLLM. Disabling
the feature leaves upstream teams, budgets, membership, and keys intact; review
them when retiring the configuration.

LiteGate records a user's assigned team before changing their managed keys.
An unsuccessful response or verification keeps that team binding and reports a
synchronization error. Retrying synchronization resumes the move; a subsequent
configuration change uses the current mapping without resetting key spend.

The personal dashboard shows the allowance LiteLLM currently enforces, with a
warning for policy drift or removed mappings. Budget lookup outages leave key
metadata and the regeneration action visible, with budget/spend marked
Unavailable. A failed key listing does not offer key creation. Cancellation
during managed key verification or rotation cleanup revokes the undelivered
replacement before the operation finishes.

## Dashboard and reporting

Administrators open **Organization** to filter users and graphs by any level,
inspect effective allowances and current-cycle spend, and compare daily spend,
tokens, logged requests, groups, and models. Group owners
(`owners:`) can access their authorized subtree; native LiteLLM team-admin roles,
other ordinary users and all LiteLLM-key identities remain denied.
See [scoped access and budget planning](governance-and-analytics.md).

Groups without child groups show **Usage by member**, with each person's email
or user ID and spending for the selected dates. The metric selector also shows
individual tokens and logged requests. These totals include all selected members,
including those with zero usage, and reconcile with the report total. Higher
levels retain the child-group breakdown. The user table separately displays
**Budget-period spend / per-key allowance**, which is independent of the chart's
date filter and can differ after budget resets.
Spend chart labels adjust their precision for small amounts, and usage bars
scale to the largest value in the selected results. The personal dashboard reads
live key counters; historical chart totals do not overwrite current budget
counters or reconstruct counters that have already been reset.
If an older report omits the member breakdown, the chart retains group totals
with an explicit unavailable message rather than treating members as zero usage.

Parent groups start collapsed. Use the arrow beside a parent to show or hide its
children, and select a group name to filter the dashboard. Collapsing a parent
keeps the current filter; selecting a group through a chart expands its ancestors
in the navigation. If a selected group is removed or renamed during a hierarchy
refresh, the filter and pagination reset to All groups.

Charts use UTC daily aggregates, bounded concurrency, and a short process-local
cache. A report supports at most 90 days between dates and 500 users; select a
smaller group when necessary. Each user's analytics fetch follows up to 20
pages of 1,000 underlying daily records with a 60-second deadline, summing all
per-page daily and model aggregates. A page-limit error asks for a shorter date
range; a deadline returns `504`. Incomplete or unavailable upstream data produces
an error instead of partial totals. Required metrics, finite non-negative values,
integer counts, dates, and model breakdowns are validated before a fetch enters
the cache. A corrected retry can therefore recover immediately from malformed
data. Dashboard loads do not scan raw spend logs.
Logged requests count upstream attempts, including retries, rather than all
gateway requests. Reporting totals are independent of budget resets.

Failed or cancelled reports cancel and await outstanding user analytics fetches.
Group breakdowns use group IDs for aggregation and chart drill-down. `Direct members`
is the display label for direct assignments, with a null ID; a child group with
that same name remains a separate, selectable bucket with its own ID.

Reports attribute the selected period to **current membership**. Moving a user
changes where their earlier usage appears; these graphs do not reconstruct
historical membership or replace LiteLLM's budget ledger.

Verified user IDs, emails, group values, and synchronization status use the
existing SQLite database. Identity-provider tokens are not stored. Keep the
existing single-replica deployment and persistent volume. The public demo uses
synthetic organizations and usage, without a backend or credentials. Its shared
30-day UTC dataset reconciles member, group, daily and model reporting totals
with the displayed demo budget-period spend. Shorter date ranges use that same
dataset; dates before the demo period have zero usage.

## Individual SSO email assignments

Use the existing `organizationHierarchy` (`organization_hierarchy` or
`ORGANIZATION_HIERARCHY` for backend configuration). Each member's `userIds`
accepts exact existing user IDs and SSO email addresses. Email matching trims
whitespace and ignores case; existing ID matching remains exact. Authenticated SSO claims can match by email. Startup can also discover an
existing remote account as an operator assignment; local accounts require exact IDs.

Email and `ssoGroups` matches use the same single-path resolver. People match
only teams without sub-teams, which inherit budgets from their ancestors. Conflicting
paths reject access rather than selecting one by order. Team membership, key
migration, and enforced allowances use the existing hierarchy lifecycle.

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
of `ORGANIZATION_HIERARCHY`, not a separately mounted mapping file.
