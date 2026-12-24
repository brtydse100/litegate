/** Plain-language text for the short error codes a failed SSO sign-in returns. */
const ADMIN_SEES =
  "An administrator can see the exact cause on the Organization page; ask them to fix it.";

const messages = new Map<string, string>(
  Object.entries({
    organization_mapping_conflict: `Your organization changed which team you belong to, and it conflicts with another assignment, so you were not signed in. ${ADMIN_SEES}`,
    organization_mapping_removed: `Your account is no longer assigned to a team in your organization, so you were not signed in. Your key stays in its previous team. ${ADMIN_SEES}`,
    organization_identity_mismatch:
      "This sign-in matches an existing account that your organization places in a different team, so it was refused. Ask an administrator to assign your user ID and email to the same team.",
    organization_key_move_blocked: `You were moved to a new team, but your key could not follow because its current team has settings an administrator must review first. ${ADMIN_SEES}`,
    organization_team_not_ready: `Your team's LiteLLM settings are still being moved, so you were not signed in. Your key keeps working. ${ADMIN_SEES}`,
    organization_multiple_keys: `Your account has more than one key, but your organization's budget allows one key per person. ${ADMIN_SEES}`,
    team_not_mapped:
      "Your sign-in groups are not assigned to any team, so you cannot use this portal yet. Ask an administrator to add your group or account to a team.",
    sign_in_expired:
      "Your sign-in expired or the sign-in settings changed. Please sign in again.",
  }),
);

const fallback =
  "Sign-in could not be completed. Please try again; if it keeps failing, contact an administrator.";

export function loginErrorMessage(code: string | null): string | null {
  if (!code) return null;
  return messages.get(code) ?? fallback;
}
