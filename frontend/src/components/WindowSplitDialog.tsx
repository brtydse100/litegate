import { X } from "lucide-react";
import { useDialogDismiss } from "../hooks/useDialogDismiss";
import WindowSplitEditor from "./WindowSplitEditor";

/** The member split editor for administrators, opened from the Teams page. */
export default function WindowSplitDialog({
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
