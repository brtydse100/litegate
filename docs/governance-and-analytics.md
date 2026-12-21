# Organization access, personal analytics, and budget planning

These LiteGate capabilities work without a LiteLLM Enterprise license. An
Enterprise deployment may additionally provide native team-admin roles and other
upstream features. LiteGate never disables upstream license or policy validation.

## Scoped Organization access

System administrators retain existing access. Anyone else gets Organization
access by being listed in `owners:` on a group in `organizationHierarchy`:

```yaml
organizationHierarchy:
  levels:
  - name: Division
    groups:
    - members:
      - name: Engineering
        litellmTeamId: engineering
        owners: [alice@example.com]
  - name: Team
    groups:
    - parent: Engineering
      members:
      - name: Platform
        userIds: [alice@example.com, oidc-subject-bob]
```

Owners may be set on any group. Each owner must also be listed in `userIds` of
a team without sub-teams, or LiteGate refuses to start. Values are user IDs from
the administrator **People** directory or emails; emails match
case-insensitively and only for verified SSO sign-ins, other IDs match exactly.
Authority applies to the owned group and its descendants, and multiple owned
groups are supported. Owners get scoped Organization capabilities only, never
global administration or native LiteLLM roles. A native LiteLLM team-admin role
does not grant Organization access. Backend checks run on every request;
configuration changes require the usual application restart or rollout.

Ordinary membership and possession of an API key do not qualify. Other
administrative APIs remain system-admin only. Parent names, other users, issues,
usage, and totals outside the authorized subtree are excluded from responses.

The People directory is read-only and available to system administrators even
when local password accounts are disabled. Search uses the upstream email
substring contract. Local password-account APIs and actions retain their existing
contracts; SSO/no-key accounts do not become local password accounts.

## Personal analytics

Every portal user can open **Analytics**, independently of group administration.
The service scans a bounded, paginated user roster once per aggregation pass,
then fetches complete daily usage aggregates with bounded concurrency. It never
uses the truncated raw-log summary as its data source.

An initial background refresh starts after application startup. Later passes
start hourly, allowing for the previous pass's work duration and never
overlapping. A pass taking longer than an hour delays the next pass rather than
starting competing collectors. The roster scan is limited to 100 pages of 100
users and 120 seconds; individual usage scans keep their existing pagination and
60-second limits. Previously known users are still refreshed after discovery
failure. Large installations should monitor refresh age and upstream latency.

The first refresh for a user reads the full retention window. Later passes read
only from the last stored day through today and merge those days into the
snapshot; days older than the retention window are dropped. Roster discovery
adds users without overwriting the email or sign-in source recorded at portal
sign-in. After a complete roster scan, users LiteLLM no longer lists and who have
not signed in for 24 hours are removed with their cached snapshots. Portal
sign-ins record the user at most once an hour unless their email or sign-in
source changes.

Indexed SQLite snapshots contain request/token/cost totals, daily/model data,
coverage, and last successful refresh time. Each complete user snapshot commits
atomically. Failure retains the previous snapshot; a first failure is displayed
as unavailable. Missing input/output metrics are unavailable, not fabricated zero
values. The UI defaults to the latest 30 days within retained coverage. Snapshot
budget values have the same refresh age; separate key/reset allowances stay
separate. These are historical reports, not request-time budget enforcement.

Dashboard reads query only local snapshots and always select the authenticated
owner. They cannot select another user, even through an added query parameter.
Raw logs, key secrets/hashes, and upstream API-key breakdowns are not returned.

## Configuration parity

| Backend YAML | Environment | Helm `config` | Default |
| --- | --- | --- | --- |
| `organization_sync_interval_seconds` | `ORGANIZATION_SYNC_INTERVAL_SECONDS` | `organizationSyncIntervalSeconds` | `900` |
| `analytics_enabled` | `ANALYTICS_ENABLED` | `analyticsEnabled` | `true` |
| `analytics_retention_days` | `ANALYTICS_RETENTION_DAYS` | `analyticsRetentionDays` | `90` |
| `analytics_batch_concurrency` | `ANALYTICS_BATCH_CONCURRENCY` | `analyticsBatchConcurrency` | `5` |
| `key_rotation_settle_seconds` | `KEY_ROTATION_SETTLE_SECONDS` | `keyRotationSettleSeconds` | `12` |

Environment mappings use JSON objects. Retention accepts 1–366 days; concurrency
accepts 1–20. Helm validates these types and rolls the pod when ConfigMap-backed
configuration changes. Docker/Compose reads the equivalent settings from its
mounted YAML or environment, followed by container recreation.

## Persistent storage, including SSO-only installations

The SQLite database contains saved key copies, SSO bindings, audit history,
analytics snapshots, and budget proposals. `local_users_db_path` names this shared
database; it is needed even when local password accounts are disabled.

Helm:

```yaml
persistence:
  enabled: true
config:
  localUsersDbPath: /app/backend/data/litegate.db
  saveApiKeysInDb: true
```

