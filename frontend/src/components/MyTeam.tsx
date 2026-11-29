import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { api } from "../api/client";
import { useDialogDismiss } from "../hooks/useDialogDismiss";
import { LoadingBlock } from "./LoadingBlock";
import { PageHeader } from "./Page";
import WindowSplitEditor from "./WindowSplitEditor";
import { card, cardHeader, cardTitle, fieldInput } from "./ui";

/** Team leaders (LiteLLM team admins) split their team's window budgets. */
export default function MyTeam() {
  const teams = useQuery({
    queryKey: ["window-split-teams"],
    queryFn: api.windowSplitTeams,
  });
  const [chosen, setChosen] = useState<string | null>(null);
  const list = teams.data?.teams ?? [];
  const teamId = chosen ?? list[0]?.team_id ?? null;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="My team"
        description="Split each budget window among your team. Members' limits can add up to more than the team's budget; the team stops once it reaches it."
      />
      {teams.isPending ? (
        <LoadingBlock label="Loading your teams…" className="h-40" />
      ) : teams.isError ? (
        <p role="alert" className="text-sm text-danger">
          {(teams.error as Error).message}
        </p>
      ) : teamId === null ? (
        <p className="text-sm text-ink-3">You do not lead a team.</p>
      ) : (
        <section className={card}>
          <div className={cardHeader}>
            <h2 className={cardTitle}>Member split</h2>
            {list.length > 1 && (
              <label className="flex items-center gap-2 text-sm text-ink-3">
                Team
                <select
                  value={teamId}
                  onChange={(event) => setChosen(event.target.value)}
                  className={`${fieldInput} w-auto`}
                >
                  {list.map((team) => (
                    <option key={team.team_id} value={team.team_id}>
                      {team.team_alias || team.team_id}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
          <div className="p-5">
            <WindowSplitEditor key={teamId} teamId={teamId} />
          </div>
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
