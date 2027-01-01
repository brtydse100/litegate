# LiteGate release notes

Release notes list breaking changes, features, bug fixes and internal changes,
each with a link to its pull request. Versions up to 3.2.3 use an older format.
For an exhaustive history, see the [changelog](../../CHANGELOG.md).

| Version | Main change |
| --- | --- |
| [3.4.0](v3.4.0.md) | A setting to stop creating local accounts, and a shorter People page |
| [3.3.0](v3.3.0.md) | One Status & audit log page, and Keys and People search as you type |
| [3.2.3](v3.2.3.md) | Faster health checks that no longer count every key |
| [3.2.2](v3.2.2.md) | Slim default Helm and Docker configuration files |
| [3.2.1](v3.2.1.md) | Used-up allowances stay closed beside a blocked key, and a clearer owner budget card |
| [3.2.0](v3.2.0.md) | Team budgets and per-person limits come only from configuration, and used-up budgets stay closed |
| [3.1.2](v3.1.2.md) | People share their team's budget, and the key-budget migration option is removed |
| [3.1.1](v3.1.1.md) | Safer team moves: keys and sign-in are protected while people leave parent teams |
| [3.1.0](v3.1.0.md) | One LiteLLM team per person, child budgets within the parent's and simpler Helm settings |
| [3.0.0](v3.0.0.md) | Organization owners, readable team IDs, one key per person, automatic team moves and faster synchronization |
| [2.23.2](v2.23.2.md) | People provisioned as LiteLLM viewers so keys cannot be created outside LiteGate |
| [2.23.1](v2.23.1.md) | Browser-tab icon and custom logos shown in the mark's square tile |
| [2.23.0](v2.23.0.md) | Teams reused by name on restructure, opt-in cleanup of removed teams, and faster admin pages |
| [2.22.2](v2.22.2.md) | Faster, more reliable multi-platform image builds |
| [2.22.1](v2.22.1.md) | Separate Audit log page and refreshed screenshots |
| [2.22.0](v2.22.0.md) | Apple-style redesign, combined departments, compact usage report, and team-owner budget splitting |
| [2.21.0](v2.21.0.md) | Redesigned portal, far fewer LiteLLM requests for large organizations, and a setup guide link |
| [2.20.3](v2.20.3.md) | Self-service key replacement with enforced budgets and automatic group transfers |
| [2.20.2](v2.20.2.md) | Clear key-page messages after restarts, dismissible notices, and verified team budget authority |
| [2.20.1](v2.20.1.md) | Two-decimal currency displays and clearer team budget allocation authority |
| [2.20.0](v2.20.0.md) | Opt-in equal budget splits, verified cap decreases, and accounting safeguards |
| [2.19.0](v2.19.0.md) | Personal analytics, scoped Organization access, People directory, reliable SQLite startup, and budget proposals |
| [2.18.0](v2.18.0.md) | Per-model key budgets, discovered Advanced policy fields, and progressive organization loading |
| [2.17.0](v2.17.0.md) | Independent portal messages, shared login logo, single key action, Docker hierarchy guides, and repaired nightly E2E |
| [2.16.0](v2.16.0.md) | Exact Model Hub URLs and configurable per-key concurrency defaults |
| [2.15.4](v2.15.4.md) | Stored-key identifier preservation and no-login startup hierarchy migration |
| [2.15.3](v2.15.3.md) | Dynamic small-spend charts and verified spend counters during regeneration |
| [2.15.2](v2.15.2.md) | JSON file input for the existing organization hierarchy and ConfigMap file mounts |
| [2.15.1](v2.15.1.md) | Unified hierarchy SSO email assignments, deferred provisioning, and consistent email verification |
| [2.15.0](v2.15.0.md) | Email organization mapping with named levels, inherited memberships, and keyless SSO provisioning |
| [2.14.0](v2.14.0.md) | Automatic configured-team key migration, stable rotation names, and detailed personal spend |
| [2.13.0](v2.13.0.md) | Organization hierarchy, per-key allowances, current policy editors, safe regeneration, and local budget testing |
| [2.12.2](v2.12.2.md) | Optional outgoing TLS and generic SSO email verification; custom CA source validation |
| [2.12.1](v2.12.1.md) | Minimal Helm values documentation and complete defaults reference |
| [2.12.0](v2.12.0.md) | Generic OAuth SSO with UserInfo, YAML configuration, and consistent release notes |
| [2.11.0](v2.11.0.md) | Optional API key reveal, flexible Helm/OIDC configuration, and ordered release publication |
| [2.10.0](v2.10.0.md) | Portable container exports, extensible Helm storage, and resilient SSO login |
| [2.9.0](v2.9.0.md) | Configurable, bounded audit-history retention and safe readiness responses |
| [2.8.0](v2.8.0.md) | Legacy spend-reset compatibility and recursive audit-detail redaction |
| [2.7.0](v2.7.0.md) | Accessible-model visibility and selected-key spend resets |
| [2.6.1](v2.6.1.md) | More prominent key regeneration and support actions |
| [2.6.0](v2.6.0.md) | LiteLLM-inspired UI, persisted themes, interactive demo, and expanded quality gates |
| [2.5.0](v2.5.0.md) | Hardened sessions, behavior-first testing, observability, and recovery tooling |
| [2.4.0](v2.4.0.md) | Spend-preserving key rotation, operation cooldowns, and a non-root image |
| [2.3.0](v2.3.0.md) | Safe movement of users and scoped keys between teams |
| [2.2.0](v2.2.0.md) | Administrator team creation, editing, and guarded deletion |
| [2.1.0](v2.1.0.md) | SSO group mapping to LiteLLM teams |
| [2.0.0](v2.0.0.md) | Local users, OIDC, API v1, and administrator bulk key editing |

Container images are published at `ghcr.io/brtydse100/litegate`. Pin a version
tag in production instead of relying on `latest`.
