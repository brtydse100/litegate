import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { api } from "../api/client";
import { useDialogDismiss } from "../hooks/useDialogDismiss";
import { LoadingBlock } from "./LoadingBlock";
import { PageHeader } from "./Page";
import WindowSplitEditor from "./WindowSplitEditor";
import { money } from "./organization/orgModel";
import { card, cardHeader, cardTitle } from "./ui";
import type { WindowSplitTeam } from "../types";

function budgetLabel(team: WindowSplitTeam) {
  if (!team.open_window) return "No window open";
  return team.open_cap === null
    ? "Open window unlimited"
    : `${money(team.open_cap)} this window`;
}

/**
 * Team leaders and team owners split their teams' window budgets: a list of
 * every team they manage (sub-teams under their parent), then one team's
 * editor. ``?team=`` selects the team, so other pages can link to it.
 */
export default function MyTeams() {
  const teams = useQuery({
    queryKey: ["window-split-teams"],
    queryFn: api.windowSplitTeams,
  });
  const [params, setParams] = useSearchParams();
  const list = teams.data?.teams ?? [];
  const only = list.length === 1 ? list[0] : undefined;
  const selected =
    list.find((team) => team.team_id === params.get("team")) ?? only;
  const depth = Math.min(...list.map((team) => team.path.length));

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="My teams"
        description="Split each budget window among a team's members. Their limits can add up to more than the team's budget; the team stops once it reaches it."
      />
      {teams.isPending ? (
        <LoadingBlock label="Loading your teams…" className="h-40" />
      ) : teams.isError ? (
        <p role="alert" className="text-sm text-danger">
          {(teams.error as Error).message}
        </p>
      ) : list.length === 0 ? (
        <p className="text-sm text-ink-3">You do not manage a team.</p>
      ) : selected ? (
        <section className={card}>
          <div className={cardHeader}>
            <div className="min-w-0">
              {!only && (
                <button
                  type="button"
                  onClick={() => setParams({})}
                  className="mb-1 inline-flex items-center gap-0.5 text-xs font-medium text-blue-ink hover:underline"
                >
                  <ChevronLeft size={14} aria-hidden="true" /> All teams
                </button>
              )}
              <h2 className={cardTitle}>
                {selected.path[selected.path.length - 1]}
              </h2>
              {selected.path.length > 1 && (
                <p className="text-xs text-ink-4">
                  {selected.path.slice(0, -1).join(" › ")}
                </p>
              )}
            </div>
          </div>
          <div className="p-5">
            <WindowSplitEditor
              key={selected.team_id}
              teamId={selected.team_id}
            />
          </div>
        </section>
      ) : (
        <section className={card}>
          <div className={cardHeader}>
            <h2 className={cardTitle}>Teams you manage ({list.length})</h2>
          </div>
          <ul className="divide-y divide-line-soft">
            {list.map((team) => (
              <li key={team.team_id}>
                <button
                  type="button"
                  onClick={() => setParams({ team: team.team_id })}
                  aria-label={`Open ${team.path.join(" › ")}`}
                  className="flex w-full items-center gap-4 px-5 py-3 text-left hover:bg-ink/[0.03]"
                  style={{
                    paddingLeft: `${1.25 + (team.path.length - depth) * 1.25}rem`,
                  }}
                >
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium text-ink">
                      {team.path[team.path.length - 1]}
                    </span>
                    <span className="block text-xs text-ink-4">
                      {team.members} {team.members === 1 ? "member" : "members"}{" "}
                      · {budgetLabel(team)}
                    </span>
                  </span>
                  <span
                    className={`rounded px-2 py-0.5 text-xs ${
                      team.has_split
                        ? "bg-blue-tint text-blue-ink"
                        : "bg-ink/[0.06] text-ink-3"
                    }`}
                  >
                    {team.has_split ? "Split saved" : "Team cap only"}
                  </span>
                  <ChevronRight
                    size={16}
                    aria-hidden="true"
                    className="text-ink-4"
                  />
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** The same editor for administrators, opened from the Teams page. */
export function WindowSplitDialog({
  teamId,
  name,
  onClose,
}: {
  teamId: string;
  name: string;
  onClose: () => void;
}) {
  const dialogRef = useDialogDismiss(onClose, false);
  return (
    <div
      ref={dialogRef}
      className="fixed inset-0 z-30 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[2px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="window-split-title"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="max-h-[90vh] w-full max-w-3xl overflow-y-auto rounded-2xl border border-line-soft bg-card p-5 shadow-2xl">
        <div className="mb-4 flex items-start justify-between gap-4">
          <h3
            id="window-split-title"
            className="text-lg font-semibold text-ink"
          >
            Member split for {name}
          </h3>
          <button
            onClick={onClose}
            aria-label="Close member split"
            className="rounded p-1 text-ink-4 hover:bg-ink/[0.06] hover:text-ink"
          >
            <X size={18} />
          </button>
        </div>
        <WindowSplitEditor teamId={teamId} />
      </div>
    </div>
  );
}