Both supplied Docker Compose deployments already mount `litegate-data` at
`/app/backend/data`. Keep the same Compose project/volume and database path during
upgrades. Do not remove volumes during an upgrade. Plain `docker run` also needs
a persistent volume mounted at that path. Set `save_api_keys_in_db: true` when
saved key reveal is needed; the database is used for other state even when this
setting is false. Use SQLite-aware backup before moving an existing live database
into a new PVC; enabling a PVC alone does not transfer the old pod's data.

An ephemeral database loses saved copies when its pod/container is replaced.
That does not revoke upstream credentials. Missing stored copies are not key
hashes that can be reversed. Preserve the database and owner instead of rotating
an otherwise valid key. Protect database backups because stored copies are usable
plaintext credentials.

## Budget planning and current enforcement boundary

Currency displays use exactly two decimal places for readability. Sub-cent
charges round to `$0.00` on screen; stored usage, allocation calculations and
numeric editing retain their full precision.

Budget planning is available whenever `organizationHierarchy` is configured and
stores allocations: team budgets are edited in a group's **Organization** panel
and member allowances in its **People** list. They cap members' keys (see
[Enforced equal splits](#enforced-equal-splits)). A parent team's budget is split
among its child teams; only teams without sub-teams have people, and their budget
is split among them in integer micro-dollars. Zero is a manual zero allocation; a
blank override means the equal share. Manual overrides persist across
recalculation. Conflicting revision edits are rejected transactionally.

People's manual amounts may add up to more than their team's budget. Such edits
are saved without a warning, because key caps stop spend at every budgeted team
anyway. For example, three people with $56 each can share a $100
team: if one is away, the others can use the whole $100, and once it is used
nobody in the team can spend more until the next reset. One person's amount may
not exceed their whole team's budget; an amount that is already higher may stay
or be lowered. Child teams' budgets may **not** add up to more than the
parent's: an edit that would do so, by raising a child or lowering the parent, is
refused with the amounts. A child without a budget counts with the budgets below
it. If configured budgets already exceed the parent's, LiteGate still starts,
shows a warning and accepts only edits that do not make it worse. An owner whose
own team has no budget can be refused because of a team above it; the message names
no team or amount, but trying amounts shows how much is still free there. Owners cannot edit the budget of the
top team they own or raise their own personal allowance, including indirectly:
they cannot raise the budget of the team they belong to, or of any team above it.
Only an owner of the parent team or a system administrator changes a team's
budget. The backend enforces this restriction even for direct API requests.

Existing per-key enforcement remains active. The page reports unknown used and
remaining amounts as unavailable. Its native Activate action returns 503. A native adapter and durable apply journal are covered by contract
tests, including aggregate member caps and verified decreases before increases.
They are not called from proposal editing.

## Enforced equal splits

Whenever `organizationHierarchy` is configured, group budgets are enforced as
key caps, which can lower existing caps. Budget planning only adds manual values
on top.

- A group is **budgeted** when it has `groupTotal` or a manual override for one
  of its members. Team budgets come only from configuration. In a team without sub-teams, a
  person with a manual override gets that amount and every other participating
  person gets the team's budget **divided by its number of participants**
  (overrides are not subtracted first). No administrator action is needed.
- **Spend stops at every budgeted team on a person's path.** Each pass caps a
  key at the lower of the person's share and their current-period spend plus the
  smallest unspent budget (budget minus the spend of its people) among their own
  team and each budgeted team above it, never below what they already spent. A
  team's spend is the sum of the spend LiteGate already observes for its people,
  with no extra LiteLLM requests. Requests between passes, and spend not yet
  observed for other people, can overshoot a team's budget until the next pass
  lowers the caps.
- **Participants** are members who signed in or already hold a key. Nobody is
  reserved a share before they use LiteGate. When someone signs in for the first
  time, every share in their group is recalculated. Sign-in lowers the
  affected caps at once; the next organization sweep applies any increases.
  Upgrading counts users who already signed in.
- `perUser` **never limits** a share or a manual amount. It applies only in the
  group that sets it, to people with neither, still limited by budgeted teams
  above them; groups below do not inherit it.
- Shares never fall below a member's current-period spend, so a newcomer only
  shares what is left. Shares are recalculated every pass from current spend,
  so a restart or a period reset is reflected, but a key is only rewritten when
  its share actually changes. Every enforced write collects current managed-key
  spend before pinning shares. Reconciliation reuses that roster while applying
  policy. Required decreases are verified before any increases; a failed read or
  decrease aborts the operation without raising caps. A person with conflicting
  or removed mappings is skipped (their key keeps its current cap) instead of
  failing everyone else's pass. They stay counted in their last team until their
  key is blocked or expired and its spend has reset, or the key is deleted.
- Enforced accounts support **one working key**.
  [Extra keys are blocked](litellm-key-lockdown.md#extra-keys-people-already-made)
  and their spend still counts. Someone who still has several working keys is
  skipped with a stored error instead of failing everyone else's pass.
  Additional key creation is rejected.
- Members replace their own key with **Regenerate key**. LiteGate first blocks the
  old key, waits `KEY_ROTATION_SETTLE_SECONDS` (12 by default; keep it above
  LiteLLM's `proxy_batch_write_at`) for batched spend writes, then creates
  the replacement starting from that spend and deletes the old key. If any step
  fails, the old key is unblocked and kept. A key left blocked by an interrupted
  replacement (for example a restart) is unblocked at the member's next sign-in
  or synchronization. After a restart that lost the database, the member must
  sign in again before replacing the key.
- Managed-key deletion, spend resets and Advanced spend edits are blocked. An empty key roster retains observed consumed spend rather
  than treating deletion as a period reset. Direct upstream changes and loss of
  process history still require operator review; this is not a durable spend ledger.
- Each pass uses one fixed set of shares. A sign-in or budget edit during a pass
  applies on the next pass, about a minute later; it never caps a key at zero.
  A temporary synchronization error does not remove a member from the split.
- Budget writes lock only the groups they can change: the member's current
  group, the group they came from and any group holding their key. Each reads
  those members' keys, from one bulk listing when that takes fewer requests, so sign-ins and key replacements in different groups
  run in parallel, and the minute-by-minute synchronization releases each group
  before the next. A returning member whose group and share are unchanged signs
  in without a budget pass. After a restart, operations read and lower every
  member first until the first full synchronization has run.
- A member moved to another managed group keeps their key: sign-in or the next
  synchronization moves it to the new group. Consumed spend follows the member,
  so the new group counts it and the previous group's share is released to its
  remaining members. First-time provisioning
  records the identity and participant under the same serialization lock before
  collecting spend. Deficit snapshots refresh their fallback spend floors even
  when allocation totals remain unchanged.
  Incomplete key records are hydrated through key-info and ownership is verified.
  An omitted source team stops writes if hydration cannot establish it; only an
  explicit `null` means the key is unassigned.
- Manual overrides saved for someone who has not signed in stay saved but
  inactive, and apply when that person first signs in. That can push the group
  into a deficit, which the Organization page's People list shows. If manual values exceed the group amount, automatic
  members are held at their current spend until an administrator fixes it.
- Each key keeps its own `duration` reset, so a group's total holds within each
  member's budget period rather than one aligned period. Until the next pass,
  existing members keep their previous, larger share after a newcomer joins.

Strict hierarchical enforcement remains unfinished: aligned reset/transfer
accounting and all supported request-path reservation guarantees must be verified
before native limits are activated. An Enterprise license alone does not prove
those conditions. The local 1.109.1 gateway accepts ordinary member budget updates
without a license, but unknown-priced/image/audio/batch workloads need separate
validation. Neither polling nor a LiteGate configuration lock enforces inference.

## Removed group retirement

Cleanup always runs. It changes only teams
LiteGate created (recorded when its own create request is confirmed), adopted
by name in version 2.23, or synchronized as a hierarchy group (including
explicit `litellmTeamId` teams); teams that were never part of the hierarchy
are never candidates. Candidates are teams of removed groups, a group's earlier
team after its ID changed, and the team of a configured group without people, such as a parent. A
configured `litellmTeamId` team or one referenced by another setting is never a
candidate. Each reconciliation pass handles them as follows:

- Members whose synchronized group now lives in another team are removed from
  it (`organization.membership_removed`). People moving between groups also
  leave their old managed teams as part of their own synchronization, and people
  that earlier versions also put in a parent team with `litellmTeamId` leave it.
- When a fresh read shows no members, no memberships and no keys, the team is
  deleted (`organization.team_deleted`) and forgotten.
- Anything else (unknown members, keys, a local identity still pointing at it,
  or an incomplete read) records `review_required` with the reason. A candidate
  is audited only when first found or when its reason changes (and once more
  after an application restart). Administrators also see it on the Organization
  page with what to do.
- Before a configured group's team is deleted, its settings are saved and later
  restored; if they cannot be read, the team stays.

LiteLLM's team delete cannot require the team to still be empty, so a member
or key added directly in LiteLLM between the final check and the delete is
removed with the team. Nothing is deleted while no organization groups are
configured.

## Startup and upgrade reliability

Startup initializes SQLite under a bounded write reservation and atomically
advances `PRAGMA user_version`. It adopts existing unversioned data without
rewriting users, keys, or SSO identities. Already applied migrations are skipped.
Ordinary reads/authentication/audit writes and readiness checks do not issue DDL;
connection contexts now close their handles. Failed migrations roll back.

Organization reconciliation remains separate and runs on its configured sweep. Its
warnings concern upstream policy synchronization, not repeated SQLite schema
migrations. The specific reported crash after three attempts has not been
reproduced; capture the actual traceback and previous-container events before
attributing it to a schema migration.
