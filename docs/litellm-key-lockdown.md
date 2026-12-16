# Lock down key creation in LiteLLM

LiteGate's budgets and policies apply to the keys LiteGate creates. LiteLLM's
default `internal_user` role also lets a person create keys themselves, through
the LiteLLM Admin UI or by calling `/key/generate` with the key LiteGate gave
them. Those keys have no LiteGate limits. Two layers close this; use both.

## 1. LiteGate gives people the view-only role

LiteGate provisions people with LiteLLM's `internal_user_viewer` role. Viewers
use their keys for model requests and can see their own keys and spend, but
cannot create, update or delete keys. LiteGate keeps managing keys with the
master key.

- New people are created as viewers.
- An existing person with the plain `internal_user` role (or no role) is
  switched at their next sign-in, and in the background for people LiteGate
  already knows (local accounts, SSO sign-ins and organization members,
  including people the organization sweep discovers). The background pass runs at
  startup and after every organization synchronization until it succeeds; it
  does not read confirmed viewers again.
- Each switch is audited as `litellm.user_role_restricted`.
- Administrators and any other role are never changed.

This needs no setting. People who never sign in through LiteGate keep their
LiteLLM role, which is why the second layer matters.

## Extra keys people already made

Each person has one working key. When someone LiteGate manages has several,
LiteGate keeps one and **blocks** the others in LiteLLM, with or without an
organization hierarchy. This runs at startup, with every synchronization and at
sign-in, needs no setting, and never deletes a key.

**Which key is kept:** the key LiteGate issued. LiteGate recognizes it by its
stored copy (`SAVE_API_KEYS_IN_DB`), or by both its LiteGate alias and a
LiteLLM `created_by` other than the person. On older keys, where LiteLLM
recorded no creator, the alias is enough unless another key has better proof;
on a key the person made, a matching name counts for nothing. Without such a key, LiteGate keeps the one used most recently, then the
one with the highest spend, then the newest.

**Never blocked:** keys of LiteGate administrators and of anyone whose LiteLLM
role is not an ordinary user role, keys without an owner, people LiteGate does
not manage, LiteLLM Admin UI sessions, keys already blocked or expired, and keys
of a replacement in progress. Service account keys and leftovers of an
interrupted replacement are left working and audited as
`key.extra_unresolved`, as are failed blocks, which are retried. With
`SSO_ADMIN_GROUPS` set, people whose sign-in groups LiteGate has not stored are
checked at their next sign-in, because they might be administrators.

Each block is audited as `key.extra_blocked` with the key's name and a short
identifier, never the secret. The person sees the blocked names on **My key**;
administrators see them under **Needs attention** and in the people list on
**Organization**, and with the **Blocked** filter on **Keys**.

**Giving a blocked key back:** on **Keys**, block the person's current key, then
unblock the other. If you only unblock the extra one, two keys work and LiteGate
blocks one again within about a minute, audited with `blocked_again: true`.

With an organization hierarchy, spend on blocked keys still counts toward the
person's and the team's budget, so the working key's cap is lowered by it until
the budget period resets.
Regenerating replaces only the working key. Someone whose keys are all blocked
cannot create or regenerate a working one. Managed keys cannot be deleted through
LiteGate, because that would erase spend; deleting one in LiteLLM does.

## 2. LiteLLM allows only administrators to create keys

Add this to LiteLLM's `config.yaml` (not LiteGate's) and restart LiteLLM:

```yaml
litellm_settings:
  key_generation_settings:
    personal_key_generation:
      allowed_user_roles: ["proxy_admin"]
    team_key_generation:
      allowed_team_member_roles: ["admin"]
```

LiteGate is unaffected: it creates keys with the master key, which has the
`proxy_admin` role. Without LiteLLM Enterprise, a team member
is an admin only when a LiteLLM administrator created the team that way; such an
admin with the `internal_user` role can still create team keys, and loses that
with the view-only role.

## What was verified

Against the LiteLLM version pinned in
[`docker-compose.integration.yml`](../deploy/docker-compose/docker-compose.integration.yml)
(1.98.0), the [live integration tests](../backend/tests/integration/test_litellm_key_lockdown_live.py)
check that a person's own key cannot create a key or remove its budget,
while it still serves model requests and LiteGate still creates keys.
[More live tests](../backend/tests/integration/test_extra_keys_live.py) cover
extra keys people made with their own key. Repeat
the check after upgrading LiteLLM:

```bash
curl -s -X POST "$LITELLM_URL/key/generate" -H "Authorization: Bearer <a person's key>" -d '{}'
```

The request must fail.

LiteLLM's `general_settings.ui_access_mode: admin_only` can also keep people
out of the Admin UI, but LiteLLM applies it only to SSO sign-in.
